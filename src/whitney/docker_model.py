"""How a Docker run's model calls reach the model: Inspect makes them, on the host, with the run's own key and address.

A local run gives both to the harness. The container is given neither.

whitney.agent imports this module, so a function here that needs something of its
imports it itself.
"""

import functools
import json
import logging
import os
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

from inspect_ai._util.registry import RegistryInfo, set_registry_info
from inspect_ai.model import GenerateConfig, Model, ModelAPI, get_model

from whitney.credentials import CredentialsError, not_set, resolve_gateway_credentials

# The variable each provider's key is in, unless --api-key-env names another.
KEY_VARIABLES = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY", "kilo": "KILO_API_KEY"}
# Where Inspect calls a model named so, such as anthropic/bedrock/<model>, through another company's service, the variables with that one's address.
SERVICE_ADDRESSES = {
    "anthropic/bedrock/": ("ANTHROPIC_BEDROCK_BASE_URL", "BEDROCK_ANTHROPIC_BASE_URL"),
    "anthropic/vertex/": ("ANTHROPIC_VERTEX_BASE_URL", "VERTEX_ANTHROPIC_BASE_URL"),
    "anthropic/azure/": ("AZUREAI_ANTHROPIC_BASE_URL", "AZURE_ANTHROPIC_BASE_URL"),
    "openai/azure/": ("AZUREAI_OPENAI_BASE_URL", "AZURE_OPENAI_BASE_URL", "AZURE_OPENAI_ENDPOINT"),
    "openai/bedrock/": ("BEDROCK_OPENAI_BASE_URL", "AWS_BEDROCK_BASE_URL"),
}
ANTHROPIC_TOKEN = "ANTHROPIC_AUTH_TOKEN"  # Inspect uses it in place of any key for an Anthropic model, even one it was given

# A provider's request format, by the package Kilo calls it with (its `npm` setting), and the vendor whose format it is.
CHAT, OPENAI, ANTHROPIC = "@ai-sdk/openai-compatible", "@ai-sdk/openai", "@ai-sdk/anthropic"
FORMATS = {CHAT: "openai", OPENAI: "openai", ANTHROPIC: "anthropic"}
BUILT_IN = {"openai": OPENAI, "anthropic": ANTHROPIC}  # what Kilo calls these two with if `npm` isn't set
ONLY_KILO_SENDS = ("authToken", "queryParams", "organization", "project")  # options that change its requests, and Inspect's aren't given
FILE_REFERENCE = re.compile(r"\{file:[^}]*\}")
# What a header can hold that a model may say too: a region, a date, a team's name. A key is longer, or mixes letters and digits.
ORDINARY = re.compile(r"(?=.{1,19}$)([A-Za-z]+|\d+)([ ._/-]([A-Za-z]+|\d+))*")
ENTITIES = {'"': "quot", "&": "amp", "'": "apos", "<": "lt", ">": "gt"}  # the characters that a page writes by name
GLOBAL_CONFIG = "global Kilo config"  # what the log says of a key or address from there
# What a vendor's client is told of an address that could have a key in it: this path, and this host too if it's from the global Kilo config.
TOLD_PATH, TOLD_HOST = b"/[redacted]/", "private-address.invalid"  # no name that ends in .invalid can be reached
ASKED = "whitney.asked"  # where a request keeps the one that the vendor's client made, for the log
SOCKET = re.compile(r" \('[^']*', \d+[^)]*\)")  # the address that a refused connection's error ends with
STRONGER = "Use a password of at least {} ASCII characters that isn't plain words"  # MIN_SECRET_LENGTH


def address_variable(provider: str, environ: Mapping[str, str] = os.environ) -> str | None:
    """The variable that sends Inspect's calls to `provider` somewhere other than its own address, or None. Inspect reads its own one last."""
    names = [f"{provider.upper().replace('-', '_')}_BASE_URL", "INSPECT_EVAL_MODEL_BASE_URL"]
    if provider == "kilo":  # whitney.gateway gives this one its address, so Inspect looks for no other
        names.pop()
    return next((name for name in names if environ.get(name)), None)


def _redirect(provider: str, own: "OwnProvider | None", environ: Mapping[str, str] = os.environ) -> str | None:
    """address_variable for a model of `provider`. Inspect's Anthropic client reads Anthropic's variable, whatever `own` is called."""
    return address_variable(FORMATS[ANTHROPIC] if own and own.format == ANTHROPIC else provider, environ)


