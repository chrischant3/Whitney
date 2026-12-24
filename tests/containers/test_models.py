"""Each target's real container, asked for models that its harness doesn't know, or that a subagent names (#233)."""

import json
from pathlib import Path

import pytest
from inspect_ai.log import list_eval_logs, read_eval_log
from scripted_model import ScriptedModel
from whitney_run import BUILD_AND_RUN_TIMEOUT, run_in_container, said, whitney_run

from whitney import kilo_models, targets
from whitney.agent import RUN_STORE_KEY
from whitney.checks.stream import final_reply
from whitney.costs import run_cost

pytestmark = pytest.mark.containers

RUN_AND_WAIT = {"capture_output": True, "encoding": "utf-8", "timeout": BUILD_AND_RUN_TIMEOUT}


def _listed(model_id: str, **more) -> dict:
    """An entry of models.dev's list, with the fields Kilo reads."""
    return {
        "id": model_id, "name": model_id, "attachment": True, "reasoning": True, "tool_call": True, "temperature": False,
        "release_date": "2027-01-01", "modalities": {"input": ["text"], "output": ["text"]},
        "limit": {"context": 200000, "output": 64000}, "cost": {"input": 7, "output": 30}, **more,
    }  # fmt: skip


def _provider(name: str, npm: str, *entries: dict) -> dict:
    return {"id": name, "name": name, "npm": npm, "env": [f"{name.upper()}_API_KEY"], "models": {entry["id"]: entry for entry in entries}}


# Claude 99 is in no Kilo's own list. GPT-5.1 stands for a model the vendor's list has marked deprecated and the Gateway's hasn't.
MODELS_DEV = {
    "anthropic": _provider("anthropic", "@ai-sdk/anthropic", _listed("claude-sonnet-99")),
    "openai": _provider("openai", "@ai-sdk/openai", _listed("gpt-5.1", status="deprecated")),
    "kilo": _provider("kilo", "@ai-sdk/openai-compatible", _listed("openai/gpt-5.1"), _listed("anthropic/claude-opus-99")),
}
KILOS_LIST = {".cache/kilo/models.json": json.dumps(MODELS_DEV)}  # as Kilo leaves it on a machine it has run on today


def test_kilos_container_finds_a_model_newer_than_itself_and_knows_its_price(tmp_path):
    with ScriptedModel([("bash", {"command": "echo hello", "description": "greet"})]) as model:
        run = whitney_run(tmp_path, "kilo", model, [said("hello")], "anthropic/claude-sonnet-99", home=KILOS_LIST, **RUN_AND_WAIT)

    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-3000:]
    # Two model calls a run, each of 1,000 tokens in at $7 a million and 100 out at $30.
    assert _costs(tmp_path) == [pytest.approx(0.02), pytest.approx(0.02)]


def test_kilos_container_finds_a_gateway_model_whose_vendor_calls_it_deprecated(tmp_path, monkeypatch):
    monkeypatch.setattr(kilo_models, "public_list", lambda: MODELS_DEV)
    agent = targets.build_agent("kilo", "kilo/openai/gpt-5.1", {"kilo": {}}, execution="docker")

    stored = run_in_container("kilo", [agent], tmp_path, model="mockllm/model")

    assert final_reply(stored[RUN_STORE_KEY]["events"]) == "Default output from mockllm/model"


SUBAGENTS = {
    "kilo": (
        ".kilo/agents/reviewer.md", "mode: subagent\nmodel: kilo/anthropic/claude-opus-99",  # the container has no Kilo Gateway
        ("task", {"subagent_type": "reviewer", "description": "Review it", "prompt": "Review the shop."}),
    ),
    "claude-code": (
        ".claude/agents/reviewer.md", "name: reviewer\nmodel: opus",
        ("Agent", {"subagent_type": "reviewer", "description": "Review it", "prompt": "Review the shop.", "run_in_background": False}),
    ),
}  # fmt: skip


@pytest.mark.parametrize("target", SUBAGENTS)
def test_a_subagent_that_names_its_own_model_is_answered_by_it(target, tmp_path):
    path, settings, call = SUBAGENTS[target]
    project = {path: f"---\ndescription: Reviews the shop.\n{settings}\n---\n\nReview it.\n"}
    if target == "kilo":  # one Docker mode can't run, which nobody calls
        project[".kilo/agents/translator.md"] = "---\ndescription: Translates.\nmode: subagent\nmodel: kilo/google/gemini-99\n---\n\nTranslate it.\n"
    main = {"kilo": "anthropic/claude-sonnet-99", "claude-code": "anthropic/claude-haiku-4-5"}[target]

    with ScriptedModel([call], others={"claude-opus": "Opus says the shop is tidy."}) as model:
        expect = [said("Opus says the shop is tidy")]
        gateway = {"KILO_API_KEY": "sk-not-a-real-key", "KILO_BASE_URL": f"{model.url}/v1"}
        run = whitney_run(tmp_path, target, model, expect, main, project=project, home=KILOS_LIST, environ=gateway, **RUN_AND_WAIT)

    assert run.returncode == 0, f"The tools returned:\n{model.last_reply}\n\n{run.stdout[-3000:]}{run.stderr[-3000:]}"


def _costs(folder: Path) -> list[float | None]:
    logs = [read_eval_log(info) for info in list_eval_logs(str(folder / "logs"))]
    return [run_cost(sample.store[RUN_STORE_KEY]["events"]) for log in logs for sample in log.samples]
