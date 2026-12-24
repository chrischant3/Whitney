"""The models Kilo knows in Docker mode.

Kilo downloads its list of models, with their prices, from models.dev, and
falls back on the one it was built with. Its container has no network, so
there it would know no model newer than its release. Whitney reads the list
on the host and gives the container the part it needs. The container has no
Kilo Gateway either, so a Gateway model goes by its vendor's name there.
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

from inspect_ai.util import ExecResult

MODELS_URL = "https://models.dev/api.json"
HOSTS_COPY = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "kilo/models.json"  # Kilo's own, if it's installed
CONTAINERS_COPY = ".cache/kilo/models.json"  # below the container's home folder
FRESH = 24 * 60 * 60  # seconds; a new model is listed within a day or so of its release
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
    """

    names: dict[str, str]
    config: dict[str, dict]


@functools.cache  # one download at most for a whole run, and one answer
def public_list() -> dict | None:
    """models.dev's list of models: Kilo's own copy on this machine if it's a day old at most, else a download.

    An older copy will do when the download fails. None with neither.
    """
    with contextlib.suppress(OSError):
        if time.time() - HOSTS_COPY.stat().st_mtime <= FRESH and (models := _parsed(HOSTS_COPY.read_bytes())):
            return models
    request = urllib.request.Request(MODELS_URL, headers={"User-Agent": "eval-framework"})  # it refuses Python's own name with a 403
    broken = (OSError, http.client.HTTPException)  # unreachable, or cut off part way
    with contextlib.suppress(*broken), urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT) as answer:
        if models := _parsed(answer.read()):
            return models
    with contextlib.suppress(OSError):
        return _parsed(HOSTS_COPY.read_bytes())
    return None


def container_list(models: dict, wanted: Iterable[str]) -> dict:
    """The part of `models` (public_list) for the container, with each of `wanted` under the name Kilo is told there.

    A Kilo Gateway model keeps the Gateway's own entry, which a local run
    goes by. The vendor's can be missing, or marked deprecated, which makes
    Kilo leave the model out.

    Raises:
        ValueError: Kilo wouldn't find one of `wanted` in a local run either.
    """
    listed = {name: copy.deepcopy(models[name]) for name in BRIDGE_PROVIDERS if name in models}
    for model in wanted:
        vendor, told = bridge_kilo_model(model).split("/")
        provider, _, model_id = model.partition("/")
        entry = models.get(provider, {}).get("models", {}).get(model_id)
        if not entry or entry.get("status") == "deprecated" or vendor not in listed:
            raise ValueError(f"Kilo has no model {model}: models.dev, where Kilo gets its list, doesn't have it or marks it deprecated")
        listed[vendor]["models"][told] = {**entry, "id": told}
    return listed


def own_models(shown: ExecResult) -> OwnModels:
    """The models named in the config that `kilo debug config` printed, `shown`. None if it failed: Kilo's run then says why.

    Raises:
        ValueError: one names a model that Docker mode can't serve.
    """
    config = (_parsed(shown.stdout.encode()) if shown.returncode == 0 else None) or {}
    names: dict[str, str] = {}
    told: dict[str, dict] = {}
    for section in ("agent", "command"):
        for name, settings in config.get(section, {}).items():
            if model := settings.get("model"):
                try:
                    bridged = bridge_kilo_model(model)
                except ValueError as e:
                    raise ValueError(f"the project's {section} {name} names a model of its own. {e}") from e
                names[bridged] = model
                told.setdefault(section, {})[name] = {"model": bridged}
    return OwnModels(names, told)


def _parsed(text: bytes) -> dict | None:
    """The JSON object in `text`, or None if it holds something else, such as a sign-in page."""
    with contextlib.suppress(ValueError):
        models = json.loads(text)
        return models if isinstance(models, dict) and models else None
    return None