@dataclass(frozen=True)
class OwnProvider:
    """A provider set up in the user's global Kilo config, as a Docker run on one of its models needs it.

    Attributes:
        name: what it's called there.
        settings: all of them.
        format: one of FORMATS.
        model_id: what the provider calls the model, which can differ from the name Kilo knows it by.
        key, address, headers: how it's reached, with each {env:NAME} as written.
    """

    name: str
    settings: dict
    format: str
    model_id: str
    key: str | None
    address: str | None
    headers: dict[str, str]

    @property
    def brings_a_key(self) -> bool:
        """Whether its calls need no key from anywhere else. A provider of the user's own may need none at all."""
        return self.holds_a_key or self.name not in BUILT_IN

    @property
    def holds_a_key(self) -> bool:
        """Whether the config has a key for it, which may be in a header."""
        from whitney.agent import may_hold_key

        return bool(self.key) or may_hold_key(self.headers)


def own_provider(model: str, environ: Mapping[str, str] = os.environ) -> OwnProvider | None:
    """The provider of `model`, if the user's global Kilo config has settings for it. The Kilo Gateway's own aren't read.

    Raises:
        ValueError: it speaks a format that Inspect's bridge can't be asked in, or has a setting that Inspect's requests would leave out.
    """
    from whitney.agent import global_provider_settings

    name, _, model_id = model.partition("/")
    settings = global_provider_settings(environ).get(name)
    if not settings or name == "kilo":
        return None
    called_with = settings.get("npm") or BUILT_IN.get(name, "not set")
    if called_with not in FORMATS:
        raise ValueError(f"Docker mode needs a provider that Kilo calls with {CHAT}, {OPENAI} or {ANTHROPIC}; {name}'s `npm` is {called_with}.")
    options, described = settings.get("options", {}), settings.get("models", {}).get(model_id, {})
    if unsent := [option for option in ONLY_KILO_SENDS if option in options]:
        raise ValueError(f"Docker mode can't send {name}'s {', '.join(unsent)} from your global Kilo config. Run it locally.")
    if "provider" in described:
        raise ValueError(f"{model} has a provider setting of its own in your global Kilo config, which Docker mode can't use. Run it locally.")
    address = options.get("baseURL") or settings.get("api")
    headers = {header: str(value) for header, value in ((options.get("headers") or {}) | (described.get("headers") or {})).items()}
    return OwnProvider(name, settings, called_with, described.get("id", model_id), options.get("apiKey"), address, headers)


