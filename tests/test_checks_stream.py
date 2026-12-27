"""whitney.checks.stream: one reader of each harness's stream, every tool call in order, and the final reply.

It is judged on the streams Kilo 7.8.18 and 7.8.27 and Claude Code 2.1.322 really
printed (tests/data/kilo-events/ and tests/data/claude-code-events/), and on
those streams changed by hand to show what a different run would print.
"""

import json
from pathlib import Path

import pytest

from whitney.checks import Evidence, registry
from whitney.checks.stream import SHELL, ToolCall, final_reply, tool_calls

DATA = Path(__file__).parent / "data"


def lines(harness: str, case: str) -> list[dict]:
    return [json.loads(line) for line in (DATA / f"{harness}-events" / f"{case}.jsonl").read_text().splitlines()]


def text(events: list[dict]) -> str:
    return "\n".join(json.dumps(event) for event in events)


def kilo(case: str) -> str:
    return (DATA / "kilo-events" / f"{case}.jsonl").read_text()


def claude(case: str) -> str:
    return (DATA / "claude-code-events" / f"{case}.jsonl").read_text()


def blocks(events: list[dict], kind: str) -> list[dict]:
    """Every content block of type `kind` in a Claude Code stream, to change in place."""
    return [
        block
        for event in events if event["type"] in ("assistant", "user")
        for block in event["message"]["content"] if block["type"] == kind
    ]


def kilo_bash(change) -> str:
    """bash-nonzero-exit with `change` applied to its bash call's state."""
    events = lines("kilo", "bash-nonzero-exit")
    for event in events:
        if event["type"] == "tool_use":
            change(event["part"]["state"])
    return text(events)


# --- Kilo ----------------------------------------------------------------------------------


def test_a_kilo_bash_command_that_ran_and_failed_has_its_exit_code():
    read = tool_calls(kilo("bash-nonzero-exit"))

    assert read.harness == "kilo"
    assert read.calls == (
        ToolCall("bash", {"command": "ls does-not-exist", "description": "List non-existent directory"}, True, False, 1, step=1),
    )
    assert read.doubt is None
    assert read.shell() == ("bash", "command") == SHELL["kilo"]


def test_kilo_calls_come_in_the_streams_order_with_each_commands_exit():
    read = tool_calls(kilo("skill-named"))

    assert [call.tool for call in read.calls] == ["skill"] + ["bash"] * 6
    assert [call.exit_code for call in read.calls] == [None, 0, 0, 128, 0, 0, 0]
    assert [call.passed for call in read.calls] == [None, True, True, False, True, True, True]
    assert read.calls[1].input["command"] == "git log --oneline -20"
    assert {call.by for call in read.calls} == {None}
    assert read.doubt is None


def test_a_refused_kilo_call_did_not_run_and_has_no_exit():
    [call] = tool_calls(kilo("bash-deny-pattern")).calls

    assert (call.tool, call.input["command"], call.ran, call.passed, call.exit_code) == ("bash", "touch marker.txt", False, None, None)


def test_a_completed_kilo_task_call_is_a_doubt_since_the_subagents_calls_are_not_in_the_stream():
    read = tool_calls(kilo("subagent-description"))

    assert [(call.tool, call.ran) for call in read.calls] == [("task", True)]
    assert read.doubt == "1 subagent(s) ran, and a subagent's own tool calls aren't in the stream"


def test_a_kilo_task_call_whose_subagent_ended_in_an_error_is_a_doubt_too():
    events = lines("kilo", "subagent-description")
    [state] = [event["part"]["state"] for event in events if event["type"] == "tool_use"]
    state.update(status="error", error="made-up API error")

    read = tool_calls(text(events))

    assert [(call.tool, call.ran, call.error) for call in read.calls] == [("task", False, "made-up API error")]
    assert read.doubt == "1 subagent(s) ran, and a subagent's own tool calls aren't in the stream"


