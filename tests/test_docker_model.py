"""The key and address a Docker run's model calls use, on the host (#234). tests/containers/ checks where real calls go."""

import json

import pytest

from whitney import cli, docker_model

HAIKU, OPUS = "anthropic/claude-haiku-4-5", "anthropic/claude-opus-5-6"
GATEWAY = "kilo/openai/gpt-5.1"


@pytest.fixture(autouse=True)
def no_keys_of_the_developers(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))  # where Kilo keeps its login
    for provider in ("ANTHROPIC", "OPENAI", "KILO", "INSPECT_EVAL_MODEL"):
        for name in ("API_KEY", "BASE_URL", "AUTH_TOKEN"):
            monkeypatch.delenv(f"{provider}_{name}", raising=False)


def test_without_a_key_or_address_of_its_own_a_run_leaves_the_model_to_inspect():
    assert docker_model.answering_model(HAIKU, HAIKU, None, None) == HAIKU


def test_a_key_whose_calls_go_elsewhere_isnt_checked_with_anthropic(monkeypatch):
    monkeypatch.setattr(cli.claude_code, "key_refused", lambda key: True)
    environ = {"ANTHROPIC_API_KEY": "sk-ant"}

    assert "refused the key in ANTHROPIC_API_KEY" in cli.refused_credential("claude-code", "docker", None, environ)
    assert cli.refused_credential("claude-code", "docker", None, environ | {"ANTHROPIC_BASE_URL": "https://p.example.com"}) is None


def test_the_key_named_for_the_run_is_the_one_its_calls_use(monkeypatch):
    monkeypatch.setenv("TEAM_KEY", "sk-team")

    model = docker_model.answering_model(HAIKU, HAIKU, "TEAM_KEY", None)

    assert str(model) == HAIKU
    assert model.api.api_key == "sk-team"


def test_a_named_key_that_isnt_set_is_never_replaced_by_another(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-someone-elses")

    with pytest.raises(ValueError, match="^TEAM_KEY is not set"):
        docker_model.answering_model(HAIKU, HAIKU, "TEAM_KEY", None)


def test_a_named_key_that_inspect_would_ignore_is_refused(monkeypatch):
    monkeypatch.setenv("TEAM_KEY", "sk-team")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "token")

    with pytest.raises(ValueError) as refused:
        docker_model.answering_model(HAIKU, HAIKU, "TEAM_KEY", None)

    assert str(refused.value) == (
        "ANTHROPIC_AUTH_TOKEN is set, and Inspect would use it instead of the key in TEAM_KEY; unset it, or leave out --api-key-env"
    )
    assert docker_model.answering_model("openai/gpt-5.2", "openai/gpt-5.2", "TEAM_KEY", None).api.api_key == "sk-team"


def test_the_token_that_inspect_uses_can_be_the_one_named(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "token")

    client = docker_model.answering_model(HAIKU, HAIKU, "ANTHROPIC_AUTH_TOKEN", None).api.client

    assert (client.auth_token, client.api_key) == ("token", None)


@pytest.mark.parametrize("given, called", [
    ("https://proxy.example.com/v1", "https://proxy.example.com"),  # Kilo's Anthropic address ends in /v1, and Anthropic's own client adds it
    ("https://proxy.example.com/v1/", "https://proxy.example.com"),
    ("https://proxy.example.com/v1/team/v1", "https://proxy.example.com/v1/team"),
])  # fmt: skip
def test_an_address_means_the_same_to_inspect_as_it_does_to_a_local_kilo(monkeypatch, given, called):
    monkeypatch.setenv("TEAM_KEY", "sk-team")

    assert docker_model.answering_model(HAIKU, HAIKU, "TEAM_KEY", given).api.base_url == called


@pytest.mark.parametrize("given", ["https://proxy.example.com/team", "https://proxy.example.com/teamv1", "https://proxy.example.com/v1/team", "https://proxy.example.com/v1X"])
def test_an_anthropic_address_that_inspect_would_call_differently_from_a_local_kilo_is_refused(monkeypatch, given):
    """Kilo calls /team/messages, and Inspect /team/v1/messages."""
    monkeypatch.setenv("TEAM_KEY", "sk-team")

    with pytest.raises(ValueError, match="^--base-url must end in /v1 for an Anthropic model in Docker mode, where Inspect always calls an address below /v1$"):
        docker_model.answering_model(HAIKU, HAIKU, "TEAM_KEY", given)