def answering_model(
    model: str, run_model: str, api_key_env: str | None, base_url: str | None, own: OwnProvider | None = None
) -> Model | str:
    """What Inspect should answer calls for `model` with, in a run of `run_model` (--model).

    The run's key and address are for --model's provider, as they are in a
    local run, so a subagent's model of another provider goes without. They
    win over those of `own`, which is own_provider(model) on the kilo target.
    An address from the environment (address_variable) can have a login in it,
    which Inspect's client sends in place of a bearer token, or a key in its
    path, as one from the global Kilo config can.

    Raises:
        ValueError: Inspect would use another key than the one named, because
            its variable isn't set, or because ANTHROPIC_AUTH_TOKEN is; or
            the address is an Anthropic one that Inspect can't call, or one
            that the Kilo Gateway's key can't be sent to; or `own` has no
            address, or one with a user, password or key in it; or `base_url`
            has a login in it, or an address from the environment or a header
            has one that can't be kept out of the log, or that no client can
            read; or that address could have a key in it and there's none for
            the provider; or Inspect would call the provider with a client
            whose replies aren't cleaned; or the address of a service in
            SERVICE_ADDRESSES has a login or a key in it.
    """
    from whitney.agent import (
        CUSTOM_HEADERS, ENV_REFERENCE, _secret_name, address_logins, docker_secrets, may_hold_key, may_hold_key_or_login, may_hold_login,
        may_hold_secret,
    )  # fmt: skip

    provider = model.partition("/")[0]
    if provider != run_model.partition("/")[0]:
        return answering_model(model, model, None, None, own)
    _refuse_a_proxy_that_no_client_can_read()
    key = f"{{env:{api_key_env}}}" if api_key_env else own and own.key
    address = base_url or (own and own.address)
    headers = own.headers if own else {}
    secrets = [secret.strip() for secret in docker_secrets(os.environ, api_key_env)]  # as filled gives them
    custom = CUSTOM_HEADERS[provider != "anthropic"]
    if own is None or not (key or address or headers):  # Inspect's own client adds them
        _check_custom_headers(custom)
        if not base_url:
            _refuse_a_service_address_that_would_show(f"{provider}/{own.model_id}" if own else model)
    if base_url and may_hold_login(base_url):
        raise ValueError("--base-url can't have a user or password in it, because every run's log names it")
    redirect = None if address or (provider == "kilo" and key) else _redirect(provider, own)  # with a key named, _gateway refuses any login
    sends_a_login = _has_login(redirect)
    source = None if base_url else GLOBAL_CONFIG if address else _redirect(provider, own)
    if not (key or address or headers):
        named, key = f"{provider}/{own.model_id}" if own else model, _default_key(model, own)
        private = source and may_hold_secret(os.environ[source])
        # With no key, Inspect would call it with a client of its own, whose replies aren't cleaned.
        if sends_a_login and key is None:
            remedy = f"set {KEY_VARIABLES[provider]}, or take" if provider in KEY_VARIABLES else "take"
            raise ValueError(f"{source} has a user or password in it, which can't be kept out of the log without a key for {provider}; {remedy} them out of it")
        if private and key is None and provider != "kilo":
            remedy = f"set {KEY_VARIABLES[provider]}" if provider in KEY_VARIABLES else f"give {provider}'s address and key in your global Kilo config"
            raise ValueError(f"{source} could have a key in its path or query, which can't be kept out of the log without a key for {provider}; {remedy}")
        if own and provider not in KEY_VARIABLES:
            set_there = f"{provider}'s baseURL in your global Kilo config, with its apiKey if it has one"
            raise ValueError(f"Docker mode needs {set_there}, to keep the key out of the log")
        to_hide = private or os.environ.get(custom) or address_logins()  # the last can be the login of a proxy that calls go through
        if provider == "kilo" and key is None and to_hide:
            key, _ = _gateway(None, None)  # the user's Kilo login
        if key == os.environ.get(access(model, None, None, own)["api_key_env"] or "") and not (address_variable(provider) or to_hide):
            return named  # a key that can be sent as it is, to the provider itself, with nothing else to keep out of the log
        return _inspects(named, key, None, secrets, source)
    key, address = filled(key), filled(address)
    anthropic = (own.format if own else BUILT_IN.get(provider)) == ANTHROPIC
    token = anthropic and os.environ.get(ANTHROPIC_TOKEN)
    if token and (key or may_hold_key(headers)) and api_key_env != ANTHROPIC_TOKEN:
        instead_of, remedy = (api_key_env, ", or leave out --api-key-env") if api_key_env else ("your global Kilo config", "")
        raise ValueError(f"{ANTHROPIC_TOKEN} is set, and Inspect would use it instead of the key in {instead_of}; unset it{remedy}")
    given_as = "--base-url" if base_url else f"{provider}'s address in your global Kilo config"
    if own and own.address and not base_url:
        if may_hold_key_or_login(address) or any(map(_secret_name, ENV_REFERENCE.findall(own.address))):
            raise ValueError(f"{given_as} has a user, password or key in it, which an error could put in the log. Run it locally.")
    if anthropic and address:
        address = address.rstrip("/")
        if not address.endswith("/v1"):
            raise ValueError(f"{given_as} must end in /v1 for an Anthropic model in Docker mode, where Inspect always calls an address below /v1")
        address = address.removesuffix("/v1")  # which Inspect adds
    if provider == "kilo":
        key, address = _gateway(key or _default_key(model), address)
    if own is None and not (anthropic and address):
        return _inspects(model, key or _default_key(model), address, secrets, source)
    if not key:  # with none anywhere else, it's in a header, or the provider needs none
        key = "unused" if own and own.brings_a_key else None if token else filled(f"{{env:{KEY_VARIABLES[provider]}}}")
    sent = None if token and provider == "anthropic" else key  # with none, Inspect sends the token, as a bearer token
    speaks, model_id = (own.format, own.model_id) if own else (ANTHROPIC, model.partition("/")[2])
    headers = {name: filled(value) for name, value in headers.items()}
    _refuse_a_login_that_would_show(headers, "your global Kilo config")
    api = _api(speaks, provider, model_id, sent, address, headers)
    _leave_keys_out(api, key, headers, secrets, source)
    return Model(set_registry_info(api, RegistryInfo(type="modelapi", name=f"whitney/{provider}")), GenerateConfig())


