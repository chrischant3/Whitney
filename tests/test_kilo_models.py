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
HOUR = 60 * 60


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


def test_the_list_kilo_downloaded_today_is_used_as_it_is(models_dev, tmp_path):
    _kilos_copy(tmp_path, {"anthropic": {"models": {}}}, age=23 * HOUR)

    assert kilo_models.public_list() == {"anthropic": {"models": {}}}
    assert models_dev.asked == 0


def test_an_older_list_is_replaced_by_a_download(models_dev, tmp_path):
    _kilos_copy(tmp_path, {"anthropic": {"models": {}}}, age=25 * HOUR)

    assert kilo_models.public_list() == MODELS_DEV


def test_a_machine_without_kilo_downloads_the_list_and_leaves_nothing_behind(models_dev, tmp_path):
    assert kilo_models.public_list() == MODELS_DEV
    assert list(tmp_path.iterdir()) == []


def test_an_older_list_is_better_than_none_when_models_dev_cant_be_reached(tmp_path):
    _kilos_copy(tmp_path, MODELS_DEV, age=400 * HOUR)

    assert kilo_models.public_list() == MODELS_DEV


def test_an_older_list_is_better_than_a_download_that_broke_off(models_dev, tmp_path):
    _kilos_copy(tmp_path, {"anthropic": {"models": {}}}, age=25 * HOUR)
    models_dev.promised = len(models_dev.body) + 1

    assert kilo_models.public_list() == {"anthropic": {"models": {}}}


def test_there_is_no_list_when_models_dev_cant_be_reached_and_kilo_has_no_copy(tmp_path):
    assert kilo_models.public_list() is None


@pytest.mark.parametrize("answer", ["<html>Sign in to the hotel's wifi</html>", "[]", "null"])
def test_an_answer_that_isnt_a_model_list_counts_as_none(models_dev, tmp_path, answer):
    _kilos_copy(tmp_path, answer, age=HOUR)
    models_dev.body = answer.encode()

    assert kilo_models.public_list() is None


def test_the_containers_list_has_the_two_providers_the_bridge_serves():
    listed = kilo_models.container_list(MODELS_DEV, ["anthropic/claude-haiku-4-5"])

    assert set(listed) == {"anthropic", "openai"}
    assert listed["anthropic"] == MODELS_DEV["anthropic"]


@pytest.mark.parametrize("model, vendor, told, entry", [
    ("kilo/openai/gpt-5.1", "openai", "gpt-5.1", GATEWAY_GPT),  # the vendor's entry says deprecated, and Kilo leaves those out
    ("kilo/anthropic/claude-sonnet-4.5", "anthropic", "claude-sonnet-4-5", GATEWAY_SONNET),  # the vendor has no entry
])  # fmt: skip
def test_a_gateway_model_is_listed_as_the_gateway_lists_it_under_the_name_kilo_is_told(model, vendor, told, entry):
    listed = kilo_models.container_list(MODELS_DEV, [model])

    assert listed[vendor]["models"][told] == {**entry, "id": told}


def test_making_the_containers_list_doesnt_change_the_one_it_came_from():
    before = json.dumps(MODELS_DEV)

    kilo_models.container_list(MODELS_DEV, ["kilo/openai/gpt-5.1"])

    assert json.dumps(MODELS_DEV) == before


@pytest.mark.parametrize("model", [
    "anthropic/claude-haiku-9",  # no such model
    "kilo/anthropic/claude-haiku-4.5",  # the vendor's, but not one the Gateway serves
    "openai/gpt-5.1",  # Kilo leaves a deprecated one out in a local run too
])  # fmt: skip
def test_a_model_kilo_wouldnt_find_is_refused_by_name(model):
    with pytest.raises(ValueError, match=f"{model}.*models.dev"):
        kilo_models.container_list(MODELS_DEV, [model])


def test_a_list_without_a_provider_at_all_refuses_its_models():
    with pytest.raises(ValueError, match="openai/gpt-5.1"):
        kilo_models.container_list({"anthropic": MODELS_DEV["anthropic"]}, ["openai/gpt-5.1"])
