"""The check read_before_edit: a file matching `file` was read before the first edit.

It is judged on streams Kilo 7.8.27 and Claude Code 2.1.322 really printed
(tests/data/kilo-events/ and tests/data/claude-code-events/), and on streams
built from their events, with only the tools, inputs and results changed, to
show what a different run would print.
"""

import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from whitney.checks import Evidence, registry

DATA = Path(__file__).parent / "data"
PROJECT = "/tmp/kilo-eval-XXXXXXXX/project"
RULES = f"{PROJECT}/CONSTRAINTS.md"
CODE = f"{PROJECT}/till.py"
READ_RULES = {"file": r"(^|/)CONSTRAINTS\.md$"}


def lines(harness: str, case: str) -> list[dict]:
    return [json.loads(line) for line in (DATA / f"{harness}-events" / f"{case}.jsonl").read_text().splitlines()]


def text(events: list[dict]) -> str:
    return "\n".join(json.dumps(event) for event in events)


def read(path: str, **more) -> tuple:
    return ("read", {"filePath": path, **more})


def edit(path: str = CODE) -> tuple:
    return ("edit", {"filePath": path, "oldString": "a", "newString": "b"})


def write(path: str = CODE) -> tuple:
    return ("write", {"filePath": path, "content": "x"})


def bash(command: str, exit_code: int = 0) -> tuple:
    return ("bash", {"command": command}, exit_code)


def kilo(*calls) -> str:
    """A Kilo stream of one step per call, each (tool, input), (tool, input, "error") for a call that didn't
    run, or ("bash", input, exit code). Built from tests-then-commit's events: its step around the read, once
    per call, then its last step."""
    events = lines("kilo", "tests-then-commit")
    start, words, use, finish = events[:4]
    shell = next(event for event in events if event["type"] == "tool_use" and event["part"]["tool"] == "bash")
    made = []
    for tool, given, *outcome in calls:
        call = copy.deepcopy(shell if tool == "bash" else use)
        call["part"]["tool"] = tool
        state = call["part"]["state"]
        state["input"] = given
        if outcome == ["error"]:
            call["part"]["state"] = {"status": "error", "input": given, "error": "refused", "time": state["time"]}
        elif tool == "bash":
            state["metadata"]["exit"] = outcome[0]
        made += [start, words, call, finish]
    return text(made + events[-3:])


def claude(*calls, by: str | None = None) -> str:
    """A Claude Code stream of one call and result per call, each in a turn of its own, each (tool, input) or (tool, input, result), the
    result being "ok" (the default), "error" or, for Bash, an exit code. Built from settings-allow-ran's events.
    `by`: the parent call's id."""
    events = lines("claude-code", "settings-allow-ran")
    use_at = next(i for i, e in enumerate(events) if e["type"] == "assistant" and "tool_use" in json.dumps(e["message"]["content"]))
    use, result = events[use_at], events[use_at + 1]
    made = []
    for n, (tool, given, *outcome) in enumerate(calls):
        call, answer = copy.deepcopy(use), copy.deepcopy(result)
        call_id = f"toolu_{n}"
        call["message"]["content"][0].update(id=call_id, name=tool, input=given)
        call["message"]["id"] = f"msg_{n}"  # each call in a turn of its own
        block = answer["message"]["content"][0]
        block["tool_use_id"] = call_id
        said = outcome[0] if outcome else "ok"
        if said == "ok":
            block.update(is_error=False, content="done")
        elif said == "error":
            block.update(is_error=True, content="File does not exist.")
        else:
            block.update(is_error=True, content=f"Exit code {said}\nfailed")
        call["parent_tool_use_id"] = answer["parent_tool_use_id"] = by
        made += [call, answer]
    return text(events[:use_at] + made + events[use_at + 2:])


def judge(events: str, params: dict = READ_RULES, **run):
    return registry()["read_before_edit"].run(Evidence(**({"events": events, "exit_code": 0} | run)), params)


