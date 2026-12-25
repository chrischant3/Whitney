"""A Docker run on a provider that the user set up in their global Kilo config (#236).

The proxy is a stand-in on 127.0.0.1 that keeps what it was sent. tests/containers/ does the same with the real Kilo.
"""

import asyncio
import functools
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from inspect_ai import Task, eval

from whitney import cli, docker_model, kilo_models, targets, tasks
from whitney.agent import docker_secrets

KEY = "company-key-0123456789"
PRICES = {"input": 1, "output": 5, "cache_read": 0.1, "cache_write": 1.25}
MODEL_A = {"name": "Model A", "tool_call": True, "limit": {"context": 200000, "output": 32000}, "cost": PRICES}
ANSWERS = {
    "/v1/chat/completions": {
        "id": "c1", "object": "chat.completion", "created": 1, "model": "m",
        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "PONG"}}],
    },
    "/v1/responses": {
        "id": "r1", "object": "response", "created_at": 1, "model": "m", "status": "completed", "tools": [], "tool_choice": "auto",
        "parallel_tool_calls": True,
        "output": [{
            "id": "m1", "type": "message", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": "PONG", "annotations": []}],
        }],
    },
    "/v1/messages": {
        "id": "m1", "type": "message", "role": "assistant", "model": "m", "stop_reason": "end_turn", "stop_sequence": None,
        "content": [{"type": "text", "text": "PONG"}], "usage": {"input_tokens": 1, "output_tokens": 1},
    },
}  # fmt: skip
STREAMED_MESSAGE = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in (
    {"type": "message_start", "message": ANSWERS["/v1/messages"] | {"content": [], "stop_reason": None}},
    {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "PONG"}},
    {"type": "content_block_stop", "index": 0},
    {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 1}},
    {"type": "message_stop"},
))  # fmt: skip


@pytest.fixture(autouse=True)
def no_keys_of_the_developers(monkeypatch):
    for provider in ("ANTHROPIC", "OPENAI", "KILO", "COMPANY", "INSPECT_EVAL_MODEL"):
        for name in ("API_KEY", "BASE_URL", "AUTH_TOKEN"):
            monkeypatch.delenv(f"{provider}_{name}", raising=False)
    monkeypatch.setenv("COMPANY_LLM_KEY", KEY)


