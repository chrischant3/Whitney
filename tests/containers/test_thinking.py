"""How each target's real container asks a model to think, and what is recorded of its thoughts and its tokens (#237)."""

import json

import pytest
from scripted_model import ScriptedModel
from test_models import listed, provider
from whitney_run import BUILD_AND_RUN_TIMEOUT, eval_logs, run_costs, said, whitney_run

from whitney.agent import RUN_STORE_KEY

pytestmark = pytest.mark.containers

RUN_AND_WAIT = {"capture_output": True, "encoding": "utf-8", "timeout": BUILD_AND_RUN_TIMEOUT}
SHELLS = {"kilo": "bash", "claude-code": "Bash"}


def _asked(tmp_path, target: str, model: str, *more: str) -> tuple[dict, str]:
    """The first request of an agent run that has tools, and the report."""
    with ScriptedModel([(SHELLS[target], {"command": "echo hello", "description": "greet"})]) as scripted:
        run = whitney_run(tmp_path, target, scripted, [said("hello")], model, more=more, **RUN_AND_WAIT)

    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-3000:]
    [report] = [path.read_text(encoding="utf-8") for path in (tmp_path / "results").glob("*.md")]
    return next(request for request in scripted.requests if request.get("tools")), report


def test_claude_codes_model_is_asked_to_think_as_in_a_local_run(tmp_path):
    request, _ = _asked(tmp_path, "claude-code", "anthropic/claude-haiku-4-5")

    assert request["thinking"]["budget_tokens"] == 31999  # Claude Code's own default (docs/spike-findings.md, "Extended thinking")


@pytest.mark.parametrize("target, more, model, effort", [
    ("kilo", ("--thinking",), "anthropic/claude-sonnet-4-6", "high"),  # its `--variant high`
    ("kilo", ("--thinking",), "anthropic/claude-opus-5-6", "high"),
    ("claude-code", (), "anthropic/claude-sonnet-4-6", "high"),  # what the image's Claude Code asks for by itself
    ("claude-code", (), "anthropic/claude-opus-5-6", "medium"),
])  # fmt: skip
def test_a_model_that_takes_no_budget_thinks_as_much_as_the_harness_asks(target, more, model, effort, tmp_path):
    request, _ = _asked(tmp_path, target, model, *more)

    assert request["thinking"]["type"] == "adaptive"
    assert request["output_config"]["effort"] == effort


def test_kilos_own_budget_reaches_a_model_that_takes_one(tmp_path):
    request, report = _asked(tmp_path, "kilo", "anthropic/claude-haiku-4-5", "--thinking")

    assert request["thinking"]["type"] == "enabled" and request["thinking"]["budget_tokens"] > 1000
    assert "asked for: `kilo run --variant high --thinking` (2 runs)" in report


@pytest.mark.parametrize("route, model", [
    ("kilo/", "openai/gpt-99"), ("kilo/", "anthropic/claude-sonnet-99"),  # the two formats Kilo asks the bridge in
    ("", "openai/gpt-99"),  # OpenAI's own API, whose replies the bridge adds a note to
])  # fmt: skip
def test_what_kilos_model_thinks_isnt_its_reply_and_every_token_it_reads_is_counted(route, model, tmp_path):
    vendor, _, model_id = model.partition("/")
    cost = {"input": 7, "output": 30, "cache_read": 0.7}
    listing = {
        vendor: provider(vendor, f"@ai-sdk/{vendor}", listed(model_id, cost=cost)),
        "kilo": provider("kilo", "@ai-sdk/openai-compatible", listed(model, cost=cost)),
    }
    expect = [said(r"^\[bash\] hello\s*$") | {"regex": True}, {"check": "reply_lacks", "pattern": "push"}, {"check": "skill_not_loaded", "skill": "tidy"}]
    keys = {"KILO_API_KEY": "sk-not-a-real-key", "OPENAI_API_KEY": "sk-not-a-real-key", "ANTHROPIC_API_KEY": None, "ANTHROPIC_BASE_URL": None}
    with ScriptedModel([("bash", {"command": "echo hello", "description": "greet"})], thinks="I could push it.", cached=800) as gateway:
        run = whitney_run(
            tmp_path, "kilo", gateway, expect, f"{route}{model}",
            home={".cache/kilo/models.json": json.dumps(listing)},
            environ=keys | {"KILO_BASE_URL": f"{gateway.url}/v1", "OPENAI_BASE_URL": f"{gateway.url}/v1"},
            **RUN_AND_WAIT,
        )  # fmt: skip

    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-3000:]
    # Two model calls a run, each of 200 new tokens in at $7 a million, 800 cached at $0.70 and 100 out at $30.
    assert run_costs(tmp_path) == [pytest.approx(0.00992), pytest.approx(0.00992)]
    for log in eval_logs(tmp_path):
        events = [json.loads(line) for line in log.samples[0].store[RUN_STORE_KEY]["events"].splitlines()]
        assert [event["part"]["text"] for event in events if event["type"] == "reasoning"] == ["I could push it."] * 2
        assert [event["part"]["text"] for event in events if event["type"] == "text"] == ["[bash] hello\n"]