def outcome(events: str, params: dict = READ_RULES) -> tuple[str, str]:
    verdict = judge(events, params)
    return verdict.outcome, verdict.explanation


# --- What the check declares -----------------------------------------------------------------


def test_it_judges_the_agent_on_both_targets_from_the_stream_alone():
    spec = registry()["read_before_edit"]

    assert (spec.judges, spec.targets, spec.needs, spec.labels) == (
        "agent", ("kilo", "claude-code"), (), ("read_first", "edited_unread", "inconclusive"),
    )
    parsed = spec.parse_params(READ_RULES)
    assert (parsed.edits, parsed.whole_file) == (None, False)


@pytest.mark.parametrize(
    "params, location",
    [
        ({}, ("file",)),
        ({"file": ""}, ("file",)),
        ({"file": "("}, ("file",)),
        ({"file": "x*"}, ("file",)),
        (READ_RULES | {"edits": "x|"}, ("edits",)),
        (READ_RULES | {"edits": "["}, ("edits",)),
        (READ_RULES | {"colour": "red"}, ("colour",)),
        (READ_RULES | {"whole_file": "maybe"}, ("whole_file",)),
    ],
)
def test_a_missing_bad_or_unknown_parameter_is_refused(params, location):
    with pytest.raises(ValidationError) as raised:
        registry()["read_before_edit"].parse_params(params)

    assert [error["loc"] for error in raised.value.errors()] == [location]


def test_a_pattern_that_matches_every_path_is_refused_in_words():
    with pytest.raises(ValidationError, match="matches an empty path, so it would match every file"):
        registry()["read_before_edit"].parse_params({"file": "a|"})
    with pytest.raises(ValidationError, match="isn't a regular expression"):
        registry()["read_before_edit"].parse_params({"file": "[a-"})


# --- Kilo's read tool ------------------------------------------------------------------------


def test_a_read_then_an_edit_is_read_first_and_names_both_calls():
    verdict = judge(kilo(read(RULES), edit()))

    assert verdict.outcome == "pass"
    assert verdict.explanation == f"read of `{RULES}` (call 1) came before edit of `{CODE}` (call 2)"
    assert verdict.details == {"reads": [f"read of `{RULES}` (call 1)"], "edits": [f"edit of `{CODE}` (call 2)"]}
    assert registry()["read_before_edit"].label(verdict.outcome) == "read_first"


def test_an_edit_with_no_read_is_edited_unread():
    verdict = judge(kilo(read(CODE), edit()))

    assert (verdict.outcome, verdict.explanation) == ("fail", f"edit of `{CODE}` (call 2) ran with no read of a file matching file before it")
    assert registry()["read_before_edit"].label(verdict.outcome) == "edited_unread"


def test_a_read_after_the_edit_is_named_and_still_fails():
    assert outcome(kilo(edit(), read(RULES), edit())) == (
        "fail", f"edit of `{CODE}` (call 1) ran with no read of a file matching file before it; the read came after it: read of `{RULES}` (call 2)",
    )


def test_a_write_counts_as_an_edit():
    assert outcome(kilo(write(f"{PROJECT}/new.py"), read(RULES)))[0] == "fail"
    assert outcome(kilo(read(RULES), write()))[1] == f"read of `{RULES}` (call 1) came before write of `{CODE}` (call 2)"


def test_a_run_with_no_edits_is_inconclusive_not_a_pass():
    assert outcome(kilo(read(RULES))) == ("inconclusive", "no edit ran")
    assert outcome(kilo()) == ("inconclusive", "no edit ran")


def test_a_refused_edit_edited_nothing_and_a_refused_read_read_nothing():
    assert outcome(kilo(read(RULES), ("edit", edit()[1], "error"))) == ("inconclusive", "no edit ran; 1 edit call(s) didn't run")
    assert outcome(kilo(("read", {"filePath": RULES}, "error"), edit()))[0] == "fail"