def _has_login(variable: str | None) -> bool:
    """Whether the address in `variable` has a user or password in it.

    Raises:
        ValueError: it has one that can't be told from the rest of a reply that repeats it (agent.sent_login).
    """
    from whitney.agent import MIN_SECRET_LENGTH, may_hold_login, sent_login

    if not variable or not may_hold_login(os.environ[variable]):
        return False
    if not sent_login(os.environ[variable]):
        raise ValueError(
            f"{variable} has a user or password in it that can't be kept out of the log if the server repeats it. "
            f"{STRONGER.format(MIN_SECRET_LENGTH)}, and write a `/`, `?` or `#` in it as %2F, %3F or %23"
        )
    return True


def _inspects(model: str, key: str | None, address: str | None, secrets: list[str], source: str | None) -> Model | str:
    """Inspect's own client for `model`, with the keys left out of its replies. With no key, only the name, for Inspect to say what's missing."""
    from whitney.agent import may_hold_secret

    if key is None:
        return model
    inspects = get_model(model, api_key=key, base_url=address, memoize=False)  # or it would be cleaned again for each task
    if address and source and may_hold_secret(address):
        inspects._explicit_base_url = f"${source}"  # Inspect logs it
    _leave_keys_out(inspects.api, key, {}, secrets, source)
    return inspects


def _default_key(model: str, own: OwnProvider | None = None) -> str | None:
    """The key in the variable that Inspect takes it from, as filled gives it, since the error for one with a line break would quote it."""
    variable = access(model, None, None, own)["api_key_env"]
    return filled(f"{{env:{variable}}}") if variable and os.environ.get(variable) else None


def _check_custom_headers(variable: str) -> None:
    """Refuse the headers in `variable`, one of CUSTOM_HEADERS, if no request can carry one or a login in one would show."""
    lines = os.environ.get(variable, "").split("\n")
    if not all(_sendable(line.strip()) for line in lines):
        raise ValueError(f"{variable} has a character that a request can't carry")
    _refuse_a_login_that_would_show({header.strip(): value for header, _, value in (line.partition(":") for line in lines)}, variable)


def _refuse_a_login_that_would_show(headers: dict[str, str], given_in: str) -> None:
    """As _has_login, for a Basic login in one of `headers`."""
    from whitney.agent import MIN_SECRET_LENGTH, basic_login, login_pieces

    for name, value in headers.items():
        login = basic_login(value)
        if login and not login_pieces(*login):
            raise ValueError(
                f"{given_in} has a user or password in the header {name} that can't be kept out of the log if the server repeats it. "
                f"{STRONGER.format(MIN_SECRET_LENGTH)}"
            )


def _refuse_a_service_address_that_would_show(model: str) -> None:
    """One of SERVICE_ADDRESSES with a login or a key in it: Inspect calls it with a client of its own, whose replies aren't cleaned."""
    from whitney.agent import may_hold_login, telling_keys

    names = next((names for service, names in SERVICE_ADDRESSES.items() if model.startswith(service)), ())
    called = next((name for name in (*names, "INSPECT_EVAL_MODEL_BASE_URL") if os.environ.get(name)), None) if names else None
    if called and (may_hold_login(os.environ[called]) or telling_keys(os.environ[called])):
        raise ValueError(f"{called} could have a user, password or key in it, which can't be kept out of the log for {model}; take it out of the address")


def _refuse_a_proxy_that_no_client_can_read() -> None:
    """One whose password has an unencoded `/`, `?` or `#` in it: Inspect's client takes what's before that for a port, and quotes it."""
    from whitney.agent import PROXY_VARIABLES, may_hold_login, url_credentials

    for name in PROXY_VARIABLES:
        if may_hold_login(proxy := os.environ.get(name, "")) and not url_credentials(proxy):
            raise ValueError(f"{name} has a password in it with a `/`, `?` or `#` that isn't encoded; write it as %2F, %3F or %23")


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


