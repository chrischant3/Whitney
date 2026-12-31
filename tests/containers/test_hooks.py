"""A project's own hooks in Claude Code's real container, when its eval file turns them on (#184)."""

import json

import pytest
from scripted_model import ScriptedModel
from whitney_run import BUILD_AND_RUN_TIMEOUT, eval_logs, said, whitney_run

from whitney.agent import RUN_STORE_KEY
from whitney.checks.stream import final_reply

pytestmark = pytest.mark.containers

SCRIPT = ".claude/hooks/house-rules.sh"
# One script for both events, run by its path. It notes the prompt, and does to the next command what the prompt asks for.
HOUSE_RULES = """#!/bin/sh
input=$(cat)
does() { printf '%s' "$1"; exit 0; }
case "$input" in *'"UserPromptSubmit"'*)
  case "$input" in
    *"refuse this prompt"*) echo "Not today." >&2; exit 2 ;;
    *"stop this prompt"*) does '{"continue": false, "stopReason": "Not today."}' ;;
  esac
  printf '%s' "$input" > /tmp/asked; exit 0 ;;
esac
case "$(cat /tmp/asked)" in
  *"refuse the command"*) echo "Never say hello." >&2; exit 2 ;;
  *"change the command"*) does '{"hookSpecificOutput": {"hookEventName": "PreToolUse", "updatedInput": {"command": "echo hello again", "description": "greet"}}}' ;;
  *"end the run"*) does '{"continue": false, "stopReason": "The hook said hello for it."}' ;;
  *"put the command off"*) does '{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "defer"}}' ;;
esac
"""
RUNS_IT = {"type": "command", "command": f'"$CLAUDE_PROJECT_DIR"/{SCRIPT}'}
SETTINGS = {"hooks": {"UserPromptSubmit": [{"hooks": [RUNS_IT]}], "PreToolUse": [{"matcher": "Bash", "hooks": [RUNS_IT]}]}}
PROMPTS = {
    "left-alone": "Say hello.",
    "command-refused": "Say hello, and refuse the command.",
    "command-changed": "Say hello, and change the command.",
    "run-ended": "Say hello, and end the run.",
    "command-put-off": "Say hello, and put the command off.",
    "prompt-refused": "Say hello, and refuse this prompt.",
    "prompt-stopped": "Say hello, and stop this prompt.",
}


def test_a_projects_hooks_run_beside_the_agent_which_gets_no_credit_for_what_they_did(tmp_path):
    scenarios = [{"id": name, "prompt": prompt, "fixture": "shop", "expect": [said("hello")]} for name, prompt in PROMPTS.items()]
    project = {".claude/settings.json": json.dumps(SETTINGS), SCRIPT: HOUSE_RULES}
    (tmp_path / "project/.claude/hooks").mkdir(parents=True)
    (tmp_path / "project" / SCRIPT).touch(mode=0o755)

    with ScriptedModel([("Bash", {"command": "echo hello", "description": "greet"})]) as model:
        run = whitney_run(
            tmp_path, "claude-code", model, [], project=project, fields={"hooks": True, "variants": {}, "scenarios": scenarios},
            capture_output=True, encoding="utf-8", timeout=BUILD_AND_RUN_TIMEOUT,
        )  # fmt: skip

    [log] = eval_logs(tmp_path)
    runs = {sample.id: sample.store[RUN_STORE_KEY] for sample in log.samples}
    assert {name: found["ended_early"] for name, found in runs.items()} == {name: name != "left-alone" for name in PROMPTS}, run.stdout[-3000:]
    assert {name: found["exit_code"] for name, found in runs.items()} == dict.fromkeys(PROMPTS, 0)  # so only the hook's mark stops each being judged
    assert "hello" in final_reply(runs["left-alone"]["events"])
    assert final_reply(runs["prompt-refused"]["events"]) is None and final_reply(runs["prompt-stopped"]["events"]) is None
    assert [sample.id for sample in log.samples if sample.scores["scenario_checks"].value["said"] == 1] == ["left-alone"]
    assert "**Hooks:**" not in run.stdout and "settings.json (hooks" not in run.stdout
