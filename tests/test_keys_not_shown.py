"""A key given where it would be shown or stored: in an address, or in the place of the name of its variable."""

import pytest
from test_cli import _no_model_calls, _run_args, consumer, recorded
from test_local_run_secrets import KEY, host

from whitney import cli, credentials, docker_model, evidence, targets
from whitney.agent import kilo, redact, url_credentials
from whitney.credentials import GatewayCredentials, resolve_gateway_credentials

__all__ = ["consumer", "host", "recorded"]  # fixtures, which pytest finds by their names here


# A key in an address


@pytest.mark.parametrize("url", [
    f"https://proxy.example/v1?api_key={KEY}", f"https://proxy.example/v1?team=a&access-token={KEY}#top", f"https://proxy.example/v1#key={KEY}",
    f"https://proxy.example/v1?x=1;apiKey={KEY}", f"https://proxy.example/v1?api%5Fkey={KEY}", f"https://proxy.example/v1?pass={KEY}",
])  # fmt: skip
def test_a_base_url_with_a_key_in_it_is_refused_without_repeating_it_and_nothing_runs(consumer, recorded, capsys, url):
    assert cli.main(_run_args(consumer, "--base-url", url)) == 2

    said = capsys.readouterr()
    assert (
        "whitney: error: --base-url can't have a key in it, because every run's log and the report name it. "
        "Put the address in your global Kilo config's provider settings instead\n"
    ) in said.err
    assert KEY not in said.out + said.err and recorded.calls == []


@pytest.mark.parametrize("url", [
    "https://proxy.example/v1?api-version=2024-10-21", "https://proxy.example/v1?key=", "https://proxy.example/v1?key={env:TEAM_KEY}",
    "https://proxy.example/v1?session=main", "https://proxy.example/v1?key", "https://proxy.example/key=abc-0123/v1",
])  # fmt: skip
def test_a_base_url_with_no_key_in_its_query_still_runs(consumer, recorded, url):
    assert cli.main(_run_args(consumer, "--base-url", url)) == 0
    assert recorded.calls[0][0].metadata["model_access"]["base_url"] == url


def test_a_key_in_the_query_of_a_providers_address_is_redacted_from_the_record_as_written_and_decoded(host):
    host.providers(company={"options": {"baseURL": "https://llm.example/v1?api-version=2024-10-21&key=made-up%2B0123456789"}})
    host.harness("echo 'GET /v1?api-version=2024-10-21&key=made-up%2B0123456789, key made-up+0123456789'")

    record = host.run(kilo("company/model-a"))

    assert "GET /v1?api-version=2024-10-21&key=[redacted], key [redacted]" in record


def test_a_login_and_a_key_in_one_address_are_both_secrets():
    hidden = url_credentials("https://eve:pw@llm.example/v1?token=made-up-0123")

    assert redact("eve:pw@llm.example and made-up-0123", hidden) == "[redacted] and [redacted]"


def test_the_scorer_hides_a_variable_and_a_file_that_the_base_url_names(tmp_path):
    (tmp_path / "key").write_text("made-up-file-0123")
    environ = {"HOME": str(tmp_path), "OF_THE_GATEWAY": "made-up-0123"}

    given = evidence.run_secrets("kilo", "local", None, environ, base_url=f"https://llm.example/{{env:OF_THE_GATEWAY}}/{{file:{tmp_path}/key}}")

    assert redact("made-up-0123, made-up-file-0123", given) == "[redacted], [redacted]"


def test_an_address_from_the_environment_with_a_key_in_it_is_logged_as_its_variable():
    environ = {"OPENAI_BASE_URL": f"https://llm.example/v1?key={KEY}", "OPENAI_API_KEY": "k"}

    assert docker_model.access("openai/gpt-5.1", None, None, None, environ)["base_url"] == "$OPENAI_BASE_URL"


def test_a_docker_run_refuses_an_address_with_a_key_in_the_users_kilo_config(host):
    host.providers(company={"npm": docker_model.CHAT, "options": {"baseURL": f"https://llm.example/v1?key={KEY}"}})

    with pytest.raises(ValueError, match="company's address in your global Kilo config has a user, password or key in it") as refused:
        docker_model.answering_model("company/m", "company/m", None, None, docker_model.own_provider("company/m"))

    assert KEY not in str(refused.value)