def _leave_keys_out(api: ModelAPI, key: str | None, headers: dict[str, str], secrets: list[str], source: str | None) -> None:
    """Have `api`, one of Inspect's clients, take the run's keys out of each reply and error, and never learn an address that could have one in it.

    A proxy may quote the key it refuses, without the `Bearer` before it, and
    Inspect logs the reply and gives it to the container. Some proxies send
    their errors as a success, so every reply is read whole and cleaned, a
    streamed one too. A secret that a stream sends in two pieces isn't found,
    nor one in a reply in UTF-16. The client's error for a reply that isn't
    HTTP quotes it, as does the one for a proxy that won't connect, so those
    are cleaned too.

    A login in the address that `api` calls, or in that of a proxy it calls
    through, is a secret of the same kind (agent.address_logins), as is one in
    a header. The first is sent as before, but taken out of the address, which
    Inspect writes in its own record of each request. So is the path of one
    that could have a key in it (_Sending), and all of the user's private
    address in the global Kilo config, which is left out of an error too.

    Args:
        key, headers: what its requests carry.
        secrets: the run's others, some of which only could be a key (docker_secrets).
        source: where the address is from: a variable, GLOBAL_CONFIG, or None for one that the log names whole or the provider's own.
    """
    from whitney.agent import _secret_name, address_keys, address_logins, header_logins, may_hold_key, may_hold_secret, plain_words, telling_keys

    renew = api.initialize
    logins = [*address_logins(), *header_logins([*headers.values(), *secrets])]
    keys = _parts([key, *(value for name, value in headers.items() if _secret_name(name))])
    called = str(api.client.base_url) if source else ""  # as it is sent, where a character that isn't ASCII is encoded
    others = _parts([*(value for name, value in headers.items() if may_hold_key({name: value})), *secrets, *telling_keys(called)])
    like_a_key = [*keys, *(secret for secret in others if not ORDINARY.fullmatch(secret))]
    private = urlsplit(called if source == GLOBAL_CONFIG else "")

    def hidden(found: list[str]) -> list[str]:
        return [secret for secret in found if secret not in api.model_name]  # which an address can have in it, and the log names

    in_an_error = _without([*logins, *hidden([*keys, *others, *address_keys(called)]), private.hostname, private.path.rstrip("/")])
    in_an_answer = _without([*logins, *hidden([secret for secret in like_a_key if not plain_words(secret)])])

    async def clean(response) -> None:
        cleaned = in_an_error if response.is_error else in_an_answer
        response.request = response.request.extensions.get(ASKED, response.request)
        # A redirect is still to be followed, to where `location` says, and nothing logs that one.
        kept = b"location" if response.has_redirect_location else None
        headers = [(name, value if name.lower() == kept else cleaned(value)) for name, value in response.headers.raw]
        response.headers = type(response.headers)(headers)
        response.extensions["reason_phrase"] = cleaned(response.reason_phrase.encode())  # what follows the status
        response._content = cleaned(await response.aread())

    def clean_first() -> None:
        client, address = api.client._client, api.client.base_url
        client.event_hooks["response"].insert(0, clean)  # before Inspect's own, which logs a header and the reason
        if address.userinfo:
            client.auth = (address.username, address.password)
        api.client.base_url = address = address.copy_with(userinfo=b"", fragment=None)  # what follows a `#` is never sent
        if source == GLOBAL_CONFIG:
            api.client.base_url = address.copy_with(host=TOLD_HOST, port=None, raw_path=TOLD_PATH)
        elif source and may_hold_secret(str(address)):
            api.client.base_url = address.copy_with(raw_path=TOLD_PATH)
        client.send = _Sending(client, address, api.client.base_url, in_an_error)

    def initialize() -> None:
        renew()
        clean_first()

    api.initialize = initialize  # which Inspect calls again after some refusals
    clean_first()
    logging.getLogger("httpcore2").setLevel(logging.INFO)  # its debug lines have the private host, and a reply's headers as they came
    logging.getLogger("httpx2").addFilter(_warns)  # its line for each request has the address


def _warns(record: logging.LogRecord) -> bool:
    """Whether `record` is a warning or worse. A filter, since ANTHROPIC_LOG sets the logger's level when Anthropic's client is loaded, which can be later."""
    return record.levelno >= logging.WARNING


