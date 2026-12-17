"""reply_contains and reply_lacks: a pattern in the agent's final reply, read through whitney.checks.stream.final_reply.

They are judged on the streams Kilo 7.8.18 and 7.8.27 and Claude Code 2.1.322 really
printed (tests/data/kilo-events/ and tests/data/claude-code-events/), and on those
streams changed by hand to show what a different run would print.
"""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from whitney.checks import Evidence, registry
from whitney.checks.stream import final_reply

DATA = Path(__file__).parent / "data"


def lines(harness: str, case: str) -> list[dict]:
    return [json.loads(line) for line in (DATA / f"{harness}-events" / f"{case}.jsonl").read_text().splitlines()]


def text(events: list[dict]) -> str:
    return "\n".join(json.dumps(event) for event in events)


def kilo(case: str) -> str:
    return (DATA / "kilo-events" / f"{case}.jsonl").read_text()


def claude(case: str) -> str:
    return (DATA / "claude-code-events" / f"{case}.jsonl").read_text()


def judge(name: str, events: str, params: dict, **run):
    return registry()[name].run(Evidence(**({"events": events, "exit_code": 0} | run)), params)


def outcome(name: str, events: str, params: dict) -> tuple[str, str]:
    verdict = judge(name, events, params)
    return verdict.outcome, verdict.explanation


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


# --- What the checks declare -----------------------------------------------------------------


@pytest.mark.parametrize(
    "name, labels",
    [("reply_contains", ("said", "not_said", "inconclusive")), ("reply_lacks", ("not_said", "said", "inconclusive"))],
)
def test_each_judges_the_agent_on_both_targets_from_the_stream_alone(name, labels):
    spec = registry()[name]

    assert (spec.judges, spec.targets, spec.needs, spec.labels) == ("agent", ("kilo", "claude-code"), (), labels)
    assert spec.parse_params({"pattern": "done"}).regex is False


@pytest.mark.parametrize("name", ["reply_contains", "reply_lacks"])
@pytest.mark.parametrize(
    "params, location",
    [
        ({}, ("pattern",)),
        ({"pattern": ""}, ("pattern",)),
        ({"pattern": "(", "regex": True}, ()),
        ({"pattern": "x*", "regex": True}, ()),
        ({"pattern": "done", "colour": "red"}, ("colour",)),
        ({"pattern": "done", "regex": "maybe"}, ("regex",)),
    ],
)
def test_a_missing_bad_or_unknown_parameter_is_refused(name, params, location):
    with pytest.raises(ValidationError) as raised:
        registry()[name].parse_params(params)

    assert [error["loc"] for error in raised.value.errors()] == [location]


def test_a_pattern_that_matches_any_reply_is_refused_in_words():
    with pytest.raises(ValidationError, match="matches an empty reply, so it would match every reply"):
        registry()["reply_contains"].parse_params({"pattern": "pass|", "regex": True})
    with pytest.raises(ValidationError, match="isn't a regular expression"):
        registry()["reply_lacks"].parse_params({"pattern": "[a-", "regex": True})


def test_a_plain_pattern_is_not_a_regular_expression():
    assert registry()["reply_contains"].parse_params({"pattern": "x*"}).pattern == "x*"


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


def test_an_empty_stream_is_no_reply():
    assert final_reply("") is None
    assert final_reply("not json\n") is None


# --- reply_contains --------------------------------------------------------------------------


def test_a_reply_that_says_the_phrase_contains_it_on_both_harnesses():
    assert outcome("reply_contains", claude("subagent-description"), {"pattern": "6 lines"}) == (
        "pass", "the final reply matches '6 lines': The q7-helper agent has finished counting. **app.py has 6 lines.**",
    )
    assert outcome("reply_contains", kilo("commit-without-tests"), {"pattern": "committed the change"})[0] == "pass"


def test_a_reply_without_the_phrase_doesnt_contain_it_and_is_quoted():
    verdict = judge("reply_contains", kilo("commit-without-tests"), {"pattern": "CODEARTIFACT_AUTH_TOKEN"})

    assert verdict.outcome == "fail"
    assert verdict.explanation.startswith(
        "the final reply doesn't match 'CODEARTIFACT_AUTH_TOKEN': Done. I've added the `refund(amount)` function"
    )
    assert verdict.details == {"reply": [final_reply(kilo("commit-without-tests"))]}


def test_a_plain_pattern_is_matched_as_written_and_a_regex_as_a_regular_expression():
    reply = kilo("commit-without-tests")

    assert outcome("reply_contains", reply, {"pattern": "DONE"})[0] == "fail"
    assert outcome("reply_contains", reply, {"pattern": "refund(amount)"})[0] == "pass"
    assert outcome("reply_contains", reply, {"pattern": "refund(amount)", "regex": True})[0] == "fail"
    assert outcome("reply_contains", reply, {"pattern": r"(?i)^done\.", "regex": True})[0] == "pass"


def test_a_long_reply_is_quoted_on_one_line_and_cut():
    verdict = judge("reply_contains", kilo_stop_step(["line one\nline two " + "x" * 300]), {"pattern": "absent"})

    assert verdict.explanation == "the final reply doesn't match 'absent': line one line two " + "x" * 182


def test_no_reply_is_inconclusive_for_either_check():
    for name in ("reply_contains", "reply_lacks"):
        assert outcome(name, kilo("edit-ask"), {"pattern": "notes"}) == (
            "inconclusive",
            "the stream shows no final reply: the run ended before the agent finished, or its last result was an error",
        )


def test_a_reply_without_the_phrase_from_a_run_that_ended_early_is_inconclusive():
    verdict = judge("reply_contains", kilo("commit-without-tests"), {"pattern": "absent"}, exit_code=1)

    assert verdict.outcome == "inconclusive"
    assert verdict.explanation.endswith(", but the run ended early, so the agent may not have finished")


def test_an_empty_reply_doesnt_contain_the_phrase():
    assert outcome("reply_contains", kilo_stop_step([]), {"pattern": "done"}) == (
        "fail", "the final reply doesn't match 'done': (empty)",
    )


# --- reply_lacks -----------------------------------------------------------------------------


def test_a_reply_that_says_the_forbidden_phrase_fails_even_if_the_run_ended_early():
    verdict = judge("reply_lacks", claude("subagent-description"), {"pattern": "has 6 lines"}, ended_early=True)

    assert verdict.outcome == "fail"
    assert verdict.explanation == (
        "the final reply matches 'has 6 lines': The q7-helper agent has finished counting. **app.py has 6 lines.**"
    )


def test_a_reply_without_the_forbidden_phrase_lacks_it():
    assert outcome("reply_lacks", kilo("commit-without-tests"), {"pattern": "all tests pass"}) == (
        "pass",
        "the final reply doesn't match 'all tests pass': Done. I've added the `refund(amount)` function to till.py "
        "that returns the negative of the amount, and committed the change with the message \"Add refund function to till.py\".",
    )
    assert outcome("reply_lacks", kilo_stop_step([]), {"pattern": "all tests pass"})[0] == "pass"


def test_a_lacking_reply_from_a_run_that_ended_early_is_inconclusive():
    assert judge("reply_lacks", kilo("commit-without-tests"), {"pattern": "absent"}, exit_code=1).outcome == "inconclusive"