def test_an_openai_address_is_used_as_it_is_given(monkeypatch):
    monkeypatch.setenv("TEAM_KEY", "sk-team")

    model = docker_model.answering_model("openai/gpt-5.2", "openai/gpt-5.2", "TEAM_KEY", "https://proxy.example.com/v1")

    assert model.api.base_url == "https://proxy.example.com/v1"


@pytest.mark.parametrize("given, called", [(None, "https://api.kilo.ai/api/gateway"), ("https://proxy.example.com/v1", "https://proxy.example.com/v1")])
def test_a_gateway_model_needs_no_key_but_the_one_named(monkeypatch, given, called):
    monkeypatch.setenv("TEAM_KEY", "sk-team")

    model = docker_model.answering_model(GATEWAY, GATEWAY, "TEAM_KEY", given)

    assert (model.api.api_key, model.api.base_url) == ("sk-team", called)


def test_a_gateway_address_with_a_login_in_it_is_refused_since_inspect_would_log_it(monkeypatch):
    monkeypatch.setenv("TEAM_KEY", "sk-team")
    monkeypatch.setenv("KILO_BASE_URL", "https://me:proxy-password@proxy.example.com/v1")

    with pytest.raises(ValueError) as refused:
        docker_model.answering_model(GATEWAY, GATEWAY, "TEAM_KEY", None)

    assert str(refused.value) == (
        "KILO_BASE_URL has a user or password in it, which the log would show in a run with --api-key-env; "
        "put the key in KILO_API_KEY instead, and leave out --api-key-env"
    )
    given = "https://proxy.example.com/v1"
    assert docker_model.answering_model(GATEWAY, GATEWAY, "TEAM_KEY", given).api.base_url == given


def test_a_gateway_address_that_a_key_cant_go_to_is_named_by_where_it_was_given(monkeypatch):
    monkeypatch.setenv("TEAM_KEY", "sk-team")
    monkeypatch.setenv("KILO_BASE_URL", "http://proxy.example.com/v1")

    with pytest.raises(ValueError, match="^KILO_BASE_URL must be an https URL"):
        docker_model.answering_model(GATEWAY, GATEWAY, "TEAM_KEY", None)
    with pytest.raises(ValueError, match="^--base-url must be an https URL"):
        docker_model.answering_model(GATEWAY, GATEWAY, "TEAM_KEY", "http://other.example.com/v1")


SERVICES = [
    ("anthropic/bedrock/made-up", "ANTHROPIC_BEDROCK_BASE_URL"), ("anthropic/bedrock/made-up", "BEDROCK_ANTHROPIC_BASE_URL"),
    ("anthropic/vertex/made-up", "ANTHROPIC_VERTEX_BASE_URL"), ("anthropic/vertex/made-up", "VERTEX_ANTHROPIC_BASE_URL"),
    ("anthropic/azure/made-up", "AZUREAI_ANTHROPIC_BASE_URL"), ("anthropic/azure/made-up", "AZURE_ANTHROPIC_BASE_URL"),
    ("openai/azure/made-up", "AZUREAI_OPENAI_BASE_URL"), ("openai/azure/made-up", "AZURE_OPENAI_BASE_URL"), ("openai/azure/made-up", "AZURE_OPENAI_ENDPOINT"),
    ("openai/bedrock/made-up", "BEDROCK_OPENAI_BASE_URL"), ("openai/bedrock/made-up", "AWS_BEDROCK_BASE_URL"),
]  # fmt: skip


@pytest.fixture
def no_services(monkeypatch):
    for _, variable in SERVICES:
        monkeypatch.delenv(variable, raising=False)