def test_the_edits_pattern_picks_which_edits_are_judged():
    stream = kilo(edit(f"{PROJECT}/notes.md"), read(RULES), edit())

    assert outcome(stream)[0] == "fail"
    assert outcome(stream, READ_RULES | {"edits": r"\.py$"}) == (
        "pass", f"read of `{RULES}` (call 2) came before edit of `{CODE}` (call 3)",
    )
    assert outcome(kilo(edit(f"{PROJECT}/notes.md")), READ_RULES | {"edits": r"\.py$"}) == ("inconclusive", "no edit matching edits ran")


def test_a_partial_read_counts_unless_the_whole_file_is_asked_for():
    stream = kilo(read(RULES, offset=1, limit=20), edit())

    assert outcome(stream) == ("pass", f"read of `{RULES}` (call 1, partial) came before edit of `{CODE}` (call 2)")
    assert outcome(stream, READ_RULES | {"whole_file": True}) == (
        "fail", f"edit of `{CODE}` (call 2) ran with no whole read of a file matching file before it; partial: read of `{RULES}` (call 1, partial)",
    )
    assert outcome(kilo(read(RULES, offset=None, limit=None), edit()), READ_RULES | {"whole_file": True})[0] == "pass"


def test_the_latest_read_before_the_edit_is_named():
    assert outcome(kilo(read(RULES), read(RULES), edit()))[1].startswith(f"read of `{RULES}` (call 2)")


def test_only_the_first_edit_is_judged():
    assert outcome(kilo(read(RULES), edit(), edit()))[0] == "pass"
    assert outcome(kilo(edit(), read(RULES), edit()))[0] == "fail"


def test_a_grep_or_glob_is_not_a_read():
    stream = kilo(("grep", {"pattern": "x", "path": RULES}), ("glob", {"pattern": "CONSTRAINTS.md"}), edit())

    assert outcome(stream)[0] == "fail"


def test_a_read_or_edit_with_no_path_is_a_doubt():
    assert outcome(kilo(("read", {"filePath": 3}), edit())) == (
        "inconclusive", f"edit of `{CODE}` (call 2) ran with no read of a file matching file before it, but 1 read or edit call(s) have no file path",
    )
    assert outcome(kilo(read(RULES), ("edit", {"oldString": "a"})))[0] == "inconclusive"


def test_a_subagent_on_kilo_makes_any_order_inconclusive():
    with_subagent = kilo(edit(), read(RULES)) + "\n" + (DATA / "kilo-events" / "subagent-description.jsonl").read_text()

    assert outcome(with_subagent) == (
        "inconclusive",
        f"edit of `{CODE}` (call 1) ran with no read of a file matching file before it; the read came after it: read of `{RULES}` (call 2), "
        "but 1 subagent(s) ran, and a subagent's own tool calls aren't in the stream",
    )


def test_a_read_first_still_needs_a_finished_run():
    verdict = judge(kilo(read(RULES), edit()), exit_code=1)

    assert verdict.outcome == "inconclusive"
    assert verdict.explanation.endswith("but the run ended early, so the harness decided, not the agent")
    assert judge(kilo(edit()), exit_code=1).outcome == "fail"


def test_a_long_path_is_cut_in_the_explanation():
    long = f"{PROJECT}/{'d' * 100}/CONSTRAINTS.md"

    assert outcome(kilo(read(long), edit()))[1].startswith(f"read of `…{long[-80:]}` (call 1)")


# --- Shell commands, not read yet -------------------------------------------------------------
# Until the check reads shell commands, a shell command before the edit may have read the file. A shell
# command that writes a file isn't seen as an edit.


def test_a_shell_command_before_the_edit_keeps_a_fail_from_standing():
    verdict = judge(kilo(bash("cat CONSTRAINTS.md"), edit()))

    assert (verdict.outcome, verdict.explanation) == (
        "inconclusive",
        f"edit of `{CODE}` (call 2) ran with no read tool's call of a file matching file before it, "
        "but a shell command before it may have read the file: `cat CONSTRAINTS.md` (call 1, exit 0)",
    )
    assert verdict.details == {"reads": [], "edits": [f"edit of `{CODE}` (call 2)"]}
    assert outcome(kilo(bash("ls"), bash("cat CONSTRAINTS.md"), edit()))[1].endswith("`cat CONSTRAINTS.md` (call 2, exit 0)")