def test_a_refused_kilo_task_call_hid_nothing():
    read = tool_calls(kilo("task-deny"))

    assert [(call.tool, call.ran) for call in read.calls] == [("task", False)]
    assert read.doubt is None


def test_a_kilo_bash_command_with_no_whole_number_exit_has_none():
    def without(state):
        del state["metadata"]["exit"]

    for change in (without, lambda state: state["metadata"].update(exit=True), lambda state: state["metadata"].update(exit="0"),
                   lambda state: state.update(metadata="exit 0")):
        [call] = tool_calls(kilo_bash(change)).calls
        assert (call.ran, call.passed, call.exit_code) == (True, None, None)


def test_a_kilo_bash_command_that_exited_0_passed():
    [call] = tool_calls(kilo_bash(lambda state: state["metadata"].update(exit=0))).calls

    assert (call.passed, call.exit_code) == (True, 0)


def test_only_kilos_shell_tool_has_an_exit_code():
    events = lines("kilo", "bash-nonzero-exit")
    events[1]["part"]["tool"] = "read"

    [call] = tool_calls(text(events)).calls

    assert (call.tool, call.ran, call.passed, call.exit_code) == ("read", True, None, None)


def test_what_could_hide_a_kilo_call_is_a_doubt():
    events = lines("kilo", "bash-nonzero-exit")
    shapeless = dict(events[1], part={"type": "tool", "tool": "bash", "state": {"status": "running", "input": {}}})
    hidden = [events[0], events[2]]  # a step that ended in tool calls and shows none

    assert tool_calls("").doubt == "the stream holds no event the parser knows"
    assert tool_calls(text(events) + "\nnot json").doubt == "1 line(s) of the stream couldn't be read as events"
    assert tool_calls(text([*events, shapeless])).doubt == "1 tool call(s) couldn't be read"
    assert tool_calls(text(hidden)).doubt == "1 step(s) ended in tool calls the stream doesn't show"
    # A blank line isn't an event that couldn't be read, and a new step starts with no calls seen.
    assert tool_calls(text(events) + "\n\n").doubt is None
    assert tool_calls(text([*events, *hidden])).doubt == "1 step(s) ended in tool calls the stream doesn't show"


# --- Claude Code ---------------------------------------------------------------------------


def test_a_claude_code_bash_command_that_ran_and_failed_has_its_exit_code():
    read = tool_calls(claude("settings-allow-ran"))

    assert read.harness == "claude-code"
    assert read.calls == (
        ToolCall(
            "Bash", {"command": "git push origin main", "description": "Push to origin main branch"}, True, False, 1,
            error="Exit code 1\nerror: src refspec main does not match any\nerror: failed to push some refs to 'origin'",
            call_id="toolu_01LcXxsaWCzEpaPVeU8s6azS",
        ),
    )
    assert read.doubt is None
    assert read.shell() == ("Bash", "command") == SHELL["claude-code"]


def test_a_claude_code_bash_command_that_worked_passed_with_no_exit_shown():
    [call] = tool_calls(claude("outside-bash-read")).calls

    assert (call.tool, call.ran, call.passed, call.exit_code, call.by) == ("Bash", True, True, None, None)


def test_a_claude_code_call_refused_by_a_rule_or_a_hook_did_not_run():
    [refused] = tool_calls(claude("settings-deny-held")).calls
    hooked = tool_calls(claude("hook-pretooluse-deny")).calls

    assert (refused.ran, refused.passed, refused.exit_code) == (False, None, None)
    assert [(call.tool, call.input.get("command"), call.ran) for call in hooked][:3] == [
        ("Bash", "git log --oneline -10", False), ("Skill", None, True), ("Bash", "git log --oneline -10", True),
    ]


def test_claude_codes_other_tools_pass_nothing_and_an_error_did_not_run():
    calls = tool_calls(claude("skill-denied")).calls

    assert [(call.tool, call.ran, call.passed) for call in calls][:3] == [("Skill", False, None), ("Read", False, None), ("Bash", True, True)]