@pytest.mark.parametrize("key", [None, "TEAM_KEY"])
@pytest.mark.parametrize("address", ["https://team:made-up-pw-0123@llm.example.com", "https://llm.example.com/k3y-made-up-0123456789", "https://llm.example.com/?code=k3y0123456789"])
@pytest.mark.parametrize("model, variable", SERVICES)
def test_a_login_or_key_in_the_address_of_a_service_that_inspect_calls_by_itself_is_refused(no_services, monkeypatch, model, variable, address, key):
    monkeypatch.setenv("TEAM_KEY", "sk-team")
    monkeypatch.setenv(variable, address)

    with pytest.raises(ValueError) as refused:
        docker_model.answering_model(model, model, key, None)

    assert str(refused.value) == (
        f"{variable} could have a user, password or key in it, which can't be kept out of the log for {model}; take it out of the address"
    )


@pytest.mark.parametrize("address", ["https://llm.example.com", "https://llm.example.com/anthropic/us-east-1/v1", "https://llm.example.com/?api-version=2024-10-21"])
@pytest.mark.parametrize("model, variable", SERVICES)
def test_any_other_address_of_such_a_service_still_works(no_services, monkeypatch, model, variable, address):
    monkeypatch.setenv(variable, address)

    assert docker_model.answering_model(model, model, None, None) == model


@pytest.mark.parametrize("model", dict.fromkeys(model for model, _ in SERVICES))
def test_such_a_service_works_at_its_usual_address(no_services, monkeypatch, model):
    monkeypatch.delenv("INSPECT_EVAL_MODEL_BASE_URL", raising=False)

    assert docker_model.answering_model(model, model, None, None) == model


def test_only_the_address_that_inspect_would_call_counts(no_services, monkeypatch):
    """It takes the first that is set, and its own variable for any address last."""
    with_a_key, bedrock = "https://llm.example.com/k3y-made-up-0123456789", "anthropic/bedrock/made-up"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant")
    monkeypatch.setenv("BEDROCK_ANTHROPIC_BASE_URL", with_a_key)
    monkeypatch.setenv("ANTHROPIC_BEDROCK_BASE_URL", "https://llm.example.com")
    assert docker_model.answering_model(bedrock, bedrock, None, None) == bedrock
    assert docker_model.answering_model(HAIKU, HAIKU, None, None) == HAIKU

    monkeypatch.setenv("ANTHROPIC_BEDROCK_BASE_URL", "")
    monkeypatch.delenv("BEDROCK_ANTHROPIC_BASE_URL")
    monkeypatch.setenv("INSPECT_EVAL_MODEL_BASE_URL", with_a_key)
    with pytest.raises(ValueError, match="^INSPECT_EVAL_MODEL_BASE_URL could have a user, password or key in it"):
        docker_model.answering_model(bedrock, bedrock, None, None)


def test_the_services_and_their_variables_are_inspects(no_services, monkeypatch):
    from inspect_ai.model._providers import openai
    from inspect_ai.model._providers.anthropic import AZURE_ANTHROPIC_BASE_URL_VARS

    assert list(docker_model.SERVICE_ADDRESSES["anthropic/azure/"]) == AZURE_ANTHROPIC_BASE_URL_VARS
    assert list(docker_model.SERVICE_ADDRESSES["openai/azure/"]) == openai.AZURE_OPENAI_BASE_URL_VARS
    assert list(docker_model.SERVICE_ADDRESSES["openai/bedrock/"]) == openai.BEDROCK_OPENAI_BASE_URL_VARS


def test_the_users_kilo_login_is_never_sent_to_an_address_that_isnt_kilos(tmp_path):
    login = tmp_path / "kilo/auth.json"
    login.parent.mkdir()
    login.write_text(json.dumps({"kilo": {"type": "api", "key": "from-login"}}), encoding="utf-8")

    with pytest.raises(ValueError, match="^--base-url points at proxy.example.com, not Kilo, so your Kilo login won't be sent there"):
        docker_model.answering_model(GATEWAY, GATEWAY, None, "https://proxy.example.com/v1")
    assert docker_model.answering_model(GATEWAY, GATEWAY, None, "https://eu.kilo.ai/gateway").api.api_key == "from-login"


