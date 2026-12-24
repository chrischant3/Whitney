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
import time
import urllib.request
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

MODELS_URL = "https://models.dev/api.json"
HOSTS_COPY = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "kilo/models.json"  # Kilo's own, if it's installed
CONTAINERS_COPY = ".cache/kilo/models.json"  # below the container's home folder
FRESH = 5 * 60  # seconds; Kilo 7.10.0 downloads the list again when its copy is older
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
    openai/... models map to themselves. Kilo picks its system prompt from
    this name, so it matches the answering model's family.

    Raises:
        ValueError: the model isn't Anthropic or OpenAI, whose formats are the ones the bridge serves.
    """
    parts = model.split("/")
    if parts[0] == "kilo":  # a Kilo Gateway model: kilo/<vendor>/<id>
        parts = parts[1:]
    if len(parts) != 2 or parts[0] not in BRIDGE_PROVIDERS or not parts[1]:
        raise ValueError(
            "Docker mode needs an Anthropic or OpenAI model, e.g. kilo/anthropic/claude-haiku-4.5 or "
            f"anthropic/claude-haiku-4-5; got {model!r}. Run other models locally."
        )
    vendor, model_id = parts
    return f"{vendor}/{BRIDGE_PROVIDERS[vendor](model_id)}"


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

    Raises:
        ValueError: Docker mode can't run one of them (`listed`).
    """
    part = {name: copy.deepcopy(models[name]) for name in BRIDGE_PROVIDERS if name in models}
    for model in wanted:
        entry = listed(models, model)
        part[bridge_kilo_model(model).partition("/")[0]]["models"][entry["id"]] = entry
    return part


def own_models(config: dict, models: dict | None) -> OwnModels:
    """The models that the agents and commands of a Kilo `config` name, but for an agent that's switched off.

    One whose model Docker mode can't run is given a name that Kilo won't
    find. Kilo looks for a model only when a run uses it, so that run fails
    and no other does. By its real name, another of the run's models could
    answer it, since the container may have its provider for a second agent.

    Args:
        config: as `kilo debug config` prints it.
        models: public_list(). With None, whether Kilo knows a model is left for it to say.
    """
    own = OwnModels({}, {}, {})
    for section in ("agent", "command"):
        for name, settings in config.get(section, {}).items():
            model = settings.get("model")
            if not model or settings.get("disable"):
                continue
            try:
                told = bridge_kilo_model(model)
                if models:
                    listed(models, model)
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