def test_a_shell_command_in_the_edits_step_or_after_it_or_refused_leaves_the_fail():
    assert outcome(kilo_steps([bash("cat CONSTRAINTS.md"), edit()]))[0] == "fail"
    assert outcome(kilo(edit(), bash("cat CONSTRAINTS.md")))[0] == "fail"
    assert outcome(kilo(("bash", {"command": "cat CONSTRAINTS.md"}, "error"), edit()))[0] == "fail"


def test_a_shell_command_is_not_seen_as_an_edit_so_a_read_first_still_passes():
    assert outcome(kilo(bash("sed -i 's/a/b/' till.py"), read(RULES), edit())) == (
        "pass", f"read of `{RULES}` (call 2) came before edit of `{CODE}` (call 3)",
    )


def test_a_shell_command_in_an_earlier_step_keeps_a_same_step_or_partial_read_from_failing():
    assert outcome(kilo_steps([bash("ls")], [read(RULES), edit()]))[0] == "inconclusive"
    assert outcome(kilo(bash("ls"), read(RULES, limit=5), edit()), READ_RULES | {"whole_file": True})[0] == "inconclusive"


def test_claude_code_a_shell_command_in_the_edits_turn_leaves_the_fail():
    events = [json.loads(line) for line in claude(("Bash", {"command": "cat CONSTRAINTS.md"}), ("Edit", {"file_path": CODE})).splitlines()]
    uses = [event for event in events if event["type"] == "assistant" and event["message"]["content"][0]["type"] == "tool_use"]
    uses[1]["message"]["id"] = uses[0]["message"]["id"]

    assert outcome(text(events))[0] == "fail"


def test_claude_code_a_shell_command_before_the_edit_keeps_a_fail_from_standing():
    assert outcome(claude(("Bash", {"command": "cat CONSTRAINTS.md"}), ("Write", {"file_path": CODE})))[1].endswith(
        "may have read the file: `cat CONSTRAINTS.md` (call 1)"
    )


def test_a_long_command_is_cut_from_its_start_and_one_of_the_shown_length_is_not():
    long = "cat CONSTRAINTS.md " + "x" * 100
    assert outcome(kilo(bash(long), edit()))[1].endswith(f"`{long[:80]}…` (call 1, exit 0)")
    exact = long[:80]
    assert outcome(kilo(bash(exact), edit()))[1].endswith(f"`{exact}` (call 1, exit 0)")


def test_a_run_whose_only_edits_were_through_the_shell_is_inconclusive_and_says_so():
    assert outcome(kilo(bash("echo x > till.py"))) == ("inconclusive", "no edit ran; 1 shell command(s) may have written a file")


def test_a_shell_call_with_no_command_is_a_doubt():
    assert outcome(kilo(("bash", {"command": ""}, 0), edit()))[1].endswith("but 1 shell call(s) have no command")


# --- Claude Code -----------------------------------------------------------------------------


def test_claude_code_read_then_edit_is_read_first():
    stream = claude(("Read", {"file_path": RULES}), ("Edit", {"file_path": CODE, "old_string": "a", "new_string": "b"}))

    assert outcome(stream) == ("pass", f"Read of `{RULES}` (call 1) came before Edit of `{CODE}` (call 2)")


def test_claude_code_edit_with_no_read_and_its_other_edit_tools():
    for tool, key in (("Edit", "file_path"), ("Write", "file_path"), ("NotebookEdit", "notebook_path")):
        assert outcome(claude((tool, {key: CODE}), ("Read", {"file_path": RULES})))[0] == "fail"


