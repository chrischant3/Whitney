"""The models Kilo knows in Docker mode.

Kilo downloads its list of models, with their prices, from models.dev (the
Kilo Gateway's own from the Gateway), and falls back on the one it was built
with. Its container has no network, so there it would know no model newer
than its release. Whitney reads models.dev's list on the host and gives the
container the part it needs. The container has no Kilo Gateway either, so a
Gateway model goes by its vendor's name there.
"""

import contextlib
import copy
import functools
import http.client
import json
import os
import re
import time
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from inspect_ai.model import Model

from whitney.docker_model import BUILT_IN, FORMATS, OPENAI, answering_model, own_provider

MODELS_URL = "https://models.dev/api.json"
HOSTS_COPY = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "kilo/models.json"  # Kilo's own, if it's installed
CONTAINERS_COPY = ".cache/kilo/models.json"  # below the container's home folder
FRESH = 5 * 60  # seconds; Kilo 7.10.0 downloads the list again when its copy is older
# What says that a setting may hold a login, wherever it is in the setting's name: a word of it (apiKeyPrimary, auth_header),
# or a part of a name with no breaks between its words (apikeyprimary, dbpasswd). agent.py's lists judge a name by its end.
LOGIN_WORDS = frozenset({
    "key", "keys", "token", "tokens", "auth", "cred", "creds", "jwt", "pat", "pem", "cert", "certificate", "private", "signature",
    "dsn", "connection", "session", "cookie", "login", "licence", "license",
})  # fmt: skip
LOGIN_PARTS = re.compile(r"apikey|keyring|secret|passw|pwd|passphrase|passcode|pass$|credential|bearer|authorization")
NOT_IN_DOCKER = "not-in-docker-mode"  # stands for a provider that Kilo doesn't have
DOWNLOAD_TIMEOUT = 60  # seconds; the list is about 7 MB

# Kilo providers whose request format Inspect's bridge serves, each with how a
# model id becomes the id in that provider's Kilo catalog: the Kilo Gateway
# writes Anthropic versions with dots (claude-haiku-4.5), Kilo's Anthropic
# catalog with dashes (claude-haiku-4-5). Kilo's own `kilo` provider can't be
# used: it appends a Gateway path the bridge doesn't serve (tasks/plan.md T16).
BRIDGE_PROVIDERS = {
    "anthropic": lambda model_id: model_id.replace(".", "-"),
    "openai": lambda model_id: model_id,
}


def bridge_kilo_model(model: str) -> str:
    """The provider/model Kilo is told to use in Docker mode, where the bridge answers with `model`.

    kilo/anthropic/claude-haiku-4.5 -> anthropic/claude-haiku-4-5, and
    kilo/openai/gpt-5.1 -> openai/gpt-5.1; Inspect's own anthropic/... and
    openai/... models map to themselves, and so does a model that the user
    described in their global Kilo config. Kilo picks its system prompt from
    this name, so it matches the answering model's family.

    Raises:
        ValueError: the model is none of these, or its provider's format is
            one that the bridge doesn't serve.
    """
    if described(model):
        return model
    parts = model.split("/")
    if parts[0] == "kilo":  # a Kilo Gateway model: kilo/<vendor>/<id>
        parts = parts[1:]
    if len(parts) != 2 or parts[0] not in BRIDGE_PROVIDERS or not parts[1]:
        raise ValueError(
            "Docker mode needs an Anthropic or OpenAI model, e.g. kilo/anthropic/claude-haiku-4.5 or "
            f"anthropic/claude-haiku-4-5, or one described in your global Kilo config; got {model!r}. Run other models locally."
        )
    vendor, model_id = parts
    return f"{vendor}/{BRIDGE_PROVIDERS[vendor](model_id)}"


def described(model: str) -> bool:
    """Whether the user's global Kilo config describes `model`, so that Kilo needs no list to find it."""
    own = own_provider(model)
    return own is not None and model.partition("/")[2] in own.settings.get("models", {})


def asked_for(model: str) -> str:
    """What Inspect's bridge calls `model` when the container's Kilo asks for it: the format's vendor and the id, or an id with a slash alone."""
    if not described(model):
        return bridge_kilo_model(model)
    own = own_provider(model)
    return own.model_id if "/" in own.model_id else f"{FORMATS[own.format]}/{own.model_id}"


def answer_too(answers: dict[str, Model | str], run_model: str, api_key_env: str | None, base_url: str | None, model: str) -> None:
    """Add to `answers` what Inspect answers with when the container's Kilo asks for `model`, in a run of `run_model` (--model).

    Args:
        answers: each name that Kilo asks for -> what answers it. A name that isn't here is answered by `run_model`.
        api_key_env, base_url: the run's.

    Raises:
        ValueError: Docker mode can't call `model`, or can't tell it from another of the run's.
    """
    if bridge_kilo_model(model) == bridge_kilo_model(run_model):
        return
    asked = asked_for(model)
    if asked in answers or asked == asked_for(run_model):
        raise ValueError(f"Docker mode can't tell {model} from another of the run's models, which has the same id. Run it locally.")
    answers[asked] = answering_model(model, run_model, api_key_env, base_url, own_provider(model))


def asked_in_responses(models: Iterable[str]) -> set[str]:
    """The names Inspect's clients have for those of `models` that the container's Kilo asks for in OpenAI's Responses format."""
    names = set()
    for model in models:
        own = own_provider(model)
        if (own.format if own else BUILT_IN[bridge_kilo_model(model).partition("/")[0]]) == OPENAI:
            names.add(own.model_id if own else model.partition("/")[2])
    return names