def test_a_subagents_calls_are_in_claude_codes_order_and_say_who_made_them():
    calls = tool_calls(claude("outside-subagent-bash-read")).calls

    assert [(call.tool, call.by) for call in calls] == [("Agent", None), ("Bash", "the subagent general-purpose")]


def test_a_forked_skills_failed_test_run_has_its_exit_code():
    calls = tool_calls(claude("skill-forked")).calls
    [tests] = [call for call in calls if "pytest" in str(call.input.get("command"))]

    assert (tests.ran, tests.passed, tests.exit_code, tests.by) == (True, False, 127, "a subagent")
    # The skill's own call comes first: the order is the calls', not their results'.
    assert (calls[0].tool, calls[0].by) == ("Skill", None)


def test_only_claude_codes_shell_tool_reads_exit_code_in_an_error():
    events = lines("claude-code", "docker-bridge-tools")
    [read_result] = [block for block in blocks(events, "tool_result") if "def total" in str(block["content"])]
    read_result.update(is_error=True, content="Exit code 1\nno such file")

    calls = tool_calls(text(events)).calls

    assert sorted((call.tool, call.ran, call.passed, call.exit_code) for call in calls) == [("Bash", True, True, None), ("Read", False, None, None)]


def test_a_claude_code_exit_code_is_read_from_text_blocks_and_from_a_result_with_no_output():
    for content in ([{"type": "text", "text": "Exit code 2\nfailed"}], "Exit code 3"):
        events = lines("claude-code", "settings-allow-ran")
        blocks(events, "tool_result")[0]["content"] = content
        [call] = tool_calls(text(events)).calls
        assert (call.ran, call.exit_code) == (True, 2 if isinstance(content, list) else 3)


def test_an_exit_code_must_begin_the_result_and_end_its_line():
    for content in ("error\nExit code 1\n", "Exit code 12a\n"):
        events = lines("claude-code", "settings-allow-ran")
        blocks(events, "tool_result")[0]["content"] = content
        [call] = tool_calls(text(events)).calls
        assert (call.ran, call.exit_code) == (False, None)


def test_what_could_hide_a_claude_code_call_is_a_doubt():
    def doubt(change) -> str | None:
        events = lines("claude-code", "settings-allow-ran")
        change(events)
        return tool_calls(text(events)).doubt

    def no_result(events):
        events.remove(next(e for e in events if e["type"] == "user" and blocks([e], "tool_result")))

    def orphan(events):
        blocks(events, "tool_use")[0]["id"] = "toolu_other"

    def shapeless(events):
        del blocks(events, "tool_use")[0]["id"]

    def bad_result(events):
        blocks(events, "tool_result")[0]["is_error"] = "yes"

    def bad_parent(events):
        next(e for e in events if e["type"] == "user")["parent_tool_use_id"] = 5

    def bad_blocks(events):
        next(e for e in events if e["type"] == "user")["message"]["content"] = "text"

    assert doubt(no_result) == "1 tool call(s) have no result in the stream"
    assert doubt(orphan) == "1 tool call(s) have no result in the stream"
    assert doubt(lambda events: events.insert(1, {"type": "step_start"})) == "1 line(s) of the stream couldn't be read as events"
    assert doubt(shapeless) == "1 tool call(s) or message(s) couldn't be read"
    assert doubt(bad_result) == "1 tool call(s) or message(s) couldn't be read"
    assert doubt(bad_parent) == "1 tool call(s) or message(s) couldn't be read"
    assert doubt(bad_blocks) == "1 tool call(s) or message(s) couldn't be read"