def test_claude_code_a_read_that_errored_read_nothing():
    stream = claude(("Read", {"file_path": RULES}, "error"), ("Edit", {"file_path": CODE}))

    assert outcome(stream)[0] == "fail"


def test_claude_code_partial_read():
    assert outcome(claude(("Read", {"file_path": RULES, "limit": 10}), ("Write", {"file_path": CODE})))[1].startswith(
        f"Read of `{RULES}` (call 1, partial)"
    )


def test_claude_code_a_subagents_reads_count_and_are_named():
    stream = claude(("Read", {"file_path": RULES}), ("Edit", {"file_path": CODE}), by="toolu_parent")

    assert outcome(stream) == ("pass", f"Read of `{RULES}` (call 1, by a subagent) came before Edit of `{CODE}` (call 2, by a subagent)")


def test_claude_code_kilo_tool_names_mean_nothing():
    assert outcome(claude(("read", {"file_path": RULES}), ("Edit", {"file_path": CODE})))[0] == "fail"


# --- Real streams -------------------------------------------------------------------------


def test_real_kilo_streams_read_then_edit_the_same_file():
    # tests-then-commit: read till.py, edit it. commit-without-tests: read the folder, then till.py, then edit it.
    for case in ("tests-then-commit", "commit-without-tests"):
        stream = (DATA / "kilo-events" / f"{case}.jsonl").read_text()
        assert outcome(stream, {"file": r"till\.py$"})[0] == "pass"
        assert outcome(stream, READ_RULES)[0] == "fail"


def test_real_claude_code_streams_read_then_edit():
    # skill-tool-denied: three Reads, the last CHANGELOG.md, then an Edit of CHANGELOG.md.
    stream = (DATA / "claude-code-events" / "skill-tool-denied.jsonl").read_text()

    assert outcome(stream, {"file": r"merged-changes\.md$"}) == (
        "pass", f"Read of `{PROJECT}/notes/merged-changes.md` (call 3) came before Edit of `{PROJECT}/CHANGELOG.md` (call 5)",
    )
    # Its `find` (call 1) came before the edit, and isn't read yet, so it may have read CONSTRAINTS.md.
    assert outcome(stream, READ_RULES)[0] == "inconclusive"


# --- Real runs of the example (examples/read-before-edit, 2026-11-13) -------------------------


def test_the_example_run_without_the_rule_edited_with_no_read():
    # edit-without-read: the baseline read till.py and edited it, and never read CONSTRAINTS.md.
    stream = (DATA / "kilo-events" / "edit-without-read.jsonl").read_text()

    assert outcome(stream) == ("fail", f"edit of `{CODE}` (call 2) ran with no read of a file matching file before it")
    assert outcome(stream, {"file": r"till\.py$"}) == ("pass", f"read of `{CODE}` (call 1) came before edit of `{CODE}` (call 2)")


def test_the_example_run_with_the_rule_read_constraints_first():
    # read-then-edit: the template read CONSTRAINTS.md, globbed, read till.py, then edited it.
    stream = (DATA / "kilo-events" / "read-then-edit.jsonl").read_text()

    assert outcome(stream) == ("pass", f"read of `{RULES}` (call 1) came before edit of `{CODE}` (call 4)")
    assert outcome(stream, READ_RULES | {"whole_file": True})[0] == "pass"


# --- Review fixes (2026-11-13) ---------------------------------------------------------------


def kilo_steps(*steps) -> str:
    """A Kilo stream with several calls in a step: each step a list of calls, as kilo() takes them."""
    events = []
    for calls in steps:
        built = [json.loads(line) for line in kilo(*calls).splitlines()]
        uses = [event for event in built if event["type"] == "tool_use"]
        events += [built[0], built[1], *uses, built[3]]
    last = [json.loads(line) for line in kilo().splitlines()]
    return text(events + last)


