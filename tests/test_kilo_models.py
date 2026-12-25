"""The model list Whitney gives Kilo in its container, which has no network to download one (#233).

tests/containers/ checks that the real Kilo reads it.
"""

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from whitney import kilo_models

HAIKU = {"id": "claude-haiku-4-5", "cost": {"input": 1, "output": 5}, "limit": {"context": 200000, "output": 64000}}
GPT = {"id": "gpt-5.1", "status": "deprecated", "cost": {"input": 1.25, "output": 10}}
GATEWAY_GPT = {"id": "openai/gpt-5.1", "cost": {"input": 1.25, "output": 10}}
GATEWAY_SONNET = {"id": "anthropic/claude-sonnet-4.5", "cost": {"input": 3, "output": 15}}
MODELS_DEV = {
    "anthropic": {"id": "anthropic", "npm": "@ai-sdk/anthropic", "models": {"claude-haiku-4-5": HAIKU}},
    "openai": {"id": "openai", "npm": "@ai-sdk/openai", "models": {"gpt-5.1": GPT}},
    "kilo": {"id": "kilo", "models": {"openai/gpt-5.1": GATEWAY_GPT, "anthropic/claude-sonnet-4.5": GATEWAY_SONNET}},
    "google": {"id": "google", "models": {"gemini-3": {"id": "gemini-3"}}},
}
MINUTE = 60