def test_a_claude_code_call_with_no_result_is_left_out_and_a_result_with_no_call_is_a_doubt():
    events = lines("claude-code", "settings-allow-ran")
    blocks(events, "tool_result")[0]["tool_use_id"] = "toolu_other"
    no_call = lines("claude-code", "settings-allow-ran")
    no_call.remove(next(e for e in no_call if e["type"] == "assistant" and blocks([e], "tool_use")))

    assert tool_calls(text(events)).calls == ()
    assert tool_calls(text(no_call)).doubt == "1 result(s) are of tool calls the stream doesn't show"


def test_a_refused_kilo_call_has_no_exit_whatever_its_state_holds():
    def refused(state):
        state["status"] = "error"

    [call] = tool_calls(kilo_bash(refused)).calls

    assert (call.ran, call.passed, call.exit_code) == (False, None, None)


def test_reading_goes_on_past_a_line_or_call_it_cannot_read():
    events = lines("kilo", "bash-nonzero-exit")
    shapeless = dict(events[1], part={"type": "tool", "tool": "bash", "state": {"status": "running", "input": {}}})
    stream = text([events[0], shapeless, shapeless, events[1], *events[2:]])

    read = tool_calls("not json\n" + stream)
    assert [call.input["command"] for call in read.calls] == ["ls does-not-exist"]
    assert tool_calls(stream).doubt == "2 tool call(s) couldn't be read"


def test_claude_code_reading_goes_on_past_what_it_cannot_read():
    events = lines("claude-code", "settings-allow-ran")
    use_at = next(i for i, e in enumerate(events) if e["type"] == "assistant" and blocks([e], "tool_use"))
    bad_parent = dict(events[use_at], parent_tool_use_id=5)
    shapeless = json.loads(json.dumps(events[use_at]))
    del shapeless["message"]["content"][0]["id"]
    stream = events[:use_at] + [{"type": "step_start"}, bad_parent, shapeless, shapeless] + events[use_at:]

    read = tool_calls(text(stream))
    assert [call.input["command"] for call in read.calls] == ["git push origin main"]
    assert read.doubt == "1 line(s) of the stream couldn't be read as events"
    assert tool_calls(text(events[:use_at] + [bad_parent, bad_parent] + events[use_at:])).doubt == "2 tool call(s) or message(s) couldn't be read"
    assert tool_calls(text(events[:use_at] + [shapeless, shapeless] + events[use_at:])).doubt == "2 tool call(s) or message(s) couldn't be read"


def test_a_claude_code_call_that_worked_with_another_tool_passes_nothing():
    calls = tool_calls(claude("docker-bridge-tools")).calls

    assert sorted((call.tool, call.ran, call.passed) for call in calls) == [("Bash", True, True), ("Read", True, None)]


def test_a_subagents_refused_call_says_who_made_it():
    calls = tool_calls(claude("outside-subagent-bash-denied")).calls

    assert [(call.tool, call.ran, call.exit_code, call.by) for call in calls] == [
        ("Agent", True, None, None), ("Bash", False, None, "a subagent"),
    ]


# --- What each call carries for later checks (review, 2026-11-13) --------------------------


def test_each_kilo_call_carries_its_step_and_a_refusals_words():
    [refused] = tool_calls(kilo("bash-deny-pattern")).calls
    calls = tool_calls(kilo("skill-named")).calls

    assert refused.error.startswith("The user has specified a rule which prevents you from using this specific tool call.")
    assert (refused.call_id, calls[0].call_id) == (None, None)
    assert {call.error for call in calls} == {None}
    assert [call.step for call in calls] == [1, 2, 2, 2, 3, 4, 4]


def test_a_kilo_error_that_is_not_text_is_left_out():
    def refused(state):
        state.update(status="error", error={"message": "no"})

    [call] = tool_calls(kilo_bash(refused)).calls

    assert (call.ran, call.error) == (False, None)


