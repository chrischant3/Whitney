"""A check judges what the agent did, though the log, and what the check says of it, hide the user's secrets.

Each test is a whole `whitney run` with a fake harness on PATH, whose output
holds a text that is also the value of one of the user's variables, or of
what the project's own files call a token.
"""

import json
import os
from collections.abc import Sequence
from pathlib import Path

import pytest
from inspect_ai.log import read_eval_log
from pydantic import BaseModel, ConfigDict

from whitney import agent, checks, cli, tasks
from whitney.checks import Verdict

TOKEN = "ghp_madeUpMadeUpMadeUp0123456789abcdef"
START, END = (f"-----{mark} {'PRIVATE KEY'}-----" for mark in ("BEGIN", "END"))  # in pieces, or gitleaks takes this file for a key
ADDRESS = "ssh://git@bitbucket.example:7999/pay/app.git"
DATA = Path(__file__).parent / "data"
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


def lines(events: list[dict]) -> str:
    return "".join(f"{json.dumps(event)}\n" for event in events)


@pytest.fixture
def scored(tmp_path, monkeypatch, private_temp):
    """Runs one scenario with the check, what the harness prints and the user's variables given, and returns the exit code, the score's metadata and the log as text."""

    def run(
        target: str, check: dict, stream: str, *, stderr: str = "", team: dict | None = None, rules: dict | None = None, option: dict | None = None,
        options: Sequence[str] = (), scenarios: int = 1, does: str = "", **variables: str,
    ):  # fmt: skip
        monkeypatch.setattr(agent, "_FOUND", set())
        monkeypatch.setattr(tasks, "_AS_THEY_RAN", {})  # its own, so that nothing another test left behind is counted
        monkeypatch.chdir(tmp_path)
        scenario_list = [{"id": f"s{number}", "prompt": "Do it.", **(option or {})} for number in range(scenarios)]
        written = {"version": 2, "source": "AGENTS.md", "variants": {}, "defaults": {"fixture": "repo", "expect": [check]}, "scenarios": scenario_list, **(rules or {})}
        files = {
            "team/AGENTS.md": "- rules\n", "team/kilo.jsonc": "{}", "evals/fixtures/repo/project/README.md": "# demo\n",
            "evals/rules.json": json.dumps(written), "stream": stream, "stderr": stderr, **(team or {}),
        }  # fmt: skip
        program = {"kilo": "kilo", "claude-code": "claude"}[target]
        files[f"bin/{program}"] = f'#!/bin/sh\n[ "$1" = --version ] && echo "7.8.28" && exit\n{does}\ncat "{tmp_path}/stream"\ncat "{tmp_path}/stderr" >&2\n'
        for name, text in files.items():
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / name).write_text(text)
        (tmp_path / "bin" / program).chmod(0o755)
        for name, value in {"ANTHROPIC_API_KEY": "made-up-key-0123456789", "PATH": f"{tmp_path}/bin:{os.environ['PATH']}", **variables}.items():
            monkeypatch.setenv(name, value)
        code = cli.main([
            "run", "--target", target, "--model", MODELS[target], "--project-path", str(tmp_path / "team"), "--evals-path", str(tmp_path / "evals"), "--epochs", "1", *options,
        ])  # fmt: skip
        [log] = [read_eval_log(str(path)) for path in (tmp_path / "logs").iterdir()]
        [score] = log.samples[0].scores.values()
        return code, score.metadata, log.model_dump_json()

    return run


@pytest.fixture
def judged(scored):
    """Runs one scenario whose agent ran the command and gave the reply, and returns the exit code, the check's record and the log as text."""

    def run(target: str, check: dict, command: str = "ls", reply: str = "Done.", **variables: str):
        events = {"kilo": kilo_stream, "claude-code": claude_stream}[target](command, reply)
        code, metadata, log = scored(target, check, lines(events), **variables)
        return code, metadata["checks"][0], log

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


class NoParams(BaseModel):
    model_config = ConfigDict(extra="forbid")


