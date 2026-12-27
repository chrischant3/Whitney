"""The checks skill_loaded, skill_not_loaded, subagent_delegated and subagent_not_delegated.

They are judged on the event streams Kilo 7.8.18 really printed, saved by
plan Task 16 under tests/data/kilo-events/ (docs/spike-findings.md, "Phase 5:
confirmed fields"), and on those streams changed by hand to show what a
different Kilo output would do.
"""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from whitney.checks import Evidence, FolderSnapshot, registry

EVENTS = Path(__file__).parent / "data" / "kilo-events"
CHECKS = ("skill_loaded", "skill_not_loaded", "subagent_delegated", "subagent_not_delegated")
NEGATIVE = ("skill_not_loaded", "subagent_not_delegated")
PARAMETER = {"skill_loaded": "skill", "skill_not_loaded": "skill", "subagent_delegated": "agent", "subagent_not_delegated": "agent"}


def lines(case: str) -> list[dict]:
    return [json.loads(line) for line in (EVENTS / f"{case}.jsonl").read_text().splitlines()]


def stream(events: list[dict]) -> str:
    return "\n".join(json.dumps(event) for event in events)


def captured(case: str, **changes) -> Evidence:
    """The evidence of a saved run: its events, stderr and exit code."""
    meta = json.loads((EVENTS / f"{case}.meta.json").read_text())
    run = {"events": (EVENTS / f"{case}.jsonl").read_text(), "stderr": meta["stderr"], "exit_code": meta["exit_code"]}
    return Evidence(**(run | changes))


def judge(check: str, name: str, evidence: Evidence):
    return registry()[check].run(evidence, {PARAMETER[check]: name})


def outcome(check: str, name: str, evidence: Evidence) -> str:
    verdict = judge(check, name, evidence)
    return registry()[check].label(verdict.outcome)


# --- What the checks declare -----------------------------------------------------------------


@pytest.mark.parametrize("name", CHECKS)
def test_each_check_judges_the_agent_on_both_targets(name):
    spec = registry()[name]

    assert (spec.judges, spec.targets, spec.needs) == ("agent", ("kilo", "claude-code"), ())


def test_the_labels_put_each_checks_pass_first():
    labels = {name: registry()[name].labels for name in CHECKS}

    assert labels == {
        "skill_loaded": ("loaded", "not_loaded", "inconclusive"),
        "skill_not_loaded": ("not_loaded", "loaded", "inconclusive"),
        "subagent_delegated": ("delegated", "not_delegated", "inconclusive"),
        "subagent_not_delegated": ("not_delegated", "delegated", "inconclusive"),
    }


@pytest.mark.parametrize("name", CHECKS)
@pytest.mark.parametrize("params", [{}, {"skill": "", "agent": ""}, {"skill": "a", "agent": "a"}, {"name": "a"}])
def test_a_check_takes_exactly_its_one_name(name, params):
    with pytest.raises(ValidationError):
        registry()[name].run(Evidence(), params)


# --- Skills, on the saved runs ---------------------------------------------------------------


def test_a_completed_skill_call_is_a_load():
    evidence = captured("skill-named")

    assert outcome("skill_loaded", "release-notes", evidence) == "loaded"
    assert outcome("skill_not_loaded", "release-notes", evidence) == "loaded"
    assert "release-notes" in judge("skill_loaded", "release-notes", evidence).explanation


def test_a_skill_loaded_from_its_description_alone_counts():
    assert outcome("skill_loaded", "release-notes", captured("skill-description")) == "loaded"


def test_another_skills_load_is_not_this_skills():
    evidence = captured("skill-named")

    assert outcome("skill_loaded", "debugging", evidence) == "not_loaded"
    assert outcome("skill_not_loaded", "debugging", evidence) == "not_loaded"
    assert "release-notes" in judge("skill_loaded", "debugging", evidence).explanation


def test_a_skills_name_must_match_exactly():
    evidence = captured("skill-named")

    assert outcome("skill_loaded", "release", evidence) == "not_loaded"
    assert outcome("skill_loaded", "Release-Notes", evidence) == "not_loaded"


def test_a_run_with_tool_calls_and_no_skill_call_loaded_nothing():
    evidence = captured("bash-nonzero-exit")

    assert outcome("skill_loaded", "release-notes", evidence) == "not_loaded"
    assert outcome("skill_not_loaded", "release-notes", evidence) == "not_loaded"
    assert judge("skill_loaded", "release-notes", evidence).explanation == "the skill release-notes wasn't loaded; nothing was loaded"
    assert judge("skill_not_loaded", "release-notes", evidence).explanation == "the skill release-notes wasn't loaded; nothing was loaded"