@pytest.fixture
def models_dev(monkeypatch):
    """A local stand-in for models.dev. Its `asked` counts the requests; set `body` to change the answer, and `promised` to cut it short."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            server.asked += 1
            refused = "urllib" in self.headers["User-Agent"]  # models.dev does the same, seen 2026-12-24
            self.send_response(403 if refused else 200)
            self.send_header("Content-Length", str(0 if refused else server.promised or len(server.body)))
            self.end_headers()
            self.wfile.write(b"" if refused else server.body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.asked, server.body, server.promised = 0, json.dumps(MODELS_DEV).encode(), None
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(kilo_models, "MODELS_URL", f"http://127.0.0.1:{server.server_address[1]}/api.json")
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture(autouse=True)
def hosts_copy(monkeypatch, tmp_path):
    """Where Kilo keeps its copy on this machine. There is none until a test writes one."""
    monkeypatch.setattr(kilo_models, "HOSTS_COPY", tmp_path / "kilo/models.json")


def _kilos_copy(home, models, age):
    copy = home / "kilo/models.json"
    copy.parent.mkdir()
    copy.write_text(models if isinstance(models, str) else json.dumps(models), encoding="utf-8")
    os.utime(copy, (time.time() - age, time.time() - age))


def test_a_list_kilo_has_just_downloaded_is_used_as_it_is(models_dev, tmp_path):
    _kilos_copy(tmp_path, {"anthropic": {"models": {}}}, age=4 * MINUTE)

    assert kilo_models.public_list() == {"anthropic": {"models": {}}}
    assert models_dev.asked == 0


def test_an_older_list_which_can_lack_todays_model_is_replaced_by_a_download(models_dev, tmp_path):
    _kilos_copy(tmp_path, {"anthropic": {"models": {}}}, age=6 * MINUTE)

    assert kilo_models.public_list() == MODELS_DEV


def test_a_machine_without_kilo_downloads_the_list_and_leaves_nothing_behind(models_dev, tmp_path):
    assert kilo_models.public_list() == MODELS_DEV
    assert list(tmp_path.iterdir()) == []


def test_an_older_list_isnt_used_when_models_dev_cant_be_reached_since_the_containers_kilo_may_have_a_newer_one(tmp_path):
    _kilos_copy(tmp_path, MODELS_DEV, age=6 * MINUTE)

    assert kilo_models.public_list() is None


def test_a_download_that_broke_off_counts_as_none(models_dev):
    models_dev.promised = len(models_dev.body) + 1

    assert kilo_models.public_list() is None


@pytest.mark.parametrize("answer", ["<html>Sign in to the hotel's wifi</html>", "[]", '["gpt-5.1"]', "null"])
def test_an_answer_that_isnt_a_model_list_counts_as_none(models_dev, tmp_path, answer):
    _kilos_copy(tmp_path, answer, age=MINUTE)
    models_dev.body = answer.encode()

    assert kilo_models.public_list() is None


def test_the_containers_list_has_the_two_providers_the_bridge_serves():
    listed = kilo_models.container_list(MODELS_DEV, ["anthropic/claude-haiku-4-5"])

    assert set(listed) == {"anthropic", "openai"}
    assert listed["anthropic"] == MODELS_DEV["anthropic"]


@pytest.mark.parametrize("model, vendor, told, entry", [
    ("kilo/openai/gpt-5.1", "openai", "gpt-5.1", GATEWAY_GPT),  # the vendor's entry says deprecated, and Kilo leaves those out
    ("kilo/anthropic/claude-sonnet-4.5", "anthropic", "claude-sonnet-4-5", GATEWAY_SONNET),  # the vendor has no entry
    ("kilo/anthropic/claude-haiku-4.5", "anthropic", "claude-haiku-4-5", HAIKU),  # the Gateway has none yet, so the vendor's will do
])  # fmt: skip
def test_a_gateway_model_is_listed_under_the_name_kilo_is_told(model, vendor, told, entry):
    listed = kilo_models.container_list(MODELS_DEV, [model])

    assert listed[vendor]["models"][told] == {**entry, "id": told}


def test_making_the_containers_list_doesnt_change_the_one_it_came_from():
    before = json.dumps(MODELS_DEV)

    kilo_models.container_list(MODELS_DEV, ["kilo/openai/gpt-5.1"])

    assert json.dumps(MODELS_DEV) == before


@pytest.mark.parametrize("model", [
    "anthropic/claude-haiku-9",  # no such model
    "kilo/anthropic/claude-haiku-9",  # nor on the Gateway
    "anthropic/claude-haiku-4.5",  # the Gateway's spelling, which Anthropic doesn't know
    "openai/gpt-5.1",  # Kilo leaves a deprecated one out in a local run too
])  # fmt: skip
def test_a_model_kilo_wouldnt_find_is_refused_by_name(model):
    with pytest.raises(ValueError, match=f"{model}.*models.dev"):
        kilo_models.container_list(MODELS_DEV, [model])


@pytest.mark.parametrize("model", ["openai/gpt-5.1", "kilo/openai/gpt-5.1"])
def test_a_list_without_a_vendor_at_all_refuses_its_models(model):
    without_openai = {name: MODELS_DEV[name] for name in ("anthropic", "kilo")}

    with pytest.raises(ValueError, match=model):
        kilo_models.container_list(without_openai, [model])


def test_the_refusal_says_what_was_looked_at_and_what_to_do():
    with pytest.raises(ValueError) as refused:
        kilo_models.listed(MODELS_DEV, "openai/gpt-9")

    assert str(refused.value) == (
        "Docker mode can't run openai/gpt-9: models.dev's list, which Whitney gives the container's Kilo, doesn't have it "
        "or marks it deprecated. Check the name, or run it locally."
    )


@pytest.mark.parametrize("model, told", [
    ("kilo/anthropic/claude-haiku-4.5", "anthropic/claude-haiku-4-5"), ("kilo/openai/gpt-5.1", "openai/gpt-5.1"),
    ("anthropic/claude-haiku-4-5", "anthropic/claude-haiku-4-5"), ("openai/gpt-5.1", "openai/gpt-5.1"),
])  # fmt: skip
def test_the_containers_kilo_is_told_the_vendors_name_for_a_model(model, told):
    assert kilo_models.bridge_kilo_model(model) == told


@pytest.mark.parametrize("model", ["kilo/google/gemini-3", "google/gemini-3", "kilo/anthropic", "anthropic/", "anthropic", "anthropic/claude/haiku"])
def test_a_model_the_bridge_doesnt_serve_is_refused_with_two_that_it_does(model):
    with pytest.raises(ValueError) as refused:
        kilo_models.bridge_kilo_model(model)

    assert str(refused.value) == (
        "Docker mode needs an Anthropic or OpenAI model, e.g. kilo/anthropic/claude-haiku-4.5 or "
        f"anthropic/claude-haiku-4-5, or one described in your global Kilo config; got {model!r}. Run other models locally."
    )


def _naming(*models: str, **more) -> dict:
    """What `kilo debug config` prints of a project with an agent for each of `models`: a0, a1 and so on."""
    return {"agent": {f"a{index}": {"model": model, "prompt": "Help.", **more} for index, model in enumerate(models)}}


def test_an_agent_and_a_command_are_told_the_containers_name_for_their_model():
    config = _naming("kilo/openai/gpt-5.1") | {"command": {"plain": {"template": "Do it."}, "tidy": {"model": "anthropic/claude-haiku-4-5"}}}

    own = kilo_models.own_models(config, MODELS_DEV)

    assert own.names == {"openai/gpt-5.1": "kilo/openai/gpt-5.1", "anthropic/claude-haiku-4-5": "anthropic/claude-haiku-4-5"}
    assert own.config == {"agent": {"a0": {"model": "openai/gpt-5.1"}}, "command": {"tidy": {"model": "anthropic/claude-haiku-4-5"}}}
    assert own.left_out == {}


@pytest.mark.parametrize("model, why", [
    ("kilo/google/gemini-3", "needs an Anthropic or OpenAI model"),
    ("kilo/kilo-auto/balanced", "needs an Anthropic or OpenAI model"),
    ("openai/gpt-5.1", "marks it deprecated"),
])  # fmt: skip
def test_an_agent_whose_model_docker_cant_run_is_given_a_name_kilo_wont_find_and_doesnt_stop_the_others(model, why):
    own = kilo_models.own_models(_naming(model, "anthropic/claude-haiku-4-5"), MODELS_DEV)

    assert own.config == {"agent": {"a0": {"model": f"not-in-docker-mode/{model}"}, "a1": {"model": "anthropic/claude-haiku-4-5"}}}
    assert list(own.names) == ["anthropic/claude-haiku-4-5"]
    [(who, reason)] = own.left_out.items()
    assert who == "agent a0" and model in reason and why in reason


def test_an_agent_that_is_switched_off_isnt_looked_at():
    config = _naming("kilo/google/gemini-3", "openai/gpt-5.2", disable=True)
    config["agent"]["on"] = {"model": "anthropic/claude-haiku-4-5", "disable": False}

    own = kilo_models.own_models(config, MODELS_DEV)

    assert (list(own.config["agent"]), own.left_out) == (["on"], {})


def test_without_a_list_only_the_vendor_says_whether_docker_can_run_an_agents_model():
    own = kilo_models.own_models(_naming("anthropic/claude-opus-99", "kilo/google/gemini-3"), None)

    assert own.names == {"anthropic/claude-opus-99": "anthropic/claude-opus-99"}
    assert list(own.left_out) == ["agent a1"]