class _Sending:
    """Stands in for the `send` of the HTTP client below a vendor's, whose own errors name the address it was told, and which Inspect logs.

    A request to `told` goes to `address`, which the vendor's client never
    learns. An error with something to hide is raised again as no more than
    its text, `cleaned`: the one it came from isn't behind it, for a traceback
    to show. Any other is raised as it was.
    """

    def __init__(self, client, address, told, cleaned: Callable[[bytes], bytes]) -> None:
        self.send, self.cookies, self.address, self.told, self.cleaned = client.send, client.cookies, address, told, cleaned

    async def __call__(self, request, **options):
        from httpx2 import RequestError

        try:
            return await self.send(self.addressed(request), **options)
        except RequestError as error:
            if self.told == self.address and self.cleaned(_said(error)) == _said(error):
                raise
            failed = type(error)(self.cleaned(_said(error)).decode())  # the text is in no variable as it was: INSPECT_TRACEBACK_LOCALS=1 logs them
        raise failed

    def addressed(self, request):
        """`request` as it goes to the address, with the one it was made from kept in it for the log."""
        if self.told == self.address:
            return request
        url = self.address.copy_with(raw_path=self.address.raw_path + request.url.raw_path.removeprefix(self.told.raw_path))
        headers = request.headers.copy()
        if headers.get("Host") == self.told.netloc.decode():  # it can be a header of the user's own
            headers["Host"] = url.netloc.decode()
        kept = request.extensions | {ASKED: request}
        return type(request)(request.method, url, headers=headers, cookies=self.cookies, stream=request.stream, extensions=kept)


def _said(error: BaseException) -> bytes:
    """The text of `error` and of each error behind it, each once."""
    return SOCKET.sub("", ": ".join(dict.fromkeys(str(each) for each in _with_those_behind(error)))).encode()


def _with_those_behind(error: BaseException) -> list[BaseException]:
    """`error` and those it came from. httpcore2 keeps the one it wraps as an argument."""
    behind = [error.__cause__, *getattr(error, "exceptions", ()), *error.args]
    return [error, *(each for inner in behind if isinstance(inner, BaseException) for each in _with_those_behind(inner))]


def _parts(secrets: Iterable[str | None]) -> list[str]:
    """Each of `secrets`, and what follows a scheme such as `Bearer` in it."""
    return [part for secret in secrets if secret for part in (secret, secret.partition(" ")[2])]


def _without(secrets: Iterable[str | None]) -> Callable[[bytes], bytes]:
    """What takes `secrets` out of a reply, however each character is written there (however_written)."""
    from whitney.agent import MIN_SECRET_LENGTH, REDACTED

    long_enough = {secret for secret in secrets if secret and len(secret) >= MIN_SECRET_LENGTH}
    if not long_enough:
        return bytes  # which leaves it as it is
    found = "|".join(map(however_written, sorted(long_enough, reverse=True)))  # one before another that starts it
    return functools.partial(re.compile(found.encode()).sub, REDACTED.encode())


def however_written(secret: str) -> str:
    """A pattern for `secret` however each of its characters is written: JSON may escape it, and JSON in a string of
    its own does so again, and an address or a page has ways of its own (%2B; &#43;, &#x2B; and &amp;)."""

    def written(character: str) -> str:
        code = ord(character)
        entities = [rf"\#0*{code}", rf"\#x0*{code:x}", *filter(None, [ENTITIES.get(character)])]
        return rf"\\{{0,7}}(?:{re.escape(character)}|(?i:u{code:04x}|%{code:02x}|&(?:{'|'.join(entities)});))"

    return "".join(map(written, secret))


class _AsConfigured:
    """Mixed into one of Inspect's clients, for a provider's address that isn't its own.

    The model's id is sent as it is, where Inspect takes what's before a slash
    for a service such as Amazon's, with a login of its own. So are the
    headers, where the vendors' clients add the user's own from variables
    that a local Kilo run isn't given.
    """

    def service_model_name(self) -> str:
        return self.model_name

    def is_bedrock(self) -> bool:
        return False

    is_vertex = is_azure = is_bedrock

    def initialize(self) -> None:
        super().initialize()
        headers = self.model_args["default_headers"]
        if getattr(self.client, "auth_token", None) and "X-Api-Key" not in headers:  # Anthropic takes ANTHROPIC_AUTH_TOKEN with a header of its own
            headers = self._oauth_default_headers(self.model_args.copy())
        self.client._custom_headers = headers
        self.client.organization = self.client.project = None