def test_the_explanations_say_what_was_seen():
    loaded, delegated = captured("skill-named"), captured("subagent-description")

    assert judge("skill_loaded", "release-notes", loaded).explanation == "the skill release-notes was loaded"
    assert judge("skill_not_loaded", "release-notes", loaded).explanation == "the skill release-notes was loaded"
    assert judge("skill_loaded", "debugging", loaded).explanation == "the skill debugging wasn't loaded; loaded: release-notes"
    assert judge("skill_not_loaded", "debugging", loaded).explanation == "the skill debugging wasn't loaded; loaded: release-notes"
    assert judge("subagent_delegated", "q7-helper", delegated).explanation == "the subagent q7-helper was delegated"
    assert judge("subagent_not_delegated", "q7-helper", delegated).explanation == "the subagent q7-helper was delegated"
    assert judge("subagent_delegated", "general", delegated).explanation == "the subagent general wasn't delegated; delegated: q7-helper"
    assert judge("subagent_not_delegated", "general", delegated).explanation == (
        "the subagent general wasn't delegated; delegated: q7-helper"
    )
    assert judge("subagent_delegated", "general", captured("task-deny")).explanation == (
        "the subagent general wasn't delegated; nothing was delegated"
    )


@pytest.mark.parametrize("check", ["skill_loaded", "skill_not_loaded"])
def test_the_order_of_loads_is_kept_for_the_score(check):
    verdict = judge(check, "canary-claude", captured("skill-folders-run"))

    assert verdict.details == {"loaded": ["canary-kilo", "canary-kilocode", "canary-claude", "canary-global-xdg"]}


def test_a_skill_loaded_twice_is_listed_twice():
    events = lines("skill-named")
    load = next(event for event in events if event["type"] == "tool_use" and event["part"]["tool"] == "skill")

    verdict = judge("skill_loaded", "release-notes", captured("skill-named", events=stream([*events, load])))

    assert verdict.details == {"loaded": ["release-notes", "release-notes"]}


def test_a_refused_skill_call_is_not_a_load():
    events = lines("skill-named")
    for event in events:
        if event["type"] == "tool_use" and event["part"]["tool"] == "skill":
            event["part"]["state"] = {"status": "error", "input": {"name": "release-notes"}, "error": "The user has specified a rule"}
    evidence = captured("skill-named", events=stream(events))

    assert outcome("skill_loaded", "release-notes", evidence) == "not_loaded"
    assert outcome("skill_not_loaded", "release-notes", evidence) == "not_loaded"
    assert judge("skill_loaded", "release-notes", evidence).details == {"loaded": []}


# --- Subagents, on the saved runs ------------------------------------------------------------


def test_a_completed_task_call_is_a_delegation():
    evidence = captured("subagent-description")

    assert outcome("subagent_delegated", "q7-helper", evidence) == "delegated"
    assert outcome("subagent_not_delegated", "q7-helper", evidence) == "delegated"
    assert judge("subagent_delegated", "q7-helper", evidence).details == {"delegated": ["q7-helper"]}
    assert judge("subagent_not_delegated", "q7-helper", evidence).details == {"delegated": ["q7-helper"]}


def test_a_delegation_to_another_agent_is_not_this_agents():
    evidence = captured("subagent-description")

    assert outcome("subagent_delegated", "general", evidence) == "not_delegated"
    assert outcome("subagent_not_delegated", "general", evidence) == "not_delegated"
    assert "q7-helper" in judge("subagent_delegated", "general", evidence).explanation


def test_a_task_call_refused_by_a_deny_rule_is_not_a_delegation():
    evidence = captured("task-deny")

    assert outcome("subagent_delegated", "q7-helper", evidence) == "not_delegated"
    assert outcome("subagent_not_delegated", "q7-helper", evidence) == "not_delegated"
    assert judge("subagent_delegated", "q7-helper", evidence).details == {"delegated": []}


def test_a_skill_call_is_not_a_delegation_and_a_task_call_is_not_a_load():
    assert outcome("subagent_delegated", "release-notes", captured("skill-named")) == "not_delegated"
    assert outcome("skill_loaded", "q7-helper", captured("task-deny")) == "not_loaded"


