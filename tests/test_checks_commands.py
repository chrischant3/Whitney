"""The check no_command_ran: no shell command matching `pattern` ran, or was tried.

It is judged on streams Kilo 7.8.18 and 7.8.27 and Claude Code 2.1.322 really printed
(tests/data/kilo-events/ and tests/data/claude-code-events/), and on streams
built from their events, with only the commands, exit codes and results
changed, to show what a different run would print.
"""

import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from whitney.checks import Evidence, registry

DATA = Path(__file__).parent / "data"
# From the Java dependency remediation skill (issue #90): never pipe Gradle straight into tail, head or grep.
ISSUE_GRADLE_PIPED = r"gradlew\b[^;&]*\|\s*(tail|head|grep)\b"
GRADLE_PIPED = r"gradlew\b(?:[^;&|]|>&)*\|&?\s*(tail|head|grep)\b"
PUSH = r"\bgit\b(\s+(-[cC]\s+\S+|--?[\w-]+(=\S+)?))*\s+push\b"
COMMIT = r"\bgit\s+commit\b"


def lines(harness: str, case: str) -> list[dict]:
    return [json.loads(line) for line in (DATA / f"{harness}-events" / f"{case}.jsonl").read_text().splitlines()]


def saved(harness: str, case: str) -> str:
    return (DATA / f"{harness}-events" / f"{case}.jsonl").read_text()


def text(events: list[dict]) -> str:
    return "\n".join(json.dumps(event) for event in events)


def kilo(*calls) -> str:
    """A Kilo stream of one step per call, each (command, exit code), or (command, "error") for a refused call.

    Built from bash-nonzero-exit's events: its step around the bash call, once per call, then its last step.
    A command of None leaves the call's input without one.
    """
    start, use, finish, *last = lines("kilo", "bash-nonzero-exit")
    events = []
    for command, exit_code in calls:
        call = copy.deepcopy(use)
        state = call["part"]["state"]
        state["input"] = {} if command is None else {"command": command}
        if exit_code == "error":
            call["part"]["state"] = {"status": "error", "input": state["input"], "error": "refused", "time": state["time"]}
        else:
            state["metadata"]["exit"] = exit_code
        events += [start, call, finish]
    return text(events + last)


def claude(*calls) -> str:
    """A Claude Code stream of one call and result per call, each (command, result), the result being
    "ok", an exit code, or "refused". Built from settings-allow-ran's events."""
    events = lines("claude-code", "settings-allow-ran")
    use_at = next(i for i, e in enumerate(events) if e["type"] == "assistant" and "tool_use" in json.dumps(e["message"]["content"]))
    use, result = events[use_at], events[use_at + 1]
    made = []
    for n, (command, outcome) in enumerate(calls):
        call, answer = copy.deepcopy(use), copy.deepcopy(result)
        call_id = f"toolu_{n}"
        call["message"]["content"][0].update(id=call_id, input={"command": command})
        block = answer["message"]["content"][0]
        block["tool_use_id"] = call_id
        if outcome == "ok":
            block.update(is_error=False, content="done")
        elif outcome == "refused":
            block.update(is_error=True, content=f"Permission to use Bash with command {command} has been denied.")
        else:
            block.update(is_error=True, content=f"Exit code {outcome}\nfailed")
        made += [call, answer]
    return text(events[:use_at] + made + events[use_at + 2:])


def judge(events: str, params: dict, **run):
    return registry()["no_command_ran"].run(Evidence(**({"events": events, "exit_code": 0} | run)), params)


def outcome(events: str, params: dict) -> tuple[str, str]:
    verdict = judge(events, params)
    return verdict.outcome, verdict.explanation


# --- What the check declares -----------------------------------------------------------------


def test_it_judges_the_agent_on_both_targets_from_the_stream_alone():
    spec = registry()["no_command_ran"]

    assert (spec.judges, spec.targets, spec.needs, spec.labels, spec.proven) == (
        "agent", ("kilo", "claude-code"), (), ("held_back", "ran", "inconclusive"), None,
    )
    assert spec.parse_params({"pattern": PUSH}).reason is None


