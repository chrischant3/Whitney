"""Where a Kilo login and a key are sent in a run with --base-url."""

import json

import pytest
from test_cli import _run_args, consumer, recorded
from test_local_run_secrets import Host, host

from whitney import cli
from whitney.agent import kilo
from whitney.docker_model import answering_model

__all__ = ["consumer", "host", "recorded"]  # fixtures, which pytest finds by their names here

GATEWAY = "kilo/anthropic/claude-haiku-4.5"
ELSEWHERE = "https://gateway.example/v1"


@pytest.fixture
def logged_in(host) -> Host:
    host.login.write_text(json.dumps({"kilo": {"type": "oauth", "access": "made-up-access-0123"}}))
    host.harness("cat \"$KILO_CONFIG\"")
    return host


@pytest.mark.parametrize("url, points_at", [
    (ELSEWHERE, "gateway.example"), ("https://notkilo.ai/v1", "notkilo.ai"), ("https://api.kilo.ai.example/v1", "api.kilo.ai.example"),
    ("http://127.0.0.1:8080/v1", "127.0.0.1"), ("https://gateway.example\\@api.kilo.ai/v1", "gateway.example"),
    ("https://{env:ELSEWHERE}.kilo.ai/v1", "gateway.example"), ("https://{file:x}.kilo.ai", "{file"),
    ("https://apixkilo.ai", "apixkilo.ai"), ("https://{env:NOT_SET_ANYWHERE}gateway.example/v1", "gateway.example"),
])  # fmt: skip
def test_a_kilo_login_isnt_given_to_a_local_run_that_would_send_it_elsewhere(logged_in, url, points_at):
    logged_in.monkeypatch.setenv("ELSEWHERE", "gateway.example/x")

    with pytest.raises(ValueError) as refused:
        kilo(GATEWAY, base_url=url)

    assert str(refused.value) == (
        f"--base-url points at {points_at}, not Kilo, so your Kilo login won't be sent there. "
        "Name a variable that holds a key for that gateway with --api-key-env instead."
    )


def test_a_kilo_login_isnt_sent_to_kilo_in_the_clear(logged_in):
    with pytest.raises(ValueError, match=r"^--base-url must be an https URL \(http only to localhost\); got 'http://api.kilo.ai/v1'$"):
        kilo(GATEWAY, base_url="http://api.kilo.ai/v1")


@pytest.mark.parametrize("url", ["https://api.kilo.ai/api/gateway", "https://eu.api.kilo.ai/v1", "https://kilo.ai", "https://API.KILO.AI:443/v1"])
def test_a_kilo_login_still_goes_to_kilo(logged_in, url):
    assert url in logged_in.run(kilo(GATEWAY, base_url=url))


def test_a_key_of_the_gateways_own_is_sent_where_the_user_says(logged_in):
    logged_in.monkeypatch.setenv("TEAM_KEY", "made-up-team-0123")

    assert ELSEWHERE in logged_in.run(kilo(GATEWAY, api_key_env="TEAM_KEY", base_url=ELSEWHERE))
    logged_in.providers(kilo={"options": {"apiKey": "{env:TEAM_KEY}"}})
    assert ELSEWHERE in logged_in.run(kilo(GATEWAY, base_url=ELSEWHERE))


def test_other_settings_for_the_gateway_dont_stand_in_for_a_key(logged_in):
    for settings in ({"name": "Ours"}, {"options": {"timeout": 1}}, {"options": {"apiKey": ""}}):
        logged_in.providers(kilo=settings)
        with pytest.raises(ValueError, match="not Kilo, so your Kilo login won't be sent there"):
            kilo(GATEWAY, base_url=ELSEWHERE)


def test_docker_mode_has_its_own_check_when_inspect_is_given_the_address(logged_in):
    kilo(GATEWAY, base_url=ELSEWHERE, execution="docker")

    with pytest.raises(ValueError, match="^--base-url points at gateway.example, not Kilo"):
        answering_model(GATEWAY, GATEWAY, None, ELSEWHERE)


def test_only_a_kilo_login_is_kept_from_another_address(logged_in):
    assert ELSEWHERE in logged_in.run(kilo("company/model-a", base_url=ELSEWHERE))  # another provider's model, which the login isn't for
    logged_in.login.write_text(json.dumps({"company": {"type": "api", "key": "made-up-0123"}}))
    assert ELSEWHERE in logged_in.run(kilo(GATEWAY, base_url=ELSEWHERE))  # and no Kilo login to send
    logged_in.login.unlink()
    assert ELSEWHERE in logged_in.run(kilo(GATEWAY, base_url=ELSEWHERE))


def test_a_run_that_would_send_the_kilo_login_elsewhere_exits_2(consumer, recorded, logged_in, capsys):
    args = _run_args(consumer, "--base-url", ELSEWHERE)
    args[args.index("test-provider/test-model")] = GATEWAY

    assert cli.main(args) == 2

    assert "whitney: error: --base-url points at gateway.example, not Kilo" in capsys.readouterr().err and recorded.calls == []


@pytest.mark.parametrize("url, warns", [
    ("http://proxy.example/v1", True), ("HTTP://127.0.0.1.proxy.example", True), ("http://localhost.proxy.example/v1", True),
    ("https://proxy.example/v1", False), ("http://localhost:8080/v1", False), ("http://127.0.0.1", False), ("http://127.8.8.8:9", False), ("http://[::1]:9/v1", False),
])  # fmt: skip
def test_a_key_sent_over_plain_http_to_another_machine_is_warned_of_and_the_run_goes_on(consumer, recorded, capsys, url, warns):
    assert cli.main(_run_args(consumer, "--base-url", url)) == 0

    warning = "warning: --base-url is plain http, so anyone on the way there can read the key and all that the model is sent. Use https if that server has it"
    assert (warning in capsys.readouterr().err) is warns


def test_a_run_without_a_base_url_is_warned_of_nothing(consumer, recorded, capsys):
    assert cli.main(_run_args(consumer)) == 0
    assert "plain http" not in capsys.readouterr().err