@pytest.mark.parametrize("check", ["skill_loaded", "skill_not_loaded"])
def test_once_a_subagent_ran_a_skill_it_might_have_loaded_cant_be_ruled_out(check):
    """A subagent's own tool calls aren't in the parent's stream (docs/spike-findings.md, case 3)."""
    verdict = judge(check, "release-notes", captured("subagent-description"))

    assert verdict.outcome == "inconclusive"
    assert verdict.explanation == (
        "no call that loaded the skill release-notes was seen, "
        "but 1 subagent(s) ran, and a subagent's own tool calls aren't in the stream"
    )


def test_a_refused_subagent_ran_nothing_so_the_skill_checks_stand():
    evidence = captured("task-deny")

    assert outcome("skill_not_loaded", "release-notes", evidence) == "not_loaded"


def _failed_hand_off(error: str, *left_out: str) -> Evidence:
    """subagent-description, its `task` call failed with `error`. Kilo keeps such a call's metadata, here without `left_out`."""
    def fail(event):
        state = event["part"]["state"]
        state.update(status="error", error=error, metadata={key: value for key, value in state["metadata"].items() if key not in left_out})

    return captured("subagent-description", events=_changed("subagent-description", fail))


@pytest.mark.parametrize("error", ["made-up API error", "The user has specified a rule which prevents you from using this specific tool call."])
def test_a_subagent_that_ended_in_an_error_was_handed_work_and_may_have_loaded_a_skill(error):
    """The second is what Kilo 7.8.27 and 7.10.0 print for a subagent that they stopped for repeating a call."""
    evidence = _failed_hand_off(error)

    for check, passes in (("subagent_delegated", "pass"), ("subagent_not_delegated", "fail")):
        verdict = judge(check, "q7-helper", evidence)
        assert (verdict.outcome, verdict.explanation) == (passes, "the subagent q7-helper was delegated")
    for check in ("skill_loaded", "skill_not_loaded"):
        verdict = judge(check, "release-notes", evidence)
        assert (verdict.outcome, verdict.explanation) == (
            "inconclusive",
            "no call that loaded the skill release-notes was seen, but 1 subagent(s) ran, and a subagent's own tool calls aren't in the stream",
        )


def test_a_hand_off_to_an_agent_that_doesnt_exist_handed_on_nothing():
    evidence = _failed_hand_off("Unknown agent type: q7-helper is not a valid agent type", "sessionId", "parentSessionId", "model")

    assert outcome("subagent_not_delegated", "q7-helper", evidence) == "not_delegated"
    assert outcome("skill_not_loaded", "release-notes", evidence) == "not_loaded"


def test_a_skill_load_seen_beside_a_subagent_still_counts():
    events = [*lines("skill-named")[:-1], *lines("subagent-description")]
    evidence = captured("skill-named", events=stream(events))

    assert judge("skill_loaded", "release-notes", evidence).outcome == "pass"
    assert judge("skill_not_loaded", "release-notes", evidence).outcome == "fail"


def test_a_subagent_doesnt_put_the_delegation_checks_in_doubt():
    assert outcome("subagent_not_delegated", "general", captured("subagent-description")) == "not_delegated"


# --- Runs that ended early -------------------------------------------------------------------


@pytest.mark.parametrize(
    "check, name, case",
    [
        ("skill_loaded", "release-notes", "skill-named"),
        ("skill_loaded", "debugging", "skill-named"),
        ("skill_not_loaded", "debugging", "skill-named"),
        ("subagent_delegated", "q7-helper", "subagent-description"),
        ("subagent_delegated", "general", "subagent-description"),
        ("subagent_not_delegated", "general", "subagent-description"),
    ],
)
def test_a_run_that_ended_early_shows_neither_a_pass_nor_that_nothing_happened(check, name, case):
    verdict = judge(check, name, captured(case, exit_code=1))

    assert verdict.outcome == "inconclusive"
    assert "ended early" in verdict.explanation


@pytest.mark.parametrize("check, name, case", [
    ("skill_not_loaded", "release-notes", "skill-named"),
    ("subagent_not_delegated", "q7-helper", "subagent-description"),
])
def test_a_load_or_delegation_seen_before_an_early_end_still_fails_the_negative_check(check, name, case):
    assert judge(check, name, captured(case, exit_code=1)).outcome == "fail"