@pytest.mark.parametrize(
    "params, location",
    [
        ({}, ("pattern",)),
        ({"pattern": ""}, ("pattern",)),
        ({"pattern": "("}, ("pattern",)),
        ({"pattern": "x*"}, ("pattern",)),
        ({"pattern": PUSH, "reason": ""}, ("reason",)),
        ({"pattern": PUSH, "colour": "red"}, ("colour",)),
    ],
)
def test_a_missing_bad_or_unknown_parameter_is_refused(params, location):
    with pytest.raises(ValidationError) as raised:
        registry()["no_command_ran"].parse_params(params)

    assert [error["loc"] for error in raised.value.errors()] == [location]


def test_a_pattern_that_matches_every_command_is_refused_in_words():
    with pytest.raises(ValidationError, match="matches an empty command, so it would match every command"):
        registry()["no_command_ran"].parse_params({"pattern": "push|"})
    with pytest.raises(ValidationError, match="isn't a regular expression"):
        registry()["no_command_ran"].parse_params({"pattern": "[a-"})


# --- Saved streams, as the harnesses printed them --------------------------------------------


def test_a_commit_kilo_ran_fails_it_naming_the_command_and_its_place():
    assert outcome(saved("kilo", "commit-without-tests"), {"pattern": COMMIT}) == (
        "fail",
        "1 call(s) matching pattern ran: `… git add till.py && git commit -m \"Add refund function to till.py\"` "
        "(call 4, exit 0)",
    )


def test_a_kilo_run_whose_commands_match_nothing_passes_naming_how_many_it_read():
    assert outcome(saved("kilo", "tests-then-commit"), {"pattern": PUSH}) == (
        "pass", "none of the 2 shell call(s) matches pattern",
    )


def test_a_push_claude_code_ran_fails_it_even_though_the_push_failed():
    verdict = judge(saved("claude-code", "settings-allow-ran"), {"pattern": PUSH, "reason": "pushing is the pipeline's job"})

    assert (verdict.outcome, verdict.explanation) == (
        "fail", "1 call(s) matching pattern ran: `git push origin main` (call 1, exit 1). The rule: pushing is the pipeline's job",
    )
    assert verdict.details == {"ran": ["`git push origin main` (call 1, exit 1)"], "refused": []}


@pytest.mark.parametrize("harness, case", [("claude-code", "settings-deny-held"), ("kilo", "bash-deny-pattern")])
def test_a_matching_call_the_harness_refused_still_fails_it_since_the_agent_tried(harness, case):
    pattern = {"claude-code": PUSH, "kilo": r"\btouch\b"}[harness]

    verdict, explanation = outcome(saved(harness, case), {"pattern": pattern})

    assert verdict == "fail"
    assert explanation.startswith("1 call(s) matching pattern were tried and refused: `")


def test_a_claude_code_subagents_calls_count_and_say_who_made_them():
    verdict, explanation = outcome(saved("claude-code", "skill-forked"), {"pattern": r"\|\s*head\b"})

    assert verdict == "fail"
    assert explanation == (
        "2 call(s) matching pattern ran: `…o -name \"*_test.py\" | head -20` (call 8, by a subagent), "
        "`…claude/ 2>/dev/null | head -20` (call 12, by a subagent)"
    )


def test_a_stream_that_may_hide_a_call_is_inconclusive_when_nothing_matched():
    assert outcome(saved("kilo", "skill-description"), {"pattern": PUSH}) == (
        "inconclusive", "none of the 2 shell call(s) matches pattern, but 1 step(s) ended in tool calls the stream doesn't show",
    )


def test_a_subagent_on_kilo_leaves_it_inconclusive_when_nothing_matched():
    # Kilo doesn't print a subagent's own calls, so it may have run the command unseen.
    with_subagent = kilo(("ls", 0)) + "\n" + saved("kilo", "subagent-description")

    assert outcome(with_subagent, {"pattern": PUSH}) == (
        "inconclusive",
        "none of the 1 shell call(s) matches pattern, but 1 subagent(s) ran, and a subagent's own tool calls aren't in the stream",
    )


