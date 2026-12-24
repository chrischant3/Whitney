"""How a Docker run's model calls reach the model: Inspect makes them, on the host, with the run's own key and address.

A local run gives both to the harness. The container is given neither.
"""

import os

from inspect_ai.model import Model, get_model

from whitney.credentials import CredentialsError, resolve_gateway_credentials

# The variable each provider's key is in, unless --api-key-env names another.
KEY_VARIABLES = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY", "kilo": "KILO_API_KEY"}
ANTHROPIC_TOKEN = "ANTHROPIC_AUTH_TOKEN"  # Inspect uses it in place of any key for an Anthropic model, even one it was given


def answering_model(model: str, run_model: str, api_key_env: str | None, base_url: str | None) -> Model | str:
    """What Inspect should answer calls for `model` with, in a run of `run_model` (--model).

    The run's key and address are for --model's provider, as they are in a
    local run, so a subagent's model of another provider goes without.

    Raises:
        ValueError: Inspect would use another key than the one named, because
            api_key_env isn't set, or because ANTHROPIC_AUTH_TOKEN is. Or
            the Kilo Gateway's key can't be sent to base_url.
    """
    provider = model.partition("/")[0]
    if provider != run_model.partition("/")[0] or not (api_key_env or base_url):
        return model
    if api_key_env and not os.environ.get(api_key_env):
        raise ValueError(f"{api_key_env} is not set; put it in .env or the environment")
    if api_key_env and provider == "anthropic" and os.environ.get(ANTHROPIC_TOKEN):
        raise ValueError(
            f"{ANTHROPIC_TOKEN} is set, and Inspect would use it instead of the key in {api_key_env}; "
            "unset it, or leave out --api-key-env"
        )
    if base_url and provider == "anthropic":  # Kilo's Anthropic address ends in /v1; Inspect's client adds that itself
        base_url = base_url.rstrip("/").removesuffix("/v1")
    key = os.environ.get(api_key_env or "")
    if provider == "kilo":
        key, base_url = _gateway(key, base_url)
    return get_model(model, api_key=key, base_url=base_url)


def _gateway(key: str | None, base_url: str | None) -> tuple[str, str]:
    """The Kilo Gateway's key and address, given either. The rules are those of its own variables: a Kilo login only goes to Kilo.

    Raises:
        ValueError: there is no key, or it can't be sent to that address.
    """
    given = {"KILO_API_KEY": key, "KILO_BASE_URL": base_url}
    try:
        found = resolve_gateway_credentials({**os.environ, **{name: value for name, value in given.items() if value}})
    except CredentialsError as e:
        raise ValueError(str(e).replace("KILO_BASE_URL", "--base-url") if base_url else str(e)) from e
    return found.api_key, found.base_url
