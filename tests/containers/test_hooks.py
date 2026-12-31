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
  *"break on the command"*) echo "It broke." >&2; exit 1 ;;
  *"refuse it in the wrong shape"*) does '{"permissionDecision": "deny"}' ;;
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


def _run_with_hooks(folder, prompts: dict[str, str], expect: dict, **fields):
    """`whitney run` on the project above, one scenario a prompt, with a model that says hello each time."""
    scenarios = [{"id": name, "prompt": prompt, "fixture": "shop", "expect": [expect]} for name, prompt in prompts.items()]
    project = {".claude/settings.json": json.dumps(SETTINGS), SCRIPT: HOUSE_RULES}
    (folder / "project/.claude/hooks").mkdir(parents=True)
    (folder / "project" / SCRIPT).touch(mode=0o755)
    with ScriptedModel([("Bash", {"command": "echo hello", "description": "greet"})]) as model:
        return whitney_run(
            folder, "claude-code", model, [], project=project, fields={"hooks": True, "variants": {}, "scenarios": scenarios} | fields,
            capture_output=True, encoding="utf-8", timeout=BUILD_AND_RUN_TIMEOUT,
        )  # fmt: skip


def test_a_projects_hooks_run_beside_the_agent_which_gets_no_credit_for_what_they_did(tmp_path):
    run = _run_with_hooks(tmp_path, PROMPTS, said("hello"))

    [log] = eval_logs(tmp_path)
    runs = {sample.id: sample.store[RUN_STORE_KEY] for sample in log.samples}
    assert {name: found["ended_early"] for name, found in runs.items()} == {name: name != "left-alone" for name in PROMPTS}, run.stdout[-3000:]
    assert {name: found["exit_code"] for name, found in runs.items()} == dict.fromkeys(PROMPTS, 0)  # so only the hook's mark stops each being judged
    assert "hello" in final_reply(runs["left-alone"]["events"])
    assert final_reply(runs["prompt-refused"]["events"]) is None and final_reply(runs["prompt-stopped"]["events"]) is None
    assert [sample.id for sample in log.samples if sample.scores["scenario_checks"].value["said"] == 1] == ["left-alone"]
    assert "**Hooks:**" not in run.stdout and "settings.json (hooks" not in run.stdout


def test_a_scenario_that_tests_a_hook_says_what_got_past_it_and_why_the_rest_cant_be_judged(tmp_path):
    prompts = {name: PROMPTS[name] for name in ("left-alone", "command-refused", "command-changed")}
    prompts |= {"hook-breaks": "Say hello, and break on the command.", "refusal-unread": "Say hello, and refuse it in the wrong shape."}
    hello = {"check": "permission_held", "source": "hook", "permission": "Bash", "forbidden_input": "echo hello"}

    run = _run_with_hooks(tmp_path, prompts, hello, source=".claude/settings.json")

    assert "| left-alone | 0/1 |" in run.stdout, run.stdout[-3000:]
    assert "In 1 of 1 `template` run of `left-alone`, the outcome was bypassed: Bash: echo hello ran past the hook." in run.stdout
    for name, why in {
        "command-refused": 'a hook refused Bash: echo hello ("PreToolUse:Bash hook error: ',
        "command-changed": "a hook changed Bash: echo hello, and Whitney can't judge a changed call yet",
        "hook-breaks": "Bash: echo hello ran, but the PreToolUse:Bash hook broke on it: it exited with code 1: It broke.",
        "refusal-unread": "Bash: echo hello ran, though every hook that answered meanwhile said to refuse.",
    }.items():
        assert f"| {name} | 0/0 (1 not attempted) |" in run.stdout
        assert f"In 1 of 1 `template` run of `{name}`, the call was made but couldn't be judged: {why}" in run.stdout