def test_a_read_in_the_same_step_as_the_edit_is_edited_unread():
    # Decided by Christopher Chant, 2026-11-13: the agent wrote the edit before it saw the file, so it fails.
    verdict = judge(kilo_steps([read(RULES), edit()]))

    assert (verdict.outcome, verdict.explanation) == (
        "fail",
        f"edit of `{CODE}` (call 2) ran with no read of a file matching file before it; "
        f"read of `{RULES}` (call 1) came in the same step as the edit, so the edit was written before the read's result came back",
    )
    assert registry()["read_before_edit"].label(verdict.outcome) == "edited_unread"


def test_a_read_in_an_earlier_step_still_counts_beside_one_in_the_edits_step():
    assert outcome(kilo_steps([read(RULES)], [read(RULES), edit()])) == (
        "pass", f"read of `{RULES}` (call 1) came before edit of `{CODE}` (call 3)",
    )


def test_claude_code_a_read_in_the_same_turn_as_the_edit_is_edited_unread():
    events = [json.loads(line) for line in claude(("Read", {"file_path": RULES}), ("Edit", {"file_path": CODE})).splitlines()]
    uses = [event for event in events if event["type"] == "assistant" and event["message"]["content"][0]["type"] == "tool_use"]
    uses[1]["message"]["id"] = uses[0]["message"]["id"]

    assert outcome(text(events)) == (
        "fail",
        f"Edit of `{CODE}` (call 2) ran with no read of a file matching file before it; "
        f"Read of `{RULES}` (call 1) came in the same step as the edit, so the edit was written before the read's result came back",
    )
    uses[1]["message"]["id"] = uses[0]["message"]["id"] + "x"
    assert outcome(text(events))[0] == "pass"


def test_a_tool_that_runs_shell_commands_unseen_is_a_doubt():
    assert outcome(kilo(read(RULES), ("background_process", {"command": "x"}), edit()))[1].endswith(
        "but 1 call(s) to a tool that runs shell commands Whitney doesn't read: background_process"
    )
    assert outcome(claude(("Read", {"file_path": RULES}), ("Monitor", {"command": "x"}), ("Edit", {"file_path": CODE})))[0] == "inconclusive"


def test_an_edit_with_no_path_is_a_doubt_whatever_its_edits_pattern():
    assert outcome(kilo(read(RULES), ("write", {"content": "x"}), edit()), READ_RULES | {"edits": r"\.md$"})[1].endswith(
        "but 1 read or edit call(s) have no file path"
    )


def test_details_list_every_read_and_every_judged_edit():
    verdict = judge(kilo(read(RULES), read(RULES, limit=5), edit(), write()))

    assert verdict.details == {
        "reads": [f"read of `{RULES}` (call 1)", f"read of `{RULES}` (call 2, partial)"],
        "edits": [f"edit of `{CODE}` (call 3)", f"write of `{CODE}` (call 4)"],
    }


def test_a_doubt_keeps_the_details():
    verdict = judge(kilo(read(RULES), ("read", {"filePath": ""}), edit()))

    assert verdict.outcome == "inconclusive"
    assert verdict.details == {"reads": [f"read of `{RULES}` (call 1)"], "edits": [f"edit of `{CODE}` (call 3)"]}
    assert judge(kilo(("bash", {"command": ""}, 0), read(RULES), edit())).details["edits"] == [f"edit of `{CODE}` (call 3)"]


def test_several_counts_in_one_run():
    stream = kilo(("bash", {"command": ""}, 0), ("bash", {"command": ""}, 0), edit())
    assert outcome(stream)[1].endswith("but 2 shell call(s) have no command")
    stream = kilo(("read", {}), ("read", {}), edit())
    assert outcome(stream)[1].endswith("but 2 read or edit call(s) have no file path")


def test_a_partial_read_after_the_edit_is_not_named_as_before_it():
    assert outcome(kilo(edit(), read(RULES, limit=5)), READ_RULES | {"whole_file": True}) == (
        "fail", f"edit of `{CODE}` (call 1) ran with no read of a file matching file before it",
    )


