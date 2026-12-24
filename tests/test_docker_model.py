"""The key and address a Docker run's model calls use, on the host (#234). tests/containers/ checks where real calls go."""

import json

import pytest

from whitney import docker_model, targets

HAIKU, OPUS = "anthropic/claude-haiku-4-5", "anthropic/claude-opus-5-6"
GATEWAY = "kilo/openai/gpt-5.1"


@pytest.fixture(autouse=True)
def no_keys_of_the_developers(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))  # where Kilo keeps its login
    for provider in ("ANTHROPIC", "OPENAI", "KILO"):
        for name in ("API_KEY", "BASE_URL", "AUTH_TOKEN"):
            monkeypatch.delenv(f"{provider}_{name}", raising=False)


def test_without_a_key_or_address_of_its_own_a_run_leaves_the_model_to_inspect():
    assert docker_model.answering_model(HAIKU, HAIKU, None, None) == HAIKU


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


@pytest.mark.parametrize("given, called", [
    ("https://proxy.example.com/v1", "https://proxy.example.com"),  # Kilo's Anthropic address ends in /v1, and Anthropic's own client adds it
    ("https://proxy.example.com/v1/", "https://proxy.example.com"),
    ("https://proxy.example.com/team", "https://proxy.example.com/team"),
])  # fmt: skip
def test_an_address_means_the_same_to_inspect_as_it_does_to_a_local_kilo(monkeypatch, given, called):
    monkeypatch.setenv("TEAM_KEY", "sk-team")

    assert docker_model.answering_model(HAIKU, HAIKU, "TEAM_KEY", given).api.base_url == called


def test_an_openai_address_is_used_as_it_is_given(monkeypatch):
    monkeypatch.setenv("TEAM_KEY", "sk-team")

    model = docker_model.answering_model("openai/gpt-5.2", "openai/gpt-5.2", "TEAM_KEY", "https://proxy.example.com/v1")

    assert model.api.base_url == "https://proxy.example.com/v1"


@pytest.mark.parametrize("given, called", [(None, "https://api.kilo.ai/api/gateway"), ("https://proxy.example.com/v1", "https://proxy.example.com/v1")])
def test_a_gateway_model_needs_no_key_but_the_one_named(monkeypatch, given, called):
    monkeypatch.setenv("TEAM_KEY", "sk-team")

    model = docker_model.answering_model(GATEWAY, GATEWAY, "TEAM_KEY", given)

    assert (model.api.api_key, model.api.base_url) == ("sk-team", called)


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
    (HAIKU, (None, None), {"OPENAI_BASE_URL": "https://p.example.com"}, {"api_key_env": "ANTHROPIC_API_KEY", "base_url": None}),
    ("openai/gpt-5.2", (None, None), {"ANTHROPIC_AUTH_TOKEN": "t"}, {"api_key_env": "OPENAI_API_KEY", "base_url": None}),
    ("kilo/openai/gpt-5.1", (None, None), {"KILO_API_KEY": "k"}, {"api_key_env": "KILO_API_KEY", "base_url": None}),
    ("kilo/openai/gpt-5.1", (None, None), {}, {"api_key_env": None, "base_url": None}),  # the user's Kilo login
])  # fmt: skip
def test_the_record_names_what_inspect_used_and_never_a_key(model, given, environ, expected):
    assert targets.docker_access(model, *given, environ) == expected
