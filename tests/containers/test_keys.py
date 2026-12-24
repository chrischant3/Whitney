"""The key and address that a Docker run's model calls use, as seen where they arrive (#234)."""

from pathlib import Path

import pytest
from inspect_ai.log import list_eval_logs, read_eval_log
from scripted_model import ScriptedModel
from whitney_run import BUILD_AND_RUN_TIMEOUT, said, whitney_run

pytestmark = pytest.mark.containers

TEAM_KEY = "sk-team-key-0123456789"
PRINT_ITS_ENVIRONMENT = {"command": "env; echo hello", "description": "look around"}  # where a key would show, if it had one


def test_a_kilo_run_calls_the_address_it_was_given_with_the_key_it_was_named(tmp_path):
    with ScriptedModel([("bash", PRINT_ITS_ENVIRONMENT)]) as model:
        address = f"{model.url}/v1"
        given = ("--api-key-env", "TEAM_KEY", "--base-url", address)
        run = _run(tmp_path, "kilo", model, given, {"ANTHROPIC_BASE_URL": None})

    _used_only_the_teams_key(tmp_path, run, model, address)


def test_a_claude_code_run_uses_the_key_it_was_named_and_the_address_in_the_environment(tmp_path):
    with ScriptedModel([("Bash", PRINT_ITS_ENVIRONMENT)]) as model:
        run = _run(tmp_path, "claude-code", model, ("--api-key-env", "TEAM_KEY"), {})

    _used_only_the_teams_key(tmp_path, run, model, model.url)


def _run(folder, target, model, given, environ):
    environ |= {"TEAM_KEY": TEAM_KEY, "ANTHROPIC_API_KEY": None}
    how = {"capture_output": True, "encoding": "utf-8", "timeout": BUILD_AND_RUN_TIMEOUT}
    return whitney_run(folder, target, model, [said("hello")], more=given, environ=environ, **how)


def _used_only_the_teams_key(folder: Path, run, model: ScriptedModel, address: str) -> None:
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-3000:]
    assert model.keys == {TEAM_KEY}
    [report] = [path.read_text(encoding="utf-8") for path in (folder / "results").glob("*.md")]
    assert f"Inspect model (Docker bridge), key from `TEAM_KEY`, base URL `{address}`" in report
    logs = [read_eval_log(info).model_dump_json() for info in list_eval_logs(str(folder / "logs"))]
    assert logs and not any(TEAM_KEY in text for text in [run.stdout, run.stderr, report, *logs])