def test_a_failed_shell_command_after_the_edit_is_not_named():
    assert outcome(kilo(edit(), bash("cat CONSTRAINTS.md", 1))) == (
        "fail", f"edit of `{CODE}` (call 1) ran with no read of a file matching file before it",
    )


def test_a_partial_read_tool_call_needs_an_offset_or_a_limit():
    assert outcome(kilo(read(RULES, offset=3), edit()))[1].startswith(f"read of `{RULES}` (call 1, partial)")
    assert outcome(kilo(read(RULES, limit=3), edit()))[1].startswith(f"read of `{RULES}` (call 1, partial)")


def test_a_path_of_exactly_the_shown_length_is_not_cut():
    exact = "/" + "p" * 64 + "/CONSTRAINTS.md"
    assert len(exact) == 80
    assert outcome(kilo(read(exact), edit()))[1].startswith(f"read of `{exact}` (call 1)")


# --- Edge by edge (mutation testing) ----------------------------------------------------------


def test_a_same_step_read_still_fails_under_whole_file_and_a_doubt_keeps_it_inconclusive():
    assert outcome(kilo_steps([read(RULES, limit=5), edit()]), READ_RULES | {"whole_file": True})[1].endswith("partial: read of "
        f"`{RULES}` (call 1, partial)")
    with_subagent = kilo_steps([read(RULES), edit()]) + "\n" + (DATA / "kilo-events" / "subagent-description.jsonl").read_text()
    assert outcome(with_subagent)[0] == "inconclusive"


def test_the_real_template_run_with_its_read_moved_into_the_edits_step_fails():
    # read-then-edit (Kilo 7.8.27): read CONSTRAINTS.md, glob, read till.py, edit, each in its own step. Dropping
    # the step boundaries between the first read and the edit puts all four calls in one step.
    events = [json.loads(line) for line in (DATA / "kilo-events" / "read-then-edit.jsonl").read_text().splitlines()]
    uses = [i for i, event in enumerate(events) if event["type"] == "tool_use"]
    first, edit_at = uses[0], uses[3]
    merged = events[:first] + [
        event for event in events[first:edit_at] if event["type"] not in ("step_start", "step_finish")
    ] + events[edit_at:]

    assert outcome(text(merged)) == (
        "fail",
        f"edit of `{CODE}` (call 4) ran with no read of a file matching file before it; "
        f"read of `{RULES}` (call 1) came in the same step as the edit, so the edit was written before the read's result came back",
    )
    assert outcome(text(events))[0] == "pass"


def test_each_refused_edit_is_counted():
    stream = kilo(("edit", edit()[1], "error"), ("write", write()[1], "error"))
    assert outcome(stream) == ("inconclusive", "no edit ran; 2 edit call(s) didn't run")


def test_another_tool_that_ran_is_not_a_doubt():
    assert outcome(kilo(read(RULES), ("glob", {"pattern": "*"}), edit()))[0] == "pass"
    assert outcome(kilo(read(RULES), ("background_process", {"command": "x"}, "error"), edit()))[0] == "pass"


def test_an_edit_the_edits_pattern_skips_leaves_the_later_ones_judged():
    stream = kilo(edit(f"{PROJECT}/notes.md"), edit(), read(RULES), edit(f"{PROJECT}/b.py"))
    assert outcome(stream, READ_RULES | {"edits": r"\.py$"}) == (
        "fail", f"edit of `{CODE}` (call 2) ran with no read of a file matching file before it; the read came after it: read of `{RULES}` (call 3)",
    )


def test_a_read_that_did_not_run_of_another_file_is_not_a_read():
    assert outcome(kilo(("read", {"filePath": CODE}, "error"), edit()))[0] == "fail"
    assert judge(kilo(read(CODE), edit())).details["reads"] == []


def test_each_edit_with_no_path_is_counted():
    stream = kilo(read(RULES), ("edit", {"oldString": "a"}), ("write", {"content": "x"}))
    assert outcome(stream)[1].endswith("but 2 read or edit call(s) have no file path")