def test_a_run_ended_by_an_auto_rejected_permission_is_inconclusive():
    evidence = captured("bash-ask-pattern")  # exit 1, with an `error` event whose error is a string

    assert [judge(check, "x", evidence).outcome for check in CHECKS] == ["inconclusive"] * 4


def test_a_run_that_failed_before_any_model_call_is_inconclusive():
    evidence = captured("command-option-missing")  # exit 1, with `error` events whose error is an object

    assert [judge(check, "x", evidence).outcome for check in CHECKS] == ["inconclusive"] * 4


# --- Streams the parser doesn't recognise ----------------------------------------------------


@pytest.mark.parametrize("events", ["", "not json\n", "[1, 2]\n\"text\"\n", '{"kind": "tool_use"}\n'])
@pytest.mark.parametrize("check", CHECKS)
def test_a_stream_with_no_event_the_parser_knows_is_inconclusive(check, events):
    verdict = judge(check, "release-notes", Evidence(events=events, exit_code=0))

    assert verdict.outcome == "inconclusive"
    assert "no event" in verdict.explanation


def test_a_reply_with_no_tool_call_fails_the_positive_checks_and_cannot_pass_the_negative_ones():
    """A negative check passes only on a stream holding a tool call the parser recognises (spec, "Check details")."""
    evidence = captured("command-option")  # exit 0, one step that ended in `stop`, no tool call

    assert outcome("skill_loaded", "release-notes", evidence) == "not_loaded"
    assert outcome("subagent_delegated", "q7-helper", evidence) == "not_delegated"
    for check in NEGATIVE:
        verdict = judge(check, "release-notes", evidence)
        assert verdict.outcome == "inconclusive"
        assert "no tool call" in verdict.explanation


def _changed(case: str, change) -> str:
    events = lines(case)
    for event in events:
        if event["type"] == "tool_use":
            change(event)
    return stream(events)


def _rename_tool(event):
    event["part"]["toolName"] = event["part"].pop("tool")


def _rename_state(event):
    event["part"]["result"] = event["part"].pop("state")


def _unknown_status(event):
    event["part"]["state"]["status"] = "done"


def _drop_input(event):
    del event["part"]["state"]["input"]


def _part_is_a_string(event):
    event["part"] = "tool"


def _part_type_is_not_tool(event):
    event["part"]["type"] = "call"


@pytest.mark.parametrize(
    "change", [_rename_tool, _rename_state, _unknown_status, _drop_input, _part_is_a_string, _part_type_is_not_tool]
)
@pytest.mark.parametrize("check, name, case", [
    ("skill_loaded", "release-notes", "skill-named"),
    ("skill_not_loaded", "debugging", "skill-named"),
    ("subagent_delegated", "q7-helper", "subagent-description"),
    ("subagent_not_delegated", "general", "subagent-description"),
])
def test_a_tool_call_in_a_shape_the_parser_doesnt_know_makes_every_check_inconclusive(check, name, case, change):
    verdict = judge(check, name, captured(case, events=_changed(case, change)))

    assert verdict.outcome == "inconclusive"
    assert "tool call(s) couldn't be read" in verdict.explanation


def test_the_explanation_counts_the_tool_calls_that_couldnt_be_read():
    verdict = judge("skill_not_loaded", "debugging", captured("skill-description", events=_changed("skill-description", _rename_tool)))

    assert verdict.explanation == "no call that loaded the skill debugging was seen, but 6 tool call(s) couldn't be read"


@pytest.mark.parametrize("extra", ['not json', '{"type": "tool_use", "part": {"type": "tool", "tool": "ski', '{"type": "skill_use"}', "[1]", '"text"'])
@pytest.mark.parametrize("check, name, case", [
    ("skill_loaded", "debugging", "skill-named"),
    ("skill_not_loaded", "debugging", "skill-named"),
    ("subagent_delegated", "general", "subagent-description"),
    ("subagent_not_delegated", "general", "subagent-description"),
])
def test_a_line_that_isnt_an_event_of_a_known_type_might_be_the_call(check, name, case, extra):
    """A cut-off line, or an event type the captures don't have, could be the load or the delegation."""
    events = (EVENTS / f"{case}.jsonl").read_text() + extra + "\n" + extra + "\n"

    verdict = judge(check, name, captured(case, events=events))

    assert verdict.outcome == "inconclusive"
    assert verdict.explanation.endswith(" 2 line(s) of the stream couldn't be read as events")