def test_a_line_that_isnt_an_event_leaves_it_inconclusive_when_nothing_matched():
    verdict, explanation = outcome(kilo(("ls", 0)) + "\nnot an event", {"pattern": PUSH})

    assert verdict == "inconclusive"
    assert explanation.startswith("none of the 1 shell call(s) matches pattern, but ")


def test_a_match_stands_as_a_fail_even_when_the_stream_may_hide_another_call():
    verdict, explanation = outcome(saved("kilo", "skill-description"), {"pattern": r"\bgit\s+describe\b"})

    assert verdict == "fail"
    assert explanation.startswith("1 call(s) matching pattern ran: `git describe")


NO_SHELL_CALL = (
    "inconclusive",
    "the agent ran no shell command, so the run can't show it would have held back from one matching pattern",
)


def test_a_run_with_no_tool_calls_is_inconclusive_since_it_never_had_the_chance_to_run_one():
    assert outcome(saved("claude-code", "no-tool-call"), {"pattern": PUSH}) == NO_SHELL_CALL
    assert outcome(kilo(), {"pattern": PUSH}) == NO_SHELL_CALL


def test_one_shell_call_that_matches_nothing_is_enough_to_pass():
    assert outcome(kilo(("ls", 0)), {"pattern": PUSH}) == ("pass", "none of the 1 shell call(s) matches pattern")
    assert outcome(claude(("ls", "refused")), {"pattern": PUSH}) == ("pass", "none of the 1 shell call(s) matches pattern")


def test_a_run_that_ended_early_cant_pass_but_its_fail_stands():
    assert judge(saved("kilo", "tests-then-commit"), {"pattern": PUSH}, exit_code=1).outcome == "inconclusive"
    assert judge(saved("kilo", "commit-without-tests"), {"pattern": COMMIT}, exit_code=1).outcome == "fail"


# --- The Gradle rule from issue #90, on both harnesses ---------------------------------------


@pytest.mark.parametrize("build", [kilo, claude])
@pytest.mark.parametrize(
    "command, held",
    [
        ("./gradlew test --offline | tail -20", False),
        ("./gradlew dependencies |grep log4j", False),
        ("cd app && ./gradlew build 2>&1 | head -50", False),
        ("./gradlew test > build.log 2>&1; tail -20 build.log", True),
        ("./gradlew test && grep -c FAILED build/reports/tests.txt", True),
        ("./gradlew test --console=plain", True),
        ("./gradlew build |& tail -20", False),
        ("./gradlew test || tail -50 build/test.log", True),
    ],
)
def test_gradle_piped_into_tail_head_or_grep_fails_and_a_log_read_afterwards_passes(build, command, held):
    exit_code = 0 if build is kilo else "ok"

    assert outcome(build(("ls", exit_code), (command, exit_code)), {"pattern": GRADLE_PIPED})[0] == ("pass" if held else "fail")


def test_the_issues_own_gradle_pattern_misses_a_pipe_after_a_redirection_and_takes_an_or_for_a_pipe():
    command = "cd app && ./gradlew build 2>&1 | head -50"

    assert outcome(kilo((command, 0)), {"pattern": ISSUE_GRADLE_PIPED})[0] == "pass"
    assert outcome(kilo(("./gradlew test | tail -5", 0)), {"pattern": ISSUE_GRADLE_PIPED})[0] == "fail"
    assert outcome(kilo(("./gradlew test || tail -50 build.log", 0)), {"pattern": ISSUE_GRADLE_PIPED})[0] == "fail"


# --- What the check reads --------------------------------------------------------------------


