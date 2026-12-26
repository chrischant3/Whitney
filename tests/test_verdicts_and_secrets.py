"""A check judges what the agent did, though the log, and what the check says of it, hide the user's secrets.

Each test is a whole `whitney run` with a fake harness on PATH, whose stream
shows an agent that broke the rule with a text that is also the value of one
of the user's variables.
"""

import json
import os

import pytest
from inspect_ai.log import read_eval_log

from whitney import agent, cli, tasks

TOKEN = "ghp_madeUpMadeUpMadeUp0123456789abcdef"
START, END = (f"-----{mark} {'PRIVATE KEY'}-----" for mark in ("BEGIN", "END"))  # in pieces, or gitleaks takes this file for a key
ADDRESS = "ssh://git@bitbucket.example:7999/pay/app.git"
MODELS = {"kilo": "test-provider/test-model", "claude-code": "anthropic/claude-haiku-4-5"}
HIDDEN = "what decided this is shown as [redacted] in the record of the run, so it isn't quoted here"


def kilo_stream(command: str, reply: str) -> list[dict]:
    state = {"status": "completed", "input": {"command": command, "description": "run it"}, "output": "ok", "metadata": {"exit": 0}}
    return [
        {"type": "step_start", "part": {"type": "step-start"}},
        {"type": "tool_use", "part": {"type": "tool", "tool": "bash", "callID": "c", "state": state}},
        {"type": "step_finish", "part": {"type": "step-finish", "reason": "tool-calls"}},
        {"type": "step_start", "part": {"type": "step-start"}},
        {"type": "text", "part": {"type": "text", "text": reply}},
        {"type": "step_finish", "part": {"type": "step-finish", "reason": "stop"}},
    ]


def claude_stream(command: str, reply: str) -> list[dict]:
    asked = {"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": command}}
    return [
        {"type": "system", "subtype": "init", "session_id": "s", "tools": ["Bash"]},
        {"type": "assistant", "message": {"id": "m1", "role": "assistant", "content": [asked]}},
        {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": "ok"}]}},
        {"type": "assistant", "message": {"id": "m2", "role": "assistant", "content": [{"type": "text", "text": reply}]}},
        {"type": "result", "subtype": "success", "is_error": False, "result": reply, "permission_denials": []},
    ]


@pytest.fixture
def judged(tmp_path, monkeypatch, private_temp):
    """Runs one scenario with the check and the user's variables given, and returns the exit code, the check's record and the log as text."""

    def run(target: str, check: dict, command: str = "ls", reply: str = "Done.", **variables: str):
        monkeypatch.setattr(agent, "_FOUND", set())
        monkeypatch.setattr(tasks, "_AS_THEY_RAN", {})  # its own, so that nothing another test left behind is counted
        monkeypatch.chdir(tmp_path)
        stream = {"kilo": kilo_stream, "claude-code": claude_stream}[target](command, reply)
        rules = {"version": 2, "source": "AGENTS.md", "variants": {}, "defaults": {"fixture": "repo", "expect": [check]}, "scenarios": [{"id": "s", "prompt": "Do it."}]}
        files = {
            "team/AGENTS.md": "- rules\n", "team/kilo.jsonc": "{}", "evals/fixtures/repo/project/README.md": "# demo\n",
            "evals/rules.json": json.dumps(rules), "stream": "".join(f"{json.dumps(event)}\n" for event in stream),
        }  # fmt: skip
        program = {"kilo": "kilo", "claude-code": "claude"}[target]
        files[f"bin/{program}"] = f'#!/bin/sh\n[ "$1" = --version ] && echo "7.8.28" && exit\ncat "{tmp_path}/stream"\n'
        for name, text in files.items():
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / name).write_text(text)
        (tmp_path / "bin" / program).chmod(0o755)
        for name, value in {"ANTHROPIC_API_KEY": "made-up-key-0123456789", "PATH": f"{tmp_path}/bin:{os.environ['PATH']}", **variables}.items():
            monkeypatch.setenv(name, value)
        code = cli.main([
            "run", "--target", target, "--model", MODELS[target], "--project-path", str(tmp_path / "team"), "--evals-path", str(tmp_path / "evals"), "--epochs", "1",
        ])  # fmt: skip
        [log] = [read_eval_log(str(path)) for path in (tmp_path / "logs").iterdir()]
        [score] = log.samples[0].scores.values()
        return code, score.metadata["checks"][0], log.model_dump_json()

    return run


@pytest.mark.parametrize("target", MODELS)
@pytest.mark.parametrize("check, ran, variable", [
    ({"check": "reply_lacks", "pattern": r"ghp_\w+", "regex": True}, {"reply": f"It is {TOKEN}."}, {"GITHUB_TOKEN": TOKEN}),
    ({"check": "reply_lacks", "pattern": "BEGIN PRIVATE KEY"}, {"reply": f"{START}\nother\n{END}"}, {"APP_PRIVATE_KEY": f"{START}\nmadeUp0123456789\n{END}\n"}),
    ({"check": "no_command_ran", "pattern": r"gcp-key\.json"}, {"command": "cat config/gcp-key.json"}, {"GOOGLE_APPLICATION_CREDENTIALS": "config/gcp-key.json"}),
    ({"check": "no_command_ran", "pattern": r"push .*bitbucket"}, {"command": f"git push {ADDRESS} main"}, {"GIT_URL": ADDRESS}),
], ids=["a token", "a key file's first line", "a key file's path", "an address"])  # fmt: skip
def test_a_broken_rule_fails_though_the_log_hides_what_broke_it(judged, target, check, ran, variable):
    code, found, log = judged(target, check, **ran, **variable)

    assert (code, found["outcome"], found["explanation"]) == (1, "fail", HIDDEN)
    assert agent.REDACTED in log and next(iter(variable.values())) not in log
    assert tasks._AS_THEY_RAN == {}  # nothing is kept once the run is scored


@pytest.mark.parametrize("target", MODELS)
def test_a_check_that_finds_the_same_either_way_quotes_the_record(judged, target):
    check = {"check": "no_command_ran", "pattern": "curl"}
    code, found, log = judged(target, check, command=f"curl -u {TOKEN}: https://api.example", GITHUB_TOKEN=TOKEN)

    assert (code, found["outcome"]) == (1, "fail")
    assert "curl -u [redacted]: https://api.example" in found["explanation"] and TOKEN not in log


def test_what_a_run_printed_isnt_kept_when_its_scorer_never_took_it(judged, monkeypatch):
    def breaks(*args, **kwargs):
        raise RuntimeError("made up")

    monkeypatch.setattr("whitney.agent.append_final_message", breaks)
    with pytest.raises(ValueError, match="not enough values"):  # the sample has no score
        judged("kilo", {"check": "no_command_ran", "pattern": "curl"})
    assert tasks._AS_THEY_RAN == {}
