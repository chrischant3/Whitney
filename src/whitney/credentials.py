"""Find credentials for the Kilo Gateway, which serves the model calls in the evals.

Order:
1. `KILO_API_KEY` (and optionally `KILO_BASE_URL`) from the environment or `.env`;
2. otherwise the Kilo login in your global Kilo setup (`kilo auth login`), read
   from Kilo's data folder (`~/.local/share/kilo/auth.json`).

The key stays on the host. Inspect uses it to call the gateway, and Kilo in
the sandbox only ever talks to Inspect's bridge.

    python -m whitney.credentials    # says which source would be used, never prints the key
"""

import json
import os
import re
import sys
import time
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_GATEWAY_URL = "https://api.kilo.ai/api/gateway"
GATEWAY_MODEL_PREFIX = "openai-api/kilo/"
KILO_HOST = re.compile(r"([a-z0-9-]+\.)*kilo\.ai")  # the Kilo login is only sent here or to a subdomain
# What is taken for a variable's name when none of that name is set. A key is a long run of characters, or has small letters and digits.
VARIABLE_NAME = re.compile(r"(?!.*[A-Za-z0-9]{16})([A-Za-z_]+|[A-Z_][A-Z0-9_]*)")
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}  # plain http is allowed to a local proxy


class CredentialsError(RuntimeError):
    """No usable Kilo Gateway credentials; the message says how to provide them."""


@dataclass(frozen=True)
class GatewayCredentials:
    api_key: str
    base_url: str
    source: str

    def __repr__(self) -> str:  # never show the key in logs or tracebacks
        return f"GatewayCredentials(base_url={shown(self.base_url)!r}, source={self.source!r})"


def not_set(name: str) -> str:
    """What to tell someone whose variable for a key, called `name`, isn't set. It leaves out a name that could be the key itself (VARIABLE_NAME)."""
    if VARIABLE_NAME.fullmatch(name):
        return f"{name} is not set; put it in .env or the environment"
    return (
        "the name given for a key's variable could be the key itself, so it isn't shown here, and no variable of that name is set. "
        "--api-key-env, and {env:NAME} in a Kilo config, take the name of a variable, such as ANTHROPIC_API_KEY: "
        "put the key in .env or the environment under one"
    )


def kilo_auth_path(environ: Mapping[str, str] = os.environ) -> Path:
    """Where Kilo stores logins: $XDG_DATA_HOME/kilo/auth.json, else ~/.local/share/kilo/auth.json."""
    data_home = environ.get("XDG_DATA_HOME") or str(Path(environ.get("HOME", Path.home())) / ".local" / "share")
    return Path(data_home) / "kilo" / "auth.json"


def resolve_gateway_credentials(
    environ: Mapping[str, str] = os.environ, auth_path: Path | None = None, now: float | None = None
) -> GatewayCredentials:
    """Return gateway credentials from KILO_API_KEY, else from the Kilo login.

    Raises:
        CredentialsError: neither is available, the login has expired, or
            KILO_BASE_URL isn't https (plain http is allowed only to a local
            proxy), or points away from Kilo while the key is the Kilo login.
    """
    base_url = environ.get("KILO_BASE_URL") or DEFAULT_GATEWAY_URL
    _check_base_url(base_url, "KILO_BASE_URL")
    if environ.get("KILO_API_KEY"):
        return GatewayCredentials(environ["KILO_API_KEY"], base_url, "KILO_API_KEY")

    auth_path = auth_path or kilo_auth_path(environ)
    entry = _kilo_login(auth_path)
    if entry is None:
        raise CredentialsError(
            "No Kilo Gateway credentials. Either set KILO_API_KEY in .env (create a key at "
            "https://app.kilo.ai under API Keys), or log in to Kilo with `kilo auth login`."
        )
    _check_host(base_url, "KILO_BASE_URL", "Set KILO_API_KEY to a key for that gateway instead.")
    if entry.get("type") == "api" and entry.get("key"):
        return GatewayCredentials(entry["key"], base_url, f"kilo login ({auth_path})")
    if entry.get("type") == "oauth" and entry.get("access"):
        if _expired(entry.get("expires"), now if now is not None else time.time()):
            raise CredentialsError(
                f"Your Kilo login in {auth_path} has expired. Run `kilo auth login` (or start Kilo once "
                "so it refreshes), or set KILO_API_KEY in .env."
            )
        return GatewayCredentials(entry["access"], base_url, f"kilo login ({auth_path})")
    raise CredentialsError(f"Unrecognised Kilo login in {auth_path}; set KILO_API_KEY in .env instead.")


def shown(base_url: str) -> str:
    """`base_url`, or the variable it's from if it could have a login or a key in it."""
    from whitney.agent import may_hold_secret  # which imports this module

    return "$KILO_BASE_URL" if may_hold_secret(base_url) else base_url


def check_login_goes_to_kilo(base_url: str, environ: Mapping[str, str] = os.environ) -> None:
    """Refuse a local run that would have Kilo send the user's Kilo login to `base_url`, its --base-url, if that isn't Kilo's, as Docker mode does.

    Raises:
        CredentialsError: there is a login, and base_url is another server's or isn't https.
    """
    if _kilo_login(kilo_auth_path(environ)):
        _check_host(base_url, "--base-url", "Name a variable that holds a key for that gateway with --api-key-env instead.")
        _check_base_url(base_url, "--base-url")


def _check_host(base_url: str, named: str, instead: str) -> None:
    host = urlsplit(base_url.replace("\\", "/")).hostname or ""  # Node, which Kilo runs on, reads a backslash as a slash
    if not KILO_HOST.fullmatch(host):
        raise CredentialsError(f"{named} points at {host}, not Kilo, so your Kilo login won't be sent there. {instead}")


def _check_base_url(base_url: str, named: str) -> None:
    """The key goes to base_url as a bearer token, so it must travel over https, or stay on this machine."""
    parts = urlsplit(base_url)
    if parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in LOOPBACK_HOSTS):
        return
    got = "one with a login in it" if "@" in base_url else "one that could have a key in it" if shown(base_url) != base_url else repr(base_url)
    raise CredentialsError(f"{named} must be an https URL (http only to localhost); got {got}")


def _kilo_login(auth_path: Path) -> dict | None:
    try:
        return json.loads(auth_path.read_text()).get("kilo")
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def _expired(expires: float | None, now: float) -> bool:
    if not expires:
        return False
    expires_s = expires / 1000 if expires > 1e11 else expires  # Kilo stores milliseconds
    return expires_s <= now


def apply_to_environ(creds: GatewayCredentials, environ: MutableMapping[str, str] = os.environ) -> None:
    """Set KILO_API_KEY and KILO_BASE_URL for Inspect's `openai-api/kilo/...` models, without overwriting."""
    environ.setdefault("KILO_API_KEY", creds.api_key)
    environ.setdefault("KILO_BASE_URL", creds.base_url)


def main() -> int:
    """Report which credential source would be used; exit 1 if none."""
    try:
        creds = resolve_gateway_credentials()
    except CredentialsError as e:
        print(e)
        return 1
    print(f"Kilo Gateway credentials from {creds.source}; base URL {shown(creds.base_url)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