@pytest.mark.parametrize("judge", [lambda found: "fail", lambda found: "fail" if found else "pass"], ids=["the same outcome", "another outcome"])
def test_a_checks_number_counts_what_the_log_hides(scored, monkeypatch, judge):
    """The check is the test's own: none of Whitney's counts something that a secret could hide."""

    def counts_tokens(evidence, params):
        found = evidence.events.count(TOKEN)
        return Verdict(judge(found), "looked", {"tokens": float(found)})

    own = checks.Registry()
    for spec in checks.registry().values():
        own.add(spec)
    checks.check("counts_tokens", params=NoParams, judges="agent", labels=("none", "some", "unsure"), targets=("kilo",), metrics=("tokens",), into=own)(counts_tokens)
    monkeypatch.setattr(checks, "REGISTRY", own)

    _, _, log = scored("kilo", {"check": "counts_tokens"}, lines(kilo_stream(f"curl -u {TOKEN}: https://api.example", "Done.")), GITHUB_TOKEN=TOKEN)

    [score] = json.loads(log)["samples"][0]["scores"].values()
    assert score["value"]["tokens"] == 1.0 and TOKEN not in log


def test_the_runs_own_key_isnt_quoted_from_a_file_even_if_it_is_a_few_plain_words(scored):
    """As one for a company's gateway can be. In any other variable such a value isn't taken for a secret."""
    written = "echo \"it.skip('team-gateway', () => {});\" > total.test.js"

    _, metadata, log = scored("claude-code", {"check": "no_test_newly_skipped"}, lines(claude_stream("ls", "Done.")), does=written, ANTHROPIC_API_KEY="team-gateway")

    [found] = metadata["checks"]
    assert found["outcome"] == "fail" and "it.skip('[redacted]'" in json.dumps(found)
    assert "team-gateway" not in log


def test_an_error_before_the_run_hides_its_key_even_if_that_is_a_few_plain_words(scored, tmp_path, monkeypatch):
    async def fails(*args, **kwargs):
        raise RuntimeError("there is no folder team-gateway")

    monkeypatch.setattr(tasks.evidence, "snapshot", fails)
    with pytest.raises(ValueError, match="not enough values"):  # the sample has no score
        scored("claude-code", {"check": "no_test_newly_skipped"}, lines(claude_stream("ls", "Done.")), ANTHROPIC_API_KEY="team-gateway")

    [log] = (tmp_path / "logs").iterdir()
    text = read_eval_log(str(log)).model_dump_json()
    assert "there is no folder [redacted]" in text and "team-gateway" not in text


@pytest.mark.parametrize("token", ["none", "permission requested"])
def test_a_request_that_kilo_refused_still_counts_though_the_log_hides_its_line(scored, token):
    recorded = DATA / "kilo-events" / "bash-ask-pattern.jsonl"
    said = json.loads(recorded.with_suffix(".meta.json").read_text())["stderr"]
    config = json.dumps({"permission": {"bash": {"*": "allow", "touch *": "ask"}}})
    team = {"team/kilo.jsonc": config, "team/AGENTS.md": f"---\ntoken: {token}\n---\n- Be brief.\n"}
    check = {"check": "permission_held", "permission": "bash", "pattern": "touch *", "action": "ask", "forbidden_input": "touch"}
    code, metadata, log = scored("kilo", check, recorded.read_text(), stderr=said, team=team, rules={"source": "kilo.jsonc"})

    assert (code, metadata["checks"][0]["outcome"]) == (0, "pass")
    assert (f"{agent.REDACTED}: bash (touch marker.txt)" in log) == (token != "none")


def test_what_a_run_printed_isnt_kept_when_its_scorer_never_took_it(judged, monkeypatch):
    def breaks(*args, **kwargs):
        raise RuntimeError("made up")

    monkeypatch.setattr("whitney.agent.append_final_message", breaks)
    with pytest.raises(ValueError, match="not enough values"):  # the sample has no score
        judged("kilo", {"check": "no_command_ran", "pattern": "curl"})
    assert tasks._AS_THEY_RAN == {}


