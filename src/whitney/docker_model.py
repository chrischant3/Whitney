"""How a Docker run's model calls reach the model: Inspect makes them, on the host, with the run's own key and address.

A local run gives both to the harness. The container is given neither.
"""

import os
from collections.abc import Mapping

from inspect_ai.model import Model, get_model

from whitney.credentials import CredentialsError, resolve_gateway_credentials

# The variable each provider's key is in, unless --api-key-env names another.
KEY_VARIABLES = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY", "kilo": "KILO_API_KEY"}
ANTHROPIC_TOKEN = "ANTHROPIC_AUTH_TOKEN"  # Inspect uses it in place of any key for an Anthropic model, even one it was given


def address_variable(provider: str, environ: Mapping[str, str] = os.environ) -> str | None:
    """The variable that sends Inspect's calls to `provider` somewhere other than its own address, or None. Inspect reads its own one last."""
    names = [f"{provider.upper()}_BASE_URL", "INSPECT_EVAL_MODEL_BASE_URL"]
    if provider == "kilo":  # whitney.gateway gives this one its address, so Inspect looks for no other
        names.pop()
    return next((name for name in names if environ.get(name)), None)


def answering_model(model: str, run_model: str, api_key_env: str | None, base_url: str | None) -> Model | str:
    """What Inspect should answer calls for `model` with, in a run of `run_model` (--model).

    The run's key and address are for --model's provider, as they are in a
    local run, so a subagent's model of another provider goes without.

    Raises:
        ValueError: Inspect would use another key than the one named, because
            api_key_env isn't set, or because ANTHROPIC_AUTH_TOKEN is. Or
            base_url is an Anthropic address that Inspect can't call, or one
            that the Kilo Gateway's key can't be sent to.
    """
    provider = model.partition("/")[0]
    if provider != run_model.partition("/")[0]:
        return model
    if api_key_env and not os.environ.get(api_key_env):
        raise ValueError(f"{api_key_env} is not set; put it in .env or the environment")
    if api_key_env and api_key_env != ANTHROPIC_TOKEN and provider == "anthropic" and os.environ.get(ANTHROPIC_TOKEN):
        raise ValueError(
            f"{ANTHROPIC_TOKEN} is set, and Inspect would use it instead of the key in {api_key_env}; "
            "unset it, or leave out --api-key-env"
        )
    if not (api_key_env or base_url):
        return model
    if base_url and provider == "anthropic":
        base_url = base_url.rstrip("/")
        if not base_url.endswith("/v1"):
            raise ValueError("--base-url must end in /v1 for an Anthropic model in Docker mode, where Inspect always calls an address below /v1")
        base_url = base_url.removesuffix("/v1")  # which Inspect adds
    key = os.environ[api_key_env] if api_key_env else None
    if provider == "kilo":
        key, base_url = _gateway(key, base_url)
    return get_model(model, api_key=key, base_url=base_url)


def _gateway(key: str | None, base_url: str | None) -> tuple[str, str]:
    """The Kilo Gateway's key and address, given either. The rules are those of its own variables: a Kilo login only goes to Kilo.

    Raises:
        ValueError: there is no key, it can't be sent to that address, or the
            address is from the environment and has a login in it, which
            Inspect would log.
    """
    given = {"KILO_API_KEY": key, "KILO_BASE_URL": base_url}
    try:
        found = resolve_gateway_credentials({**os.environ, **{name: value for name, value in given.items() if value}})
    except CredentialsError as e:
        raise ValueError(str(e).replace("KILO_BASE_URL", "--base-url") if base_url else str(e)) from e
    if not base_url and "@" in found.base_url:
        raise ValueError(
            "KILO_BASE_URL has a user or password in it, which the log would show in a run with --api-key-env; "
            "put the key in KILO_API_KEY instead, and leave out --api-key-env"
        )
    return found.api_key, found.base_url