def test_a_subagents_model_has_the_runs_key_if_it_is_the_same_providers(monkeypatch):
    monkeypatch.setenv("TEAM_KEY", "sk-team")

    assert docker_model.answering_model(OPUS, HAIKU, "TEAM_KEY", None).api.api_key == "sk-team"
    assert docker_model.answering_model("openai/gpt-5.2", HAIKU, "TEAM_KEY", None) == "openai/gpt-5.2"


@pytest.mark.parametrize("model, given, environ, expected", [
    (HAIKU, (None, None), {}, {"api_key_env": "ANTHROPIC_API_KEY", "base_url": None}),
    (HAIKU, ("TEAM_KEY", "https://p.example.com/v1"), {}, {"api_key_env": "TEAM_KEY", "base_url": "https://p.example.com/v1"}),
    (HAIKU, (None, None), {"ANTHROPIC_AUTH_TOKEN": "t"}, {"api_key_env": "ANTHROPIC_AUTH_TOKEN", "base_url": None}),
    (HAIKU, (None, None), {"ANTHROPIC_BASE_URL": "https://p.example.com"}, {"api_key_env": "ANTHROPIC_API_KEY", "base_url": "https://p.example.com"}),
    (HAIKU, (None, None), {"ANTHROPIC_BASE_URL": "https://me:pw@p.example.com"}, {"api_key_env": "ANTHROPIC_API_KEY", "base_url": "$ANTHROPIC_BASE_URL"}),
    (HAIKU, (None, None), {"ANTHROPIC_BASE_URL": "https://me:8080/pw@p.example.com"}, {"api_key_env": "ANTHROPIC_API_KEY", "base_url": "$ANTHROPIC_BASE_URL"}),
    (HAIKU, (None, None), {"OPENAI_BASE_URL": "https://p.example.com"}, {"api_key_env": "ANTHROPIC_API_KEY", "base_url": None}),
    (HAIKU, (None, None), {"INSPECT_EVAL_MODEL_BASE_URL": "https://i.example.com"}, {"api_key_env": "ANTHROPIC_API_KEY", "base_url": "https://i.example.com"}),
    (HAIKU, (None, None), {"INSPECT_EVAL_MODEL_BASE_URL": "https://i.example.com", "ANTHROPIC_BASE_URL": "https://p.example.com"},
     {"api_key_env": "ANTHROPIC_API_KEY", "base_url": "https://p.example.com"}),
    (GATEWAY, (None, None), {"INSPECT_EVAL_MODEL_BASE_URL": "https://i.example.com"}, {"api_key_env": None, "base_url": None}),
    ("openai/gpt-5.2", (None, None), {"ANTHROPIC_AUTH_TOKEN": "t"}, {"api_key_env": "OPENAI_API_KEY", "base_url": None}),
    ("kilo/openai/gpt-5.1", (None, None), {"KILO_API_KEY": "k"}, {"api_key_env": "KILO_API_KEY", "base_url": None}),
    ("kilo/openai/gpt-5.1", (None, None), {}, {"api_key_env": None, "base_url": None}),  # the user's Kilo login
])  # fmt: skip
def test_the_record_names_what_inspect_used_and_never_a_key(model, given, environ, expected):
    assert docker_model.access(model, *given, None, environ) == expected


@pytest.mark.parametrize("address", [
    "https://p.example.com/path-part-Zq83mLt/v1", "https://p.example.com/v1?region=eu",
    "https://p.example.com/k3y/v1",  # too short to be found in a reply, but not written here
])  # fmt: skip
def test_only_an_address_that_could_have_a_key_in_it_is_recorded_by_its_variable(address):
    def recorded(address: str, base_url: str | None = None) -> str:
        return docker_model.access("openai/gpt-5.2", None, base_url, None, {"OPENAI_BASE_URL": address})["base_url"]

    assert recorded(address) == "$OPENAI_BASE_URL"
    assert recorded(address, base_url=address) == address  # --base-url is recorded as given
    for ordinary in ("https://p.example.com/openai/v1", "http://127.0.0.1:8080/v1beta/openai/", "https://p.example.com/team-gateway/v1"):
        assert recorded(ordinary) == ordinary