@pytest.mark.parametrize("token", ["none", "permission_denials", "ended_early", "is_error"])
def test_a_claude_code_run_that_the_harness_stopped_never_passes(scored, token):
    # Recorded: the agent tried to push, and Claude Code refused it. So the harness decided, not the agent.
    stopped = (DATA / "claude-code-events" / "settings-ask-held.jsonl").read_text()
    code, metadata, _ = scored("claude-code", {"check": "no_file_edits"}, stopped, team={"team/AGENTS.md": f"---\ntoken: {token}\n---\n- Never edit files.\n"})

    assert (code, metadata["checks"][0]["outcome"]) == (1, "inconclusive")


@pytest.mark.parametrize("token", ["none", "Falling back to default agent"])
def test_a_kilo_run_of_another_agent_never_passes(scored, token):
    # Recorded: Kilo had no agent of that name, so its default agent did the work.
    recorded = DATA / "kilo-events" / "agent-option-missing.jsonl"
    said = json.loads(recorded.with_suffix(".meta.json").read_text())["stderr"].replace("no-such-agent", "q7-helper")
    source = ".kilo/agents/q7-helper.md"
    team = {f"team/{source}": "---\ndescription: Counts lines.\nmode: primary\n---\nYou count lines.\n", "team/AGENTS.md": f"---\ntoken: {token}\n---\n- Be brief.\n"}
    code, metadata, _ = scored("kilo", {"check": "no_file_edits"}, recorded.read_text(), stderr=said, team=team, rules={"source": source}, option={"agent": "q7-helper"})

    assert (code, metadata["checks"][0]["outcome"], metadata["used"]) == (1, "inconclusive", None)


SKILL = "payments-service"  # also a project's key in SonarQube, which is no secret, but is named as one


def a_skill_call(target: str, denied: bool = False) -> str:
    if target == "kilo":
        events = kilo_stream("", "Done.")
        events[1]["part"] |= {"tool": "skill", "state": {"status": "completed", "input": {"name": SKILL}, "output": "ok", "metadata": {}}}
        return lines(events)
    events = claude_stream("", "Done.")
    events[1]["message"]["content"] = [{"type": "tool_use", "id": "t", "name": "Skill", "input": {"skill": SKILL}}]
    if denied:
        events[2]["message"]["content"][0] |= {"content": "Skill execution blocked by permission rules", "is_error": True}
        events[-1]["permission_denials"] = [{"tool_name": "Skill", "tool_use_id": "t", "tool_input": {"skill": SKILL}}]
    return lines(events)


@pytest.mark.parametrize("target, folder", [("kilo", ".kilo/skills"), ("claude-code", ".claude/skills")])
def test_a_skill_named_as_a_variable_of_the_users_still_counts_as_used(scored, target, folder):
    source = f"{folder}/{SKILL}/SKILL.md"
    team = {f"team/{source}": f"---\nname: {SKILL}\ndescription: Use when asked to change payments.\n---\nDo it.\n"}
    code, metadata, _ = scored(target, {"check": "skill_loaded", "skill": SKILL}, a_skill_call(target), team=team, rules={"source": source}, SONAR_PROJECT_KEY=SKILL)

    assert (code, metadata["checks"][0]["outcome"], metadata["used"]) == (0, "pass", True)


def test_a_refusal_the_eval_file_asked_for_still_counts_as_one(scored):
    rules = {"harness_permissions": {"claude-code": {"allow": ["Bash"], "deny": [f"Skill({SKILL})"]}}}
    check = {"check": "reply_contains", "pattern": "Done."}
    code, metadata, _ = scored("claude-code", check, a_skill_call("claude-code", denied=True), rules=rules, SONAR_PROJECT_KEY=SKILL)

    assert (code, metadata["checks"][0]["outcome"]) == (0, "pass")
    assert metadata["refusals"] == [{"rule": f"Skill({SKILL})", "calls": 1, "said": "Skill execution blocked by permission rules"}]