def container_provider(model: str, bridge: dict[str, str]) -> dict[str, dict]:
    """The `provider` settings that have the container's Kilo ask for `model` at `bridge`, the options that reach Inspect's bridge.

    From the user's own settings for the provider, it keeps the models, their
    limits and their prices, and no header, address or setting whose name says
    it holds a key (agent.without_secrets, names_a_login). A key under a name
    that doesn't say so is kept, so the agent writes these settings with
    Inspect's log off.
    """
    from whitney.agent import without_secrets  # here, since agent.py imports this module

    own = own_provider(model)
    kept = without_secrets(own.settings) if own else {}
    return {bridge_kilo_model(model).partition("/")[0]: kept | {"options": kept.get("options", {}) | bridge}}


def names_a_login(name: str) -> bool:
    """Whether a provider setting called `name` may hold a login, so that a container isn't given it."""
    words = re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", name)
    return any(word.lower() in LOGIN_WORDS for word in words) or LOGIN_PARTS.search(name.lower()) is not None


@dataclass(frozen=True)
class OwnModels:
    """The models that a project's agents and commands name for themselves.

    Attributes:
        names: the name Kilo is told in the container -> the model named in the project.
        config: Kilo settings that have each agent and command ask for its model by that name.
        left_out: "agent reviewer" -> why Docker mode can't run its model.
    """

    names: dict[str, str]
    config: dict[str, dict]
    left_out: dict[str, str]


@functools.cache  # one download at most for a whole run, and one answer
def public_list() -> dict | None:
    """models.dev's list of models: Kilo's own copy on this machine if it's as fresh as Kilo needs, else a download.

    None if the download fails. An older copy could lack a model that the
    container's Kilo was built with.
    """
    with contextlib.suppress(OSError):
        if time.time() - HOSTS_COPY.stat().st_mtime <= FRESH and (models := parsed(HOSTS_COPY.read_bytes())):
            return models
    request = urllib.request.Request(MODELS_URL, headers={"User-Agent": "eval-framework"})  # it refuses Python's own name with a 403
    broken = (OSError, http.client.HTTPException)  # unreachable, or cut off part way
    with contextlib.suppress(*broken), urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT) as answer:
        return parsed(answer.read())
    return None


def listed(models: dict, model: str) -> dict:
    """The entry of `models` (public_list) for `model`, under the name the container's Kilo is told.

    A Kilo Gateway model has the Gateway's entry, since the vendor's can be
    marked deprecated, which makes Kilo leave a model out. It has the
    vendor's when the Gateway's isn't there, as on the day of a release.

    Raises:
        ValueError: Docker mode can't run it.
    """
    vendor, told = bridge_kilo_model(model).split("/")
    provider, _, model_id = model.partition("/")
    names = [(provider, model_id), (vendor, told)] if provider == "kilo" else [(provider, model_id)]
    for name, key in names:
        entry = models.get(name, {}).get("models", {}).get(key)
        if entry and entry.get("status") != "deprecated" and vendor in models:
            return {**entry, "id": told}
    raise ValueError(
        f"Docker mode can't run {model}: models.dev's list, which Whitney gives the container's Kilo, doesn't have it "
        "or marks it deprecated. Check the name, or run it locally."
    )


def container_list(models: dict, wanted: Iterable[str]) -> dict:
    """The part of `models` (public_list) for the container, with each of `wanted` under the name Kilo is told there.

    A model that the user described in their Kilo config needs no entry.

    Raises:
        ValueError: Docker mode can't run one of them (`listed`).
    """
    part = {name: copy.deepcopy(models[name]) for name in BRIDGE_PROVIDERS if name in models}
    for model in wanted:
        if not described(model):
            vendor, told = bridge_kilo_model(model).split("/")
            part[vendor]["models"][told] = listed(models, model)
    return part


def own_models(config: dict, models: dict | None, answer: Callable[[str], object] = bridge_kilo_model) -> OwnModels:
    """The models that the agents and commands of a Kilo `config` name, but for an agent that's switched off.

    One whose model Docker mode can't run is given a name that Kilo won't
    find. Kilo looks for a model only when a run uses it, so that run fails
    and no other does. By its real name, another of the run's models could
    answer it, since the container may have its provider for a second agent.

    Args:
        config: as `kilo debug config` prints it.
        models: public_list(). With None, whether Kilo knows a model is left for it to say.
        answer: called once with each model, and raises a ValueError for one that can't be answered (answer_too).
    """
    own = OwnModels({}, {}, {})
    for section in ("agent", "command"):
        for name, settings in config.get(section, {}).items():
            model = settings.get("model")
            if not model or settings.get("disable"):
                continue
            try:
                told = bridge_kilo_model(model)
                if models and not described(model):
                    listed(models, model)
                if told not in own.names:
                    answer(model)
            except ValueError as e:
                own.left_out[f"{section} {name}"] = str(e)
                told = f"{NOT_IN_DOCKER}/{model}"
            else:
                own.names[told] = model
            own.config.setdefault(section, {})[name] = {"model": told}
    return own


def parsed(text: bytes) -> dict | None:
    """The JSON object in `text`, or None if it holds something else, such as a sign-in page."""
    with contextlib.suppress(ValueError):
        models = json.loads(text)
        return models if isinstance(models, dict) and models else None
    return None