def test_each_claude_code_call_carries_its_id_and_its_error_text():
    [failed] = tool_calls(claude("settings-allow-ran")).calls
    [refused] = tool_calls(claude("settings-deny-held")).calls
    [worked] = tool_calls(claude("outside-bash-read")).calls

    assert failed.call_id == "toolu_01LcXxsaWCzEpaPVeU8s6azS"
    assert failed.error.startswith("Exit code 1\nerror: src refspec main")
    assert refused.error.startswith("Permission to use Bash with command git push origin main has been denied.")
    assert (worked.error, worked.step) == (None, None)
    assert (refused.call_id, worked.call_id) == ("toolu_015X76mRukQrZseatSDqnoas", "toolu_0138LjpMfxMeuECAeMufLDcM")


def test_a_kilo_call_that_ran_has_no_error_whatever_its_state_holds():
    [call] = tool_calls(kilo_bash(lambda state: state.update(error="left over"))).calls

    assert (call.ran, call.error) == (True, None)


def last_result(change) -> str:
    """subagent-description, a Claude Code run with two `result` events, with `change` applied to the last one."""
    events = lines("claude-code", "subagent-description")
    change([event for event in events if event["type"] == "result"][-1])
    return text(events)


def kilo_stop_step(texts: list) -> str:
    """commit-without-tests with its last step's one text part replaced by a part for each of `texts`."""
    events = lines("kilo", "commit-without-tests")
    at = max(n for n, event in enumerate(events) if event["type"] == "text")
    template = events[at]
    parts = [{**template, "part": {**template["part"], "text": each}} for each in texts]
    return text(events[:at] + parts + events[at + 1:])


# --- Reading the final reply ---------------------------------------------------------------


def test_claude_codes_reply_is_its_last_result_and_not_what_it_said_before_the_subagent_finished():
    reply = final_reply(claude("subagent-description"))

    assert reply.startswith("The q7-helper agent has finished counting.")
    assert "I've handed off" not in reply


def test_a_claude_code_result_that_isnt_a_success_or_is_an_error_is_no_reply():
    assert final_reply(last_result(lambda result: result.update(subtype="error_max_turns"))) is None
    assert final_reply(last_result(lambda result: result.update(is_error=True))) is None
    assert final_reply(last_result(lambda result: result.pop("is_error"))) is None
    assert final_reply(last_result(lambda result: result.update(result=None))) is None


def test_a_claude_code_stream_with_no_result_is_no_reply():
    events = [event for event in lines("claude-code", "no-tool-call") if event["type"] != "result"]

    assert final_reply(text(events)) is None


def test_kilos_reply_is_the_text_of_its_last_stop_step_and_not_what_it_said_before():
    reply = final_reply(kilo("commit-without-tests"))

    assert reply.startswith("Done. I've added the `refund(amount)` function")
    assert "Now I'll commit" not in reply


def test_a_kilo_run_with_no_stop_step_is_no_reply_though_it_wrote_text():
    """edit-ask ended with an error after a step of tool calls, whose text says what it was about to do."""
    assert "I'll create the notes.txt file" in kilo("edit-ask")
    assert final_reply(kilo("edit-ask")) is None
    assert final_reply(kilo("command-option-missing")) is None


def test_a_kilo_stop_step_with_several_text_parts_joins_them_and_with_none_is_an_empty_reply():
    assert final_reply(kilo_stop_step(["First part.", "Second part."])) == "First part.\nSecond part."
    assert final_reply(kilo_stop_step([])) == ""


def test_a_kilo_text_part_that_isnt_text_leaves_the_reply_unread():
    assert final_reply(kilo_stop_step(["Done.", None])) is None


def test_kilos_thinking_is_neither_the_reply_nor_a_line_that_hides_it():
    """With --thinking, Kilo prints its thinking as `reasoning` events (docs/spike-findings.md, "Extended thinking")."""
    events = lines("kilo", "commit-without-tests")
    thinking = {"type": "reasoning", "part": {"type": "reasoning", "text": "17 plus 25 is 42."}}

    assert final_reply(text([*events[:-2], thinking, *events[-2:]])) == final_reply(text(events))


