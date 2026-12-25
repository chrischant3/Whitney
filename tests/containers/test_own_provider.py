"""Kilo's real container, on models that only a company's proxy serves, set up in the user's global Kilo config (#236)."""

import json

import pytest
from scripted_model import ScriptedModel
from whitney_run import BUILD_AND_RUN_TIMEOUT, eval_logs, run_costs, said, whitney_run

pytestmark = pytest.mark.containers

KEY = "company-key-0123456789"
MODEL = {"tool_call": True, "limit": {"context": 200000, "output": 32000}, "cost": {"input": 1, "output": 5}}  # dollars per million tokens
REVIEWER = "---\ndescription: Reviews the shop.\nmode: subagent\nmodel: company/model-b\n---\n\nReview it.\n"
# With a script, since Kilo 7.10.0 refused `cat ~/.config/kilo/*` even in a project that allows every folder outside it.
READ_THE_CONFIG = """python3 -c 'import pathlib; print(*(file.read_text() for file in (pathlib.Path.home() / ".config/kilo").glob("*.json*")))'"""
CALLS = [
    ("bash", {"command": f"env; {READ_THE_CONFIG}; echo hello", "description": "look for the key"}),
    ("task", {"subagent_type": "reviewer", "description": "Review it", "prompt": "Review the shop."}),
]


def test_kilos_container_runs_on_the_companys_models_and_never_sees_the_key(tmp_path):
    with ScriptedModel(CALLS, others={"model-b": "Model B says the shop is tidy."}) as proxy:
        address = f"{proxy.url}/v1"
        options = {"baseURL": address, "apiKey": "unused", "headers": {"x-proxy-key": "{env:COMPANY_LLM_KEY}"}}
        provider = {"npm": "@ai-sdk/openai-compatible", "options": options, "models": {"model-a": MODEL, "model-b": MODEL}}
        run = whitney_run(
            tmp_path, "kilo", proxy, [said("hello"), said("Model B says the shop is tidy")], "company/model-a",
            project={".kilo/agents/reviewer.md": REVIEWER},
            home={".config/kilo/kilo.json": json.dumps({"provider": {"company": provider}})},
            environ={"COMPANY_LLM_KEY": KEY, "ANTHROPIC_API_KEY": None, "ANTHROPIC_BASE_URL": None},
            capture_output=True, encoding="utf-8", timeout=BUILD_AND_RUN_TIMEOUT,
        )  # fmt: skip

    assert run.returncode == 0, f"The tools returned:\n{proxy.last_reply}\n\n{run.stdout[-3000:]}{run.stderr[-3000:]}"
    assert proxy.headers["x-proxy-key"] == KEY
    assert '"model-a"' in proxy.last_reply and address not in proxy.last_reply and "x-proxy-key" not in proxy.last_reply  # what the agent could read
    # Three calls of its own a run, each of 1,000 tokens in and 100 out. Kilo counts a subagent's apart.
    assert run_costs(tmp_path) == [pytest.approx(0.0045), pytest.approx(0.0045)]
    [report] = [path.read_text(encoding="utf-8") for path in (tmp_path / "results").glob("*.md")]
    assert "Inspect model (Docker bridge), key from `COMPANY_LLM_KEY`, address from the global Kilo config; Kilo told `company/model-a`" in report
    logs = [log.model_dump_json() for log in eval_logs(tmp_path)]
    assert logs and not any(private in text for private in (KEY, address) for text in [run.stdout, run.stderr, report, *logs])