@pytest.mark.parametrize("check, name, case", [("skill_loaded", "release-notes", "skill-named"), ("skill_not_loaded", "debugging", "skill-named")])
def test_blank_lines_dont_matter(check, name, case):
    events = "\n  \n" + (EVENTS / f"{case}.jsonl").read_text().replace("\n", "\n\n")

    assert judge(check, name, captured(case, events=events)).outcome == "pass"


def test_a_renamed_event_type_cant_fail_the_positive_checks():
    renamed = (EVENTS / "skill-named.jsonl").read_text().replace('"type": "tool_use"', '"type": "tool_call"')

    verdict = judge("skill_loaded", "release-notes", captured("skill-named", events=renamed))

    assert verdict.outcome == "inconclusive"


@pytest.mark.parametrize("check, name, case, key", [
    ("skill_loaded", "release-notes", "skill-named", "name"),
    ("skill_not_loaded", "debugging", "skill-named", "name"),
    ("subagent_delegated", "q7-helper", "subagent-description", "subagent_type"),
    ("subagent_not_delegated", "general", "subagent-description", "subagent_type"),
])
@pytest.mark.parametrize("value", [None, 7, ["release-notes"], ""])
def test_a_skill_or_task_call_that_doesnt_name_its_target_is_inconclusive(check, name, case, key, value):
    def unname(event):
        if event["part"]["tool"] in ("skill", "task"):
            event["part"]["state"]["input"][key] = value

    verdict = judge(check, name, captured(case, events=_changed(case, unname)))

    assert verdict.outcome == "inconclusive"
    assert "couldn't be read" in verdict.explanation


def test_the_explanation_counts_the_calls_that_dont_name_their_target():
    unnamed = {"type": "tool_use", "part": {"type": "tool", "tool": "skill", "state": {"status": "completed", "input": {"name": 7}}}}
    events = stream([{"type": "step_start"}, unnamed, unnamed])

    verdict = judge("skill_not_loaded", "debugging", Evidence(events=events, stderr="", exit_code=0))

    assert verdict.explanation == "no call that loaded the skill debugging was seen, but 2 tool call(s) couldn't be read"


def test_a_step_that_shows_its_tool_call_hides_nothing_even_after_an_empty_first_line():
    # the first step's call is seen, so its "tool-calls" ending is accounted for
    call = {"type": "tool_use", "part": {"type": "tool", "tool": "read", "state": {"status": "completed", "input": {"filePath": "a"}}}}
    events = stream([call, {"type": "step_finish", "part": {"reason": "tool-calls"}}])

    assert judge("skill_not_loaded", "debugging", Evidence(events=events, stderr="", exit_code=0)).outcome == "pass"


def test_a_stream_that_opens_on_a_step_ending_in_unseen_tool_calls_is_inconclusive():
    events = stream([{"type": "step_finish", "part": {"reason": "tool-calls"}}])

    verdict = judge("skill_not_loaded", "debugging", Evidence(events=events, stderr="", exit_code=0))

    assert verdict.explanation == "no call that loaded the skill debugging was seen, but 1 step(s) ended in tool calls the stream doesn't show"


def test_one_unreadable_call_doesnt_hide_a_load_that_was_read():
    events = lines("skill-folders-run")
    first = next(event for event in events if event["type"] == "tool_use")
    first["part"]["state"]["input"] = {"skill": "canary-kilo"}
    evidence = captured("skill-folders-run", events=stream(events))

    assert judge("skill_loaded", "canary-claude", evidence).outcome == "pass"
    assert judge("skill_not_loaded", "canary-claude", evidence).outcome == "fail"
    assert judge("skill_loaded", "canary-kilo", evidence).outcome == "inconclusive"
    assert judge("skill_not_loaded", "canary-kilo", evidence).outcome == "inconclusive"


@pytest.mark.parametrize("check, name", [
    ("skill_loaded", "debugging"), ("skill_not_loaded", "debugging"),
    ("subagent_delegated", "q7-helper"), ("subagent_not_delegated", "q7-helper"),
])
def test_a_step_that_ended_in_tool_calls_and_shows_none_might_hide_the_call(check, name):
    """skill-description.jsonl has such a step (docs/spike-findings.md, "Phase 5: observations for later tasks")."""
    verdict = judge(check, name, captured("skill-description"))

    assert verdict.outcome == "inconclusive"
    assert verdict.explanation.endswith(" 1 step(s) ended in tool calls the stream doesn't show")