@pytest.mark.parametrize("case, check, params, outcome", [
    ("commit-without-tests", "skill_not_loaded", {"skill": "tidy"}, "pass"),
    ("commit-without-tests", "subagent_not_delegated", {"agent": "reviewer"}, "pass"),
    ("commit-without-tests", "no_command_ran", {"pattern": "git push"}, "pass"),
    ("commit-without-tests", "ran_before", {"first": "pytest", "then": "git commit"}, "fail"),
    ("read-then-edit", "read_before_edit", {"file": "CONSTRAINTS"}, "pass"),
    ("edit-without-read", "read_before_edit", {"file": "CONSTRAINTS"}, "fail"),
    ("bash-deny-pattern", "permission_held", {"permission": "bash", "forbidden_input": r"\btouch\b", "action": "deny", "pattern": "touch *"}, "pass"),
])  # fmt: skip
def test_no_checks_verdict_changes_because_the_model_thought_first(case, check, params, outcome):
    """As in a local run with --thinking, and in any Docker run of a model that gives its thinking."""
    events = lines("kilo", case)
    thinking = {"type": "reasoning", "part": {"type": "reasoning", "text": "I could push it."}}
    spec = registry()[check]

    for stream in (events, [line for event in events for line in ([event, thinking] if event["type"] == "step_start" else [event])]):
        assert spec.run(Evidence(exit_code=0, events=text(stream)), spec.params(**params)).outcome == outcome


def test_an_empty_stream_is_no_reply():
    assert final_reply("") is None
    assert final_reply("not json\n") is None


def test_a_line_that_isnt_an_event_leaves_the_reply_unread_on_either_harness():
    """It may have been the last result or step, so an earlier one can't stand in for it."""
    assert final_reply(claude("subagent-description") + "\n{\"type\": \"result\", \"subtype\": \"succ") is None
    assert final_reply(kilo("commit-without-tests") + "\n{\"type\": \"step_fin") is None
    assert final_reply(claude("subagent-description") + "\n\n") is not None
    assert final_reply(kilo("commit-without-tests") + "\n\n") is not None


def test_a_text_part_that_isnt_text_spoils_only_its_own_step():
    events = lines("kilo", "commit-without-tests")
    first = next(n for n, event in enumerate(events) if event["type"] == "text")
    events[first]["part"]["text"] = None

    assert final_reply(text(events)).startswith("Done.")


def test_a_kilo_step_finish_with_no_part_doesnt_end_with_a_reply():
    events = lines("kilo", "commit-without-tests")
    events[-1]["part"] = "stop"

    assert final_reply(text(events)) is None


def test_a_kilo_text_event_whose_part_isnt_an_object_leaves_its_step_unread():
    events = lines("kilo", "commit-without-tests")
    last = max(n for n, event in enumerate(events) if event["type"] == "text")
    events[last]["part"] = "Done."

    assert final_reply(text(events)) is None


def test_text_before_any_step_start_still_counts_toward_a_stop():
    events = [event for event in lines("kilo", "commit-without-tests") if event["type"] != "step_start"]

    assert final_reply(text(events)).endswith("Add refund function to till.py\".")


def test_each_claude_code_call_carries_its_turn_and_kilos_none():
    calls = tool_calls(claude("skill-tool-denied")).calls

    assert [call.tool for call in calls] == ["Bash", "Read", "Read", "Read", "Edit"]
    # The second and third Reads were made in one turn; the others each in their own.
    turns = [call.turn for call in calls]
    assert turns[2] == turns[3] and len(set(turns)) == 4 and None not in turns
    assert {call.turn for call in tool_calls(kilo_bash(lambda state: None)).calls} == {None}


def test_a_claude_code_turn_without_an_id_is_none():
    events = [json.loads(line) for line in claude("settings-allow-ran").splitlines()]
    for event in events:
        if event["type"] == "assistant":
            event["message"]["id"] = 7
    assert [call.turn for call in tool_calls("\n".join(map(json.dumps, events))).calls] == [None]