@pytest.fixture
def kilo_config(tmp_path, monkeypatch):
    """Writes the `provider` settings of the user's global Kilo config."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)

    def write(**providers) -> None:
        folder = tmp_path / ".config/kilo"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "kilo.json").write_text(json.dumps({"provider": providers}))

    return write


@pytest.fixture
def proxy():
    """Answers each of the three request formats, and keeps each request's path, headers and model in `seen`. It refuses a key in `refused`, and quotes it."""
    seen, refused = [], []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["content-length"])))
            seen.append(SimpleNamespace(path=self.path, headers=self.headers, model=request["model"]))
            streamed = self.path == "/v1/messages" and request.get("stream")
            body = (STREAMED_MESSAGE if streamed else json.dumps(ANSWERS[self.path])).encode()
            quoted = [key for key in refused if key in str(self.headers)]
            if quoted:
                error = {"error": {"message": f"Key {quoted[0]} may not use this model (refusé)"}}
                streamed, body = False, json.dumps(error, ensure_ascii=False).encode("latin-1")  # which isn't UTF-8
            self.send_response(401 if quoted else 200)
            self.send_header("content-type", "text/event-stream" if streamed else "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield SimpleNamespace(url=f"http://127.0.0.1:{server.server_address[1]}/v1", seen=seen, refused=refused)
    server.shutdown()
    server.server_close()


def company(url="https://llm-proxy.example.com/v1", **more) -> dict:
    """The README's example of a company proxy, which takes its key in a header."""
    options = {"baseURL": url, "apiKey": "unused", "headers": {"x-proxy-key": "{env:COMPANY_LLM_KEY}"}}
    return {"npm": "@ai-sdk/openai-compatible", "options": options, "models": {"model-a": MODEL_A}, **more}


def ask(model: str, run_model: str | None = None, api_key_env: str | None = None, base_url: str | None = None) -> str:
    """What Inspect gets when it answers a Docker Kilo run's call for `model`."""
    answering = docker_model.answering_model(model, run_model or model, api_key_env, base_url, docker_model.own_provider(model))
    return asyncio.run(answering.generate("ping")).completion


@pytest.mark.parametrize("npm, path", [
    ("@ai-sdk/openai-compatible", "/v1/chat/completions"),
    ("@ai-sdk/openai", "/v1/responses"),
    ("@ai-sdk/anthropic", "/v1/messages"),
])  # fmt: skip
def test_the_companys_proxy_is_called_with_its_key_in_the_format_it_speaks(kilo_config, proxy, npm, path):
    kilo_config(company=company(proxy.url, npm=npm))

    assert ask("company/model-a") == "PONG"

    [call] = proxy.seen
    assert (call.path, call.model, call.headers["x-proxy-key"]) == (path, "model-a", KEY)


def test_an_address_the_config_gives_as_the_providers_api_is_called(kilo_config, proxy):
    kilo_config(company=company(api=proxy.url, options={"apiKey": "{env:COMPANY_LLM_KEY}"}))

    ask("company/model-a")

    assert proxy.seen[0].headers["authorization"] == f"Bearer {KEY}"
    assert targets.model_access("kilo", None, None, "company/model-a") == {"api_key_env": "COMPANY_LLM_KEY", "base_url": proxy.url}


def test_an_address_from_a_variable_is_called_and_recorded(kilo_config, proxy, monkeypatch):
    monkeypatch.setenv("COMPANY_PROXY_URL", proxy.url)
    kilo_config(company=company("{env:COMPANY_PROXY_URL}"))

    assert ask("company/model-a") == "PONG"
    assert targets.model_access("kilo", None, None, "company/model-a") == {"api_key_env": "COMPANY_LLM_KEY", "base_url": proxy.url}


def test_a_model_whose_name_has_a_slash_in_it_is_asked_for_by_all_of_it(kilo_config, proxy):
    kilo_config(company=company(proxy.url, models={"team/model-a": MODEL_A}))

    ask("company/team/model-a")

    assert proxy.seen[0].model == "team/model-a"
    assert kilo_models.bridge_kilo_model("company/team/model-a") == "company/team/model-a"
    assert kilo_models.asked_for("company/team/model-a") == "team/model-a"
    assert list(kilo_models.container_provider("company/team/model-a", {})) == ["company"]


@pytest.mark.parametrize("npm, model_id", [
    ("@ai-sdk/anthropic", "anthropic/model-a"), ("@ai-sdk/anthropic", "bedrock/model-a"),
    ("@ai-sdk/anthropic", "vertex/model-a"), ("@ai-sdk/anthropic", "azure/model-a"),
    ("@ai-sdk/openai", "company/model-a"), ("@ai-sdk/openai-compatible", "team-company/model-a"),
])  # fmt: skip
def test_the_proxy_is_asked_for_an_id_that_inspect_has_a_meaning_of_its_own_for(kilo_config, proxy, npm, model_id):
    """Inspect takes `bedrock/` for Amazon's service, and would sign the call with the user's AWS login."""
    kilo_config(company=company(proxy.url, npm=npm, models={"model-a": MODEL_A | {"id": model_id}}))

    assert ask("company/model-a") == "PONG"

    assert proxy.seen[0].model == model_id


@pytest.mark.parametrize("npm", ["@ai-sdk/openai-compatible", "@ai-sdk/openai", "@ai-sdk/anthropic"])
def test_a_key_that_the_proxy_quotes_in_an_error_is_not_in_the_log(kilo_config, proxy, tmp_path, npm):
    kilo_config(company=company(proxy.url, npm=npm))
    proxy.refused.append(KEY)
    answering = docker_model.answering_model("company/model-a", "company/model-a", None, None, docker_model.own_provider("company/model-a"))

    eval(Task(), model=answering, log_dir=str(tmp_path / "logs"), log_format="json", display="none")

    [log] = (tmp_path / "logs").glob("*.json")
    assert "Key [redacted] may not use this model" in log.read_text()
    assert KEY not in log.read_text()


def test_a_space_around_a_key_is_left_out(kilo_config, proxy, monkeypatch):
    """A quoted value in .env can have one. No header may, and the error that says so quotes the key."""
    monkeypatch.setenv("COMPANY_LLM_KEY", f" {KEY} ")
    kilo_config(company=company(proxy.url))

    assert ask("company/model-a") == "PONG"
    assert proxy.seen[0].headers["x-proxy-key"] == KEY
    proxy.refused.append(KEY)
    with pytest.raises(Exception, match=r"Key \[redacted\] may not"):
        ask("company/model-a")


def test_a_models_own_headers_are_sent_with_the_providers(kilo_config, proxy):
    kilo_config(company=company(proxy.url, models={"model-a": MODEL_A | {"headers": {"x-route": "{env:COMPANY_LLM_KEY}", "x-team-id": 42}}, "model-b": MODEL_A | {"headers": None}}))

    ask("company/model-a")

    assert [proxy.seen[0].headers[name] for name in ("x-route", "x-team-id", "x-proxy-key")] == [KEY, "42", KEY]

    ask("company/model-b")

    assert (proxy.seen[1].headers["x-proxy-key"], "x-route" in proxy.seen[1].headers) == (KEY, False)


@pytest.mark.parametrize("model, key_header, key", [
    ("anthropic/claude-haiku-4-5", "x-api-key", "sk-the-users-own"),
    ("openai/gpt-5.2", "authorization", "Bearer sk-the-users-own"),
])  # fmt: skip
def test_the_users_own_key_goes_with_a_header_that_is_no_key(kilo_config, proxy, monkeypatch, model, key_header, key):
    provider = model.partition("/")[0]
    monkeypatch.setenv(f"{provider.upper()}_API_KEY", "sk-the-users-own")
    kilo_config(**{provider: {"options": {"baseURL": proxy.url, "headers": {"X-Team": "Platform"}}}})

    ask(model)

    assert (proxy.seen[0].headers["x-team"], proxy.seen[0].headers[key_header]) == ("Platform", key)
    assert targets.model_access("kilo", None, None, model)["api_key_env"] == f"{provider.upper()}_API_KEY"


def test_an_agent_whose_providers_key_isnt_set_is_left_out_and_the_run_goes_on(kilo_config):
    kilo_config(company=company(), openai={"options": {"baseURL": "https://o.example.com/v1"}})
    public = {"openai": {"models": {"gpt-5.2": MODEL_A}}}

    own = kilo_models.own_models({"agent": {"reviewer": {"model": "openai/gpt-5.2"}}}, public, functools.partial(kilo_models.answer_too, {}, "company/model-a", None, None))

    assert own.left_out == {"agent reviewer": "OPENAI_API_KEY is not set; put it in .env or the environment"}


def test_a_key_in_the_config_goes_to_openais_own_address_when_it_gives_no_other(kilo_config):
    kilo_config(openai={"options": {"apiKey": "{env:COMPANY_LLM_KEY}"}})

    client = docker_model.answering_model("openai/gpt-5.2", "openai/gpt-5.2", None, None, docker_model.own_provider("openai/gpt-5.2")).api

    assert (client.base_url, client.api_key) == ("https://api.openai.com/v1", KEY)


def test_a_model_whose_id_at_the_proxy_differs_from_its_name_is_asked_for_by_that_id(kilo_config, proxy):
    kilo_config(company=company(proxy.url, models={"model-a": MODEL_A | {"id": "vendor/model-a-2027"}}))

    ask("company/model-a")

    assert proxy.seen[0].model == "vendor/model-a-2027"
    assert kilo_models.asked_for("company/model-a") == "vendor/model-a-2027"  # the bridge leaves a name with a slash as it is


@pytest.mark.parametrize("model, path, key_header, key", [
    ("anthropic/claude-haiku-4-5", "/v1/messages", "x-api-key", KEY),
    ("openai/gpt-5.2", "/v1/responses", "authorization", f"Bearer {KEY}"),
])  # fmt: skip
def test_a_built_in_providers_own_address_and_key_are_used(kilo_config, proxy, model, path, key_header, key):
    provider = model.partition("/")[0]
    kilo_config(**{provider: {"options": {"baseURL": proxy.url, "apiKey": "{env:COMPANY_LLM_KEY}"}}})

    assert ask(model) == "PONG"

    [call] = proxy.seen
    assert (call.path, call.headers[key_header]) == (path, key)


def test_the_key_and_address_named_for_the_run_win_and_are_recorded(kilo_config, proxy, monkeypatch):
    """An address with no port is one that no client can call, so this fails if the config's is used."""
    kilo_config(anthropic={"options": {"baseURL": "no-address/v1", "apiKey": "{env:NOT_SET}"}})
    monkeypatch.setenv("TEAM_KEY", "sk-team")

    ask("anthropic/claude-haiku-4-5", api_key_env="TEAM_KEY", base_url=proxy.url)

    assert proxy.seen[0].headers["x-api-key"] == "sk-team"
    assert targets.model_access("kilo", "TEAM_KEY", proxy.url, "anthropic/claude-haiku-4-5") == {"api_key_env": "TEAM_KEY", "base_url": proxy.url}


@pytest.mark.parametrize("configured", [True, False], ids=["in the Kilo config", "with --base-url"])
def test_an_anthropic_proxy_is_sent_the_key_as_kilo_sends_it(kilo_config, proxy, monkeypatch, configured):
    """Kilo 7.10.0 sends x-api-key alone. Inspect's client sends a bearer token, which a proxy may not read."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-anthropic")
    if configured:
        kilo_config(anthropic={"options": {"baseURL": proxy.url}})

    ask("anthropic/claude-haiku-4-5", base_url=None if configured else proxy.url)

    [call] = proxy.seen
    assert (call.headers["x-api-key"], call.headers["authorization"]) == ("sk-anthropic", None)


def test_an_anthropic_token_goes_as_inspect_sends_it_to_the_address_given(kilo_config, proxy, monkeypatch):
    """As a bearer token, which is how Anthropic takes one."""
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "the-users-token")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-anthropic")

    ask("anthropic/claude-haiku-4-5", base_url=proxy.url)
    ask("anthropic/claude-haiku-4-5", api_key_env="ANTHROPIC_AUTH_TOKEN", base_url=proxy.url)

    assert [(call.headers["authorization"], call.headers["x-api-key"]) for call in proxy.seen] == [("Bearer the-users-token", None)] * 2


def test_an_anthropic_token_is_still_sent_beside_a_header_that_is_no_key(kilo_config, proxy, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "the-users-token")
    kilo_config(anthropic={"options": {"baseURL": proxy.url, "headers": {"X-Team": "Platform"}}})

    ask("anthropic/claude-haiku-4-5")

    assert (proxy.seen[0].headers["authorization"], proxy.seen[0].headers["x-team"]) == ("Bearer the-users-token", "Platform")


def test_the_users_anthropic_token_never_goes_to_a_company_that_needs_no_key(kilo_config, proxy, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "the-users-token")
    kilo_config(company=company(npm="@ai-sdk/anthropic", options={"baseURL": proxy.url}))

    ask("company/model-a")

    assert "the-users-token" not in str(proxy.seen[0].headers)
    assert proxy.seen[0].headers["x-api-key"] == "unused"  # what a provider that needs none is sent


@pytest.mark.parametrize("name", ["Authorization", "authorization"])
def test_a_header_the_config_gives_is_sent_as_it_is_there(kilo_config, proxy, name):
    options = {"baseURL": proxy.url, "headers": {name: "Token {env:COMPANY_LLM_KEY}"}}
    kilo_config(company=company(npm="@ai-sdk/anthropic", options=options), other=company(options=options))

    ask("company/model-a")
    ask("other/model-a")

    assert [call.headers.get_all("authorization") for call in proxy.seen] == [[f"Token {KEY}"]] * 2


def test_a_provider_the_config_says_nothing_about_connecting_to_is_left_to_inspect(kilo_config):
    kilo_config(anthropic={"models": {"claude-haiku-4-5": {"cost": PRICES}}})

    assert docker_model.answering_model("anthropic/claude-haiku-4-5", "anthropic/claude-haiku-4-5", None, None, docker_model.own_provider("anthropic/claude-haiku-4-5")) == "anthropic/claude-haiku-4-5"


@pytest.mark.parametrize("settings, environ, says", [
    (company(options={"baseURL": "https://p.example.com/v1", "apiKey": "{env:OTHER_KEY}"}), {}, "OTHER_KEY is not set"),
    (company(options={"baseURL": "https://p.example.com/v1", "apiKey": "{file:~/.key}"}), {}, "can't read {file:~/.key}; name a variable with {env:NAME}"),
    (company(options={"apiKey": "{env:COMPANY_LLM_KEY}"}), {}, "company in your global Kilo config has no baseURL"),
    (company("https://me:pw@p.example.com/v1"), {}, "company's address in your global Kilo config has a user, password or key in it"),
    (company("https://p.example.com/{env:COMPANY_LLM_KEY}/v1"), {}, "company's address in your global Kilo config has a user, password or key in it"),
    (company(), {"COMPANY_LLM_KEY": "a-key\nof-two-lines"}, "COMPANY_LLM_KEY has a line break in it, or another character that a request can't carry"),
    (company(options={"baseURL": "https://p.example.com/v1", "authToken": "t", "queryParams": {"v": "1"}}), {}, "can't send company's authToken, queryParams from your global Kilo config. Run it locally."),
    (company(options={"baseURL": "https://p.example.com/v1", "organization": "o", "project": "p"}), {}, "can't send company's organization, project from"),
    (company(models={"model-a": MODEL_A | {"provider": {"npm": "@ai-sdk/google"}}}), {}, "company/model-a has a provider setting of its own in your global Kilo config"),
    (company(npm="@ai-sdk/google"), {}, "@ai-sdk/openai-compatible, @ai-sdk/openai or @ai-sdk/anthropic; company's `npm` is @ai-sdk/google"),
    (company(npm=None), {}, "company's `npm` is not set"),  # Kilo then goes by models.dev's list, where a `google` has a package of its own
    (company(npm="@ai-sdk/anthropic"), {"ANTHROPIC_AUTH_TOKEN": "t"}, "and Inspect would use it instead of the key in your global Kilo config; unset it\n"),
    (company(npm="@ai-sdk/anthropic", options={"baseURL": "https://p.example.com/v1", "headers": {"x-route": "{env:COMPANY_LLM_KEY}"}}), {"ANTHROPIC_AUTH_TOKEN": "t"}, "instead of the key in your global Kilo config"),
    (company("https://p.example.com/team", npm="@ai-sdk/anthropic"), {}, "company's address in your global Kilo config must end in /v1 for an Anthropic model"),
])  # fmt: skip
def test_a_provider_that_docker_mode_cant_call_stops_the_run_with_a_reason(kilo_config, monkeypatch, settings, environ, says):
    kilo_config(company=settings)
    for name, value in environ.items():
        monkeypatch.setenv(name, value)

    with pytest.raises(ValueError) as refused:
        docker_model.answering_model("company/model-a", "company/model-a", None, None, docker_model.own_provider("company/model-a"))

    assert says in f"{refused.value}\n"
    assert not any(secret in str(refused.value) for secret in ("pw", KEY, "a-key"))


def test_the_containers_kilo_is_told_of_the_models_and_nothing_about_how_to_reach_them(kilo_config):
    options = {"apiKey": KEY, "reasoningEffort": "high", "mirrors": ["https://eu.example.com", "{env:OTHER_PROXY}", "eu"]}
    secret = {"headers": {"x-team": KEY}, "options": options}
    provider = company(api="https://llm-proxy.example.com/v1", name="Company", models={"model-a": MODEL_A | secret, "my-key": MODEL_A})
    kilo_config(company=provider)

    told = kilo_models.container_provider("company/model-a", {"baseURL": "http://localhost:13131/v1", "apiKey": "sk-none"})

    assert told == {"company": {
        "npm": "@ai-sdk/openai-compatible", "name": "Company",
        "options": {"baseURL": "http://localhost:13131/v1", "apiKey": "sk-none"},
        "models": {"model-a": MODEL_A | {"options": {"reasoningEffort": "high", "mirrors": ["eu"]}}, "my-key": MODEL_A},
    }}  # fmt: skip


@pytest.mark.parametrize("npm, asked", [("@ai-sdk/openai", {"company-model"}), ("@ai-sdk/openai-compatible", set()), ("@ai-sdk/anthropic", set())])
def test_a_provider_is_asked_in_openais_responses_format_only_if_kilo_calls_it_with_that_package(kilo_config, npm, asked):
    kilo_config(company=company(npm=npm, models={"model-a": MODEL_A | {"id": "company-model"}}))

    assert kilo_models.asked_in_responses(["company/model-a"]) == asked


def test_kilo_is_told_the_models_own_name_and_needs_no_public_list_for_it(kilo_config):
    kilo_config(company=company(), anthropic={"models": {"claude-in-house": MODEL_A}})

    assert kilo_models.bridge_kilo_model("company/model-a") == "company/model-a"
    assert kilo_models.bridge_kilo_model("anthropic/claude-in-house") == "anthropic/claude-in-house"
    assert kilo_models.container_list({"anthropic": {"models": {}}}, ["company/model-a", "anthropic/claude-in-house"]) == {"anthropic": {"models": {}}}
    with pytest.raises(ValueError, match="or one described in your global Kilo config; got 'company/model-b'"):
        kilo_models.bridge_kilo_model("company/model-b")


def test_the_run_is_recorded_as_using_the_providers_variable_and_address(kilo_config):
    kilo_config(company=company(), anthropic={"options": {"baseURL": "https://a.example.com/v1"}})

    assert targets.model_access("kilo", None, None, "company/model-a") == {
        "api_key_env": "COMPANY_LLM_KEY", "base_url": "https://llm-proxy.example.com/v1",
    }
    assert targets.model_access("kilo", None, None, "anthropic/m") == {"api_key_env": "ANTHROPIC_API_KEY", "base_url": "https://a.example.com/v1"}
    assert targets.model_access("claude-code", None, None, "anthropic/m") == {"api_key_env": "ANTHROPIC_API_KEY", "base_url": None}


def test_a_provider_without_an_address_is_recorded_as_calling_the_one_inspect_takes_from_the_environment(kilo_config, monkeypatch):
    kilo_config(company=company(npm="@ai-sdk/anthropic", options={"apiKey": "{env:COMPANY_LLM_KEY}"}))
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://a.example.com")

    assert docker_model.answering_model("company/model-a", "company/model-a", None, None, docker_model.own_provider("company/model-a")).api.client.base_url.host == "a.example.com"
    assert targets.model_access("kilo", None, None, "company/model-a") == {"api_key_env": "COMPANY_LLM_KEY", "base_url": "https://a.example.com"}


def test_a_key_written_in_the_config_is_recorded_as_no_variable_and_redacted(kilo_config):
    kilo_config(company=company(options={"baseURL": "https://p.example.com/v1", "apiKey": "sk-literal-0123"}))

    assert targets.model_access("kilo", None, None, "company/model-a")["api_key_env"] is None
    assert "sk-literal-0123" in docker_secrets()


def test_the_values_of_the_variables_the_config_names_are_redacted(kilo_config):
    kilo_config(company=company())

    assert KEY in docker_secrets()


@pytest.mark.parametrize("missing, npm, expected", [
    ("openai", "@ai-sdk/openai-compatible", "`openai` package"),
    ("anthropic", "@ai-sdk/anthropic", "`anthropic` package"),
    ("anthropic", "@ai-sdk/openai", None),
])  # fmt: skip
def test_the_package_the_providers_format_needs_is_checked_first(kilo_config, monkeypatch, missing, npm, expected):
    kilo_config(company=company(npm=npm))
    monkeypatch.setattr(cli.importlib.util, "find_spec", lambda name: None if name == missing else object())

    message = cli.missing_package("kilo", "docker", "company/model-a")

    assert (expected in message) if expected else message is None


@pytest.mark.parametrize("settings, environ, expected", [
    ({"company": company()}, {}, None),
    ({"anthropic": {"options": {"apiKey": "{env:K}"}}}, {}, None),  # which variable is missing is said when the task is built
    ({"anthropic": {"options": {"headers": {"x-key": "{env:K}"}}}}, {}, None),
    ({"anthropic": {"options": {"headers": {"x-route": "{env:K}"}}}}, {}, None),
    ({"anthropic": {"options": {"headers": {"X-Team": "Platform"}}}}, {}, "ANTHROPIC_API_KEY is not set; put it in .env or the environment"),
    ({"anthropic": {"options": {"baseURL": "https://a.example.com/v1"}}}, {}, "ANTHROPIC_API_KEY is not set; put it in .env or the environment"),
])  # fmt: skip
def test_a_run_whose_provider_brings_its_own_key_needs_no_other(kilo_config, tmp_path, settings, environ, expected):
    kilo_config(**settings)
    model = "company/model-a" if "company" in settings else "anthropic/claude-haiku-4-5"

    assert cli.missing_credential("kilo", "docker", None, {"HOME": str(tmp_path)} | environ, model=model) == expected


def test_a_claude_code_run_takes_nothing_from_the_kilo_config(kilo_config, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-anthropic")
    kilo_config(anthropic={"npm": "@ai-sdk/google", "options": {"baseURL": "https://a.example.com/v1"}})

    task = tasks.scenario_eval("agents-md.json", target="claude-code", model="anthropic/claude-haiku-4-5", evals_path="evals", execution="docker")

    assert task.model is None
    assert task.metadata["model_access"]["base_url"] is None
    assert cli.missing_package("claude-code", "docker", "anthropic/claude-haiku-4-5") is None


def test_a_task_on_the_companys_model_is_answered_by_it(kilo_config):
    kilo_config(company=company())

    task = tasks.scenario_eval("agents-md.json", target="kilo", model="company/model-a", evals_path="evals", execution="docker")

    assert str(task.model) == "company/model-a"
    assert task.model.model_args == {}  # Inspect logs them
    assert (task.metadata["model"], task.metadata["kilo_cli_model"]) == ("company/model-a", "company/model-a")


def test_a_name_the_user_gave_a_providers_model_is_answered_by_that_model(kilo_config, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-the-users-own")
    kilo_config(anthropic={"models": {"fast": MODEL_A | {"id": "claude-haiku-4-5"}}})

    task = tasks.scenario_eval("agents-md.json", target="kilo", model="anthropic/fast", evals_path="evals", execution="docker")

    assert str(task.model) == "anthropic/claude-haiku-4-5"
    assert task.metadata["model"] == "anthropic/fast"