@pytest.mark.parametrize("url, shown", [
    (f"https://gw.example/api?key={KEY}", "$KILO_BASE_URL"), (f"https://gw.example/api#key={KEY}", "$KILO_BASE_URL"),
    (f"https://eve:{KEY}@gw.example/api", "$KILO_BASE_URL"), (f"https://eve:a?{KEY}@gw.example/api", "$KILO_BASE_URL"),
    ("https://gw.example/api", "https://gw.example/api"),
])  # fmt: skip
def test_the_credentials_command_shows_no_key_in_the_address(monkeypatch, capsys, url, shown):
    monkeypatch.setenv("KILO_API_KEY", "made-up-0123456789")
    monkeypatch.setenv("KILO_BASE_URL", url)

    assert credentials.main() == 0

    assert capsys.readouterr().out == f"Kilo Gateway credentials from KILO_API_KEY; base URL {shown}\n"
    assert repr(resolve_gateway_credentials()) == f"GatewayCredentials(base_url={shown!r}, source='KILO_API_KEY')"
    assert GatewayCredentials("k", url, "s").base_url == url  # which is still where it is sent


def test_a_refused_gateway_address_doesnt_show_its_query(tmp_path):
    with pytest.raises(credentials.CredentialsError) as refused:
        resolve_gateway_credentials({"KILO_BASE_URL": f"http://gw.example/api?key={KEY}", "KILO_API_KEY": "k"}, tmp_path / "none")

    assert str(refused.value) == "KILO_BASE_URL must be an https URL (http only to localhost); got one that could have a key in it"


# A key where a variable's name belongs


PASTED = ["sk-ant-made-up", "sk_live_made_up_0123", "made up", "0123", "AKIAMADEUP0123456789", "ABCDEFGHIJKLMNOP", "abcdefghijklmnop", "ghp_madeUp0"]


@pytest.mark.parametrize("target", ["kilo", "claude-code"])
@pytest.mark.parametrize("given", PASTED)
def test_a_key_given_as_the_name_of_its_variable_isnt_repeated(consumer, monkeypatch, capsys, target, given):
    _no_model_calls(monkeypatch)
    model = {"kilo": "company/model-a", "claude-code": "anthropic/claude-haiku-4-5"}[target]

    code = cli.main(["run", "--target", target, "--model", model, "--project-path", str(consumer.project), "--evals-path", str(consumer.evals), f"--api-key-env={given}"])

    said = capsys.readouterr()
    assert code == 2 and given not in said.out + said.err
    assert "--api-key-env, and {env:NAME} in a Kilo config, take the name of a variable, such as ANTHROPIC_API_KEY" in said.err


@pytest.mark.parametrize("target, model, execution", [
    ("kilo", "company/model-a", "local"), ("kilo", "openai/gpt-5.1", "docker"), ("claude-code", "anthropic/claude-haiku-4-5", "local"),
])
def test_no_agent_is_built_with_a_key_for_a_variables_name_which_inspect_would_log(target, model, execution):
    with pytest.raises(ValueError, match="take the name of a variable") as refused:
        targets.build_agent(target, model, {target: {}}, execution=execution, api_key_env="sk-ant-made-up")

    assert "made-up" not in str(refused.value)


@pytest.mark.parametrize("name", ["TEAM_KEY", "TEAM_KEY_2", "team_key", "KEY", "_KEY", "ABCDEFGHIJKLMNO", "TeamKey"])
def test_a_variable_that_isnt_set_is_still_named(name):
    assert cli.missing_credential("kilo", "local", name, {}, model="p/m") == f"{name} is not set; put it in .env or the environment"
    targets.build_agent("kilo", "p/m", {"kilo": {}}, api_key_env=name)


def test_the_refusal_says_what_to_do():
    assert cli.missing_credential("kilo", "local", "sk-ant-made-up", {}, model="p/m") == (
        "the name given for a key's variable could be the key itself, so it isn't shown here, and no variable of that name is set. "
        "--api-key-env, and {env:NAME} in a Kilo config, take the name of a variable, such as ANTHROPIC_API_KEY: put the key in .env or the environment under one"
    )


def test_any_name_will_do_for_a_variable_that_is_set(monkeypatch):
    monkeypatch.setenv("teamKey2026abcdefg", "made-up-0123456789")

    assert cli.missing_credential("kilo", "local", "teamKey2026abcdefg", model="p/m") is None
    targets.build_agent("kilo", "p/m", {"kilo": {}}, api_key_env="teamKey2026abcdefg")


def test_a_key_in_the_place_of_a_name_in_the_kilo_config_isnt_repeated_by_docker_mode():
    with pytest.raises(ValueError, match="take the name of a variable") as refused:
        docker_model.filled("Bearer {env:sk_live_made_up_0123}", {})

    assert "made_up" not in str(refused.value)
