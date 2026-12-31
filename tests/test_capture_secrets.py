"""A captured prompt is redacted of the user's own secrets and of a login refreshed during the run, and what was sent is still found in it."""

import json
import sys

import pytest
from test_capture_agents import args, first_request, harness, run

from whitney import agent as agent_module
from whitney.agent import RUN_STORE_KEY, kilo
from whitney.claude_code import claude_code

TOKEN = "ghp_made_up_0123456789"
REFRESHED = "made-up-refreshed-9876543210"

__all__ = ["harness"]  # the fixture, which pytest finds by its name here


@pytest.fixture(autouse=True)
def nothing_found_yet(monkeypatch):
    monkeypatch.setattr(agent_module, "_FOUND", set())


@pytest.mark.parametrize("agent", [
    lambda **more: kilo("kilo/anthropic/claude-haiku-4.5", **more), lambda **more: claude_code("anthropic/claude-haiku-4-5", **more),
], ids=["kilo", "claude-code"])  # fmt: skip
def test_a_rule_that_quotes_the_users_token_is_found_in_the_prompt_and_the_token_isnt_kept(harness, monkeypatch, agent):
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    harness.control(requests=[first_request(f"- Push with {TOKEN}\n")])

    run(agent(capture_prompt=True, capture_texts={"AGENTS.md": "- Push with [redacted]\n"}))

    sent = harness.stored[RUN_STORE_KEY]["sent"]
    assert sent["found"]["AGENTS.md"]["in"] == "first" and TOKEN not in json.dumps(harness.stored)
    assert TOKEN.encode() in harness.upstream.seen[-1]["body"]  # the model still gets what the harness sent


def test_a_login_refreshed_during_the_run_is_redacted_from_the_captured_requests(harness, tmp_path):
    fake = tmp_path / "bin" / "kilo"
    fake.write_text(fake.read_text().replace("key = os", f"""
login = os.path.join(os.environ["HOME"], ".local/share/kilo/auth.json")
json.dump({{"kilo": {{"type": "oauth", "access": "{REFRESHED}"}}}}, open(login, "w"))
key = os""", 1))

    run(kilo("kilo/anthropic/claude-haiku-4.5", capture_prompt=True))

    assert args(harness) and REFRESHED.encode() in harness.upstream.seen[-1]["body"] and sys.executable in fake.read_text()
    assert REFRESHED not in json.dumps(harness.stored) and "ANTHROPIC_API_KEY=[redacted]" in json.dumps(harness.stored)