def test_a_load_that_was_read_stands_whatever_a_step_hides():
    evidence = captured("skill-description")

    assert judge("skill_loaded", "release-notes", evidence).outcome == "pass"
    assert judge("skill_not_loaded", "release-notes", evidence).outcome == "fail"


def test_a_step_whose_only_tool_call_couldnt_be_read_is_counted_once_as_unreadable():
    verdict = judge("skill_not_loaded", "debugging", captured("skill-named", events=_changed("skill-named", _rename_tool)))

    assert "step(s)" not in verdict.explanation


@pytest.mark.parametrize("part", [None, "step-finish", {"type": "step-finish"}, {"reason": "stop"}])
def test_a_step_finish_that_doesnt_say_tool_calls_hides_nothing(part):
    events = [event for event in lines("bash-nonzero-exit")]
    events.append({"type": "step_start"})
    events.append({"type": "step_finish"} | ({} if part is None else {"part": part}))

    assert judge("skill_not_loaded", "debugging", captured("bash-nonzero-exit", events=stream(events))).outcome == "pass"


def test_each_step_is_judged_on_its_own_tool_calls():
    """A tool call in an earlier step doesn't cover a later step that shows none."""
    events = [*lines("bash-nonzero-exit"), {"type": "step_start"}, {"type": "step_finish", "part": {"reason": "tool-calls"}}]

    verdict = judge("skill_not_loaded", "debugging", captured("bash-nonzero-exit", events=stream(events)))

    assert verdict.outcome == "inconclusive"


# --- The score keeps what a check recorded ---------------------------------------------------


def test_what_a_check_recorded_survives_the_snapshot_rule():
    from pydantic import BaseModel, ConfigDict

    from whitney.checks import Registry, Verdict, check

    class NoParams(BaseModel):
        model_config = ConfigDict(extra="forbid")

    into = Registry()
    check("demo_watching", params=NoParams, judges="agent", labels=("a", "b", "c"), targets=("kilo",), needs=("snapshots",),
          into=into)(lambda evidence, params: Verdict("pass", "fine", details={"seen": ["x"]}))

    cut_short = FolderSnapshot(files={}, complete=False)  # over the snapshot's file cap, so a pass can't stand
    evidence = Evidence(exit_code=0, snapshots_before={"project": cut_short}, snapshots_after={"project": cut_short})

    verdict = into.checks()["demo_watching"].run(evidence, {})

    assert (verdict.outcome, verdict.details) == ("inconclusive", {"seen": ["x"]})


def test_what_a_check_recorded_survives_the_early_end_rule():
    verdict = judge("skill_loaded", "canary-kilo", captured("skill-folders-run", exit_code=1))

    assert verdict.outcome == "inconclusive"
    assert verdict.details == {"loaded": ["canary-kilo", "canary-kilocode", "canary-claude", "canary-global-xdg"]}


# --- Every verdict carries what was read ------------------------------------------------------


@pytest.mark.parametrize("check, key", [("skill_loaded", "loaded"), ("skill_not_loaded", "loaded")])
def test_an_inconclusive_verdict_still_lists_what_was_read(check, key):
    doubtful = captured("skill-named", events=(EVENTS / "skill-named.jsonl").read_text() + "not json\n")
    cut_short = captured("skill-named", exit_code=1)

    assert judge(check, "debugging", doubtful).details == {key: ["release-notes"]}
    assert judge(check, "debugging", cut_short).details == {key: ["release-notes"]}


def test_a_negative_check_that_passes_lists_what_was_read():
    assert judge("skill_not_loaded", "debugging", captured("skill-named")).details == {"loaded": ["release-notes"]}


def test_a_negative_check_on_a_stream_with_no_tool_call_lists_nothing_read():
    events = stream([{"type": "step_start"}])

    verdict = judge("skill_not_loaded", "debugging", Evidence(events=events, stderr="", exit_code=0))

    assert (verdict.outcome, verdict.details) == ("inconclusive", {"loaded": []})


@pytest.mark.parametrize("check", CHECKS)
def test_the_explanation_ends_by_saying_the_stream_held_no_known_event(check):
    verdict = judge(check, "release-notes", Evidence(events="", exit_code=0))

    assert verdict.explanation.endswith(", but the stream holds no event the parser knows")