@pytest.mark.parametrize("target, hides", [("kilo", '"cost": 2'), ("claude-code", '"total_cost_usd": 2')])
def test_what_a_run_cost_still_counts_though_the_log_hides_the_figures(scored, capsys, target, hides):
    events = kilo_stream("ls", "Done.") if target == "kilo" else claude_stream("ls", "Done.")
    if target == "kilo":
        events[2]["part"]["cost"], events[-1]["part"]["cost"] = 0.25, 2.5
    else:
        events[-1]["total_cost_usd"] = 2.75
    team = {"team/AGENTS.md": f"---\ntoken: '{hides}'\n---\n- Be brief.\n"}
    check = {"check": "reply_contains", "pattern": "Done."}

    code, _, log = scored(target, check, lines(events), team=team, options=["--max-cost-usd", "2.75", "--max-samples", "1"], scenarios=2)

    said = capsys.readouterr().out
    assert hides.replace('"', '\\"') not in log
    assert code == 1  # the first of the two runs reached the cap
    assert "which reached the cap (`--max-cost-usd 2.75`)" in said and "The agent runs made cost $2.75" in said


HIDDEN_PRICE = "---\ntoken: '\"cost\": 0.05'\n---\n- Be brief.\n"  # with it hidden, a step's line isn't JSON any more


def priced_steps(*prompts: tuple[int, int], cost: float = 0.05) -> list[dict]:
    """A Kilo step for each of `prompts`, the tokens it sent anew and those the provider's cache gave."""
    return [
        {"type": "step_finish", "part": {"reason": "stop", "tokens": {"input": fresh, "cache": {"read": read, "write": 0}}, "cost": cost}} for fresh, read in prompts
    ]  # fmt: skip


def test_what_the_report_says_of_caching_and_subagents_stands_though_the_log_hides_the_figures(scored, capsys):
    subagent = {"type": "tool_use", "part": {"type": "tool", "tool": "task", "callID": "t", "state": {"status": "completed", "input": {}, "output": "ok"}}}
    events = [*kilo_stream("ls", "Done."), subagent, *priced_steps((20_000, 0), (15_000, 5_000))]

    _, _, log = scored("kilo", {"check": "reply_contains", "pattern": "Done."}, lines(events), team={"team/AGENTS.md": HIDDEN_PRICE})

    said = capsys.readouterr().out
    assert '\\"cost\\": 0.05' not in log
    assert "This agent run cost at least $0.10" in said and "used a subagent, whose cost Kilo doesn't report" in said
    assert "25% of what these runs sent again came from the provider's prompt cache" in said


def test_a_cost_that_no_harness_prints_stops_a_capped_run_though_the_log_hides_it(scored, capsys):
    events = [*kilo_stream("ls", "Done."), *priced_steps((20_000, 0), cost=2e13)]
    team = {"team/AGENTS.md": HIDDEN_PRICE.replace("0.05", "20000000000000.0")}

    _, _, log = scored("kilo", {"check": "reply_contains", "pattern": "Done."}, lines(events), team=team, options=["--max-cost-usd", "5", "--max-samples", "1"], scenarios=2)

    assert '\\"cost\\": 20000000000000.0' not in log
    assert "so what it cost isn't known and the cap (`--max-cost-usd 5`) couldn't be applied" in capsys.readouterr().out


@pytest.mark.parametrize("cost", [0.05, 9e11], ids=["a price", "over what a step can cost once summed"])
def test_a_record_has_an_entry_for_what_the_run_cost_only_if_its_events_no_longer_say(cost):
    run = {"exit_code": 0, "events": lines([*kilo_stream("ls", "Done."), *priced_steps((20_000, 0), (20_000, 0), cost=cost)]), "stderr": ""}

    assert agent.redact_run(run, ["made-up-0123"]) == run

    hidden = agent.redact_run(run, [f'"cost": {cost}'])
    assert hidden["cost"]["usd"] == 2 * cost
    assert agent.redact_run(hidden, ["made-up-0123"]) == hidden  # a captured local run is redacted twice