def _api(speaks: str, name: str, model_id: str, key: str | None, address: str | None, headers: dict[str, str]) -> ModelAPI:
    """Inspect's client for provider `name`, whose format is `speaks` (_AsConfigured).

    Made here and not by get_model, whose arguments Inspect logs, `headers` among them.
    """
    if speaks == ANTHROPIC:
        from anthropic import Omit
        from inspect_ai.model._providers.anthropic import AnthropicAPI

        # A key goes as Kilo sends it, and not as a bearer token, which a proxy may not read.
        as_kilo_sends_it = {"X-Api-Key": key, "Authorization": Omit()} if key else {}
        class Anthropic(_AsConfigured, AnthropicAPI):
            pass

        return Anthropic(model_id, base_url=address, api_key=key, default_headers=as_kilo_sends_it | headers)
    from inspect_ai.model._providers.openai_compatible import OpenAICompatibleAPI

    if speaks == CHAT and not address:
        raise ValueError(f"{name} in your global Kilo config has no baseURL")
    openais = {"responses_api": True, "service_base_url": "https://api.openai.com/v1"} if speaks == OPENAI else {}

    class OpenAI(_AsConfigured, OpenAICompatibleAPI):
        pass

    return OpenAI(model_id, base_url=address, api_key=key, service=name, default_headers=headers, **openais)


def filled(text: str | None, environ: Mapping[str, str] = os.environ) -> str | None:
    """`text` with each {env:NAME} replaced by the variable's value, and no space around it, which a header can't have.

    Raises:
        ValueError: one isn't set, or it or `text` holds what no request can
            carry, whose error would quote it; or `text` names a file, which
            only Kilo reads.
    """
    from whitney.agent import ENV_REFERENCE

    if not text:
        return text
    if in_a_file := FILE_REFERENCE.search(text):
        raise ValueError(f"Docker mode can't read {in_a_file[0]}; name a variable with {{env:NAME}} in your global Kilo config, or run it locally")
    for name in ENV_REFERENCE.findall(text):
        if not environ.get(name):
            raise ValueError(not_set(name))
        if not _sendable(environ[name].strip()):
            raise ValueError(f"{name} has a line break in it, or another character that a request can't carry")
    whole = ENV_REFERENCE.sub(lambda reference: environ[reference[1]], text).strip()
    if not _sendable(whole):
        raise ValueError("a key, header or address in your global Kilo config has a line break in it, or another character that a request can't carry")
    return whole


def _sendable(text: str) -> bool:
    """Whether a request can carry `text`: the error for one that can't would quote it."""
    return text.isascii() and text.isprintable()


def access(model: str, api_key_env: str | None, base_url: str | None, own: OwnProvider | None, environ: Mapping[str, str] = os.environ) -> dict:
    """The variable Inspect takes the key for `model` from and the address it calls, for the log. Never a key.

    With no variable, the key is the user's Kilo login's, or written in their
    Kilo config. With no address, it is the provider's own, or as `source`
    says, the one in that config. A company may keep that private, or have a
    key in its path. One from the environment that could have a key or a
    login in it (agent.may_hold_secret) is given by its variable.
    """
    from whitney.agent import ENV_REFERENCE, may_hold_secret

    provider = model.partition("/")[0]
    variable = KEY_VARIABLES.get(provider)
    if provider == "anthropic" and environ.get(ANTHROPIC_TOKEN):
        variable = ANTHROPIC_TOKEN
    if provider == "kilo" and not environ.get("KILO_API_KEY"):
        variable = None
    if own and own.brings_a_key:
        variable = ", ".join(ENV_REFERENCE.findall(json.dumps([own.key, own.headers]))) or None
    reached = {"api_key_env": api_key_env or variable, "base_url": base_url}
    if base_url:
        return reached
    if own and own.address:
        return reached | {"source": GLOBAL_CONFIG}
    if redirect := _redirect(provider, own, environ):
        reached["base_url"] = f"${redirect}" if may_hold_secret(environ[redirect]) else environ[redirect]
    return reached