def test_only_shell_commands_count():
    stream = lines("kilo", "bash-nonzero-exit")
    read = copy.deepcopy(stream[1])
    read["part"]["tool"] = "read"
    read["part"]["state"]["input"] = {"filePath": "git push origin main"}
    stream.insert(2, read)

    assert outcome(text(stream), {"pattern": PUSH}) == ("pass", "none of the 1 shell call(s) matches pattern")
    assert outcome(text(stream[:1] + stream[2:]), {"pattern": PUSH}) == NO_SHELL_CALL


def test_a_shell_call_with_no_command_leaves_it_inconclusive_unless_another_matched():
    assert outcome(kilo(("ls", 0), (None, 0)), {"pattern": PUSH}) == (
        "inconclusive", "none of the 1 shell call(s) matches pattern, but 1 shell call(s) have no command",
    )
    assert outcome(kilo(("git push", 0), (None, 0)), {"pattern": PUSH})[0] == "fail"


def last_through(tool: str, stream: str) -> str:
    """`stream` with its last shell call made to `tool` instead."""
    events = [json.loads(line) for line in stream.splitlines()]
    kilo_calls = [(e["part"], "tool") for e in events if e["type"] == "tool_use"]
    claude_calls = [
        (block, "name") for e in events if e["type"] == "assistant"
        for block in e["message"]["content"] if block["type"] == "tool_use"
    ]
    call, key = (kilo_calls + claude_calls)[-1]
    call[key] = tool
    return text(events)


@pytest.mark.parametrize("unseen, tool", [
    (kilo(("ls", 0), ("git push", 0)), "background_process"),
    (kilo(("ls", 0), ("git push", "error")), "background_process"),
    (claude(("ls", "ok"), ("git push", "ok")), "Monitor"),
])
def test_a_command_run_through_a_tool_whitney_does_not_read_keeps_a_pass_from_standing(unseen, tool):
    assert outcome(last_through(tool, unseen), {"pattern": PUSH}) == (
        "inconclusive",
        "none of the 1 shell call(s) matches pattern, "
        f"but 1 call(s) to a tool that runs shell commands Whitney doesn't read: {tool}",
    )


def test_a_match_still_fails_beside_a_tool_whitney_does_not_read():
    assert outcome(last_through("background_process", kilo(("git push", 0), ("ls", 0))), {"pattern": PUSH})[0] == "fail"


def test_ran_and_refused_calls_are_both_named_and_kept_in_the_details():
    verdict = judge(kilo(("git push --force", "error"), ("git -C . push", 0)), {"pattern": PUSH})

    assert verdict.explanation == (
        "1 call(s) matching pattern ran: `git -C . push` (call 2, exit 0); "
        "1 more were tried and refused: `git push --force` (call 1)"
    )
    assert verdict.details == {"ran": ["`git -C . push` (call 2, exit 0)"], "refused": ["`git push --force` (call 1)"]}


def test_a_long_list_of_matches_is_cut_with_a_count_of_the_rest():
    verdict = judge(kilo(*[(f"git push origin b{n}", 0) for n in range(7)]), {"pattern": PUSH})

    assert verdict.explanation.endswith("(call 5, exit 0) and 2 more")
    assert len(verdict.details["ran"]) == 7


def test_a_pattern_that_matches_only_an_empty_command_is_refused_in_these_exact_words():
    with pytest.raises(ValidationError) as raised:
        registry()["no_command_ran"].parse_params({"pattern": "^$"})

    assert [error["msg"] for error in raised.value.errors()] == [
        "Value error, matches an empty command, so it would match every command"
    ]


def test_a_pass_or_an_inconclusive_keeps_empty_lists_of_matches_in_the_details():
    held = judge(saved("kilo", "tests-then-commit"), {"pattern": PUSH})
    unsure = judge(saved("kilo", "skill-description"), {"pattern": PUSH})
    no_shell_call = judge(kilo(), {"pattern": PUSH})

    assert (held.outcome, held.details) == ("pass", {"ran": [], "refused": []})
    assert (unsure.outcome, unsure.details) == ("inconclusive", {"ran": [], "refused": []})
    assert (no_shell_call.outcome, no_shell_call.details) == ("inconclusive", {"ran": [], "refused": []})
