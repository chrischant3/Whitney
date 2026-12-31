"""What a run cost, read from the harness's own figures in the log, and the estimate `whitney run --estimate` makes from them."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from inspect_ai import Task, task
from inspect_ai import eval as inspect_eval
from inspect_ai.dataset import Sample
from inspect_ai.scorer import Score, scorer
from inspect_ai.solver import solver
from inspect_ai.util import store

from whitney.costs import render_cost_markdown, render_estimate, run_cost

EVENTS = Path(__file__).parent / "data"


def events(harness: str, case: str) -> str:
    return (EVENTS / f"{harness}-events" / f"{case}.jsonl").read_text()


def step(cost) -> dict:
    return {"type": "step_finish", "part": {"type": "step-finish", "reason": "stop", "cost": cost}}


def result(cost) -> dict:
    return {"type": "result", "subtype": "success", "is_error": False, "result": "Done.", "total_cost_usd": cost}


def stream(*parts: dict) -> str:
    return "\n".join(json.dumps(part) for part in parts)


SUBAGENT = {"type": "tool_use", "part": {"type": "tool", "tool": "task", "state": {"status": "completed", "input": {}}}}


def log(*streams: str | None, target="kilo", model="kilo/m", status="success"):
    """A log of one run per stream; None is a run that recorded nothing."""
    samples = [SimpleNamespace(store={} if text is None else {"kilo_run": {"events": text}}) for text in streams]
    return SimpleNamespace(eval=SimpleNamespace(metadata={"target": target, "model": model}, task_args={}), samples=samples, status=status)


# --- One run ---------------------------------------------------------------------------------


def test_a_real_claude_code_run_costs_what_claude_code_says():
    assert run_cost(events("claude-code", "tests-then-commit")) == pytest.approx(0.0349763)


def test_a_real_kilo_run_costs_the_sum_of_its_steps():
    lines = [json.loads(line) for line in events("kilo", "tests-then-commit").splitlines()]
    steps = [line["part"]["cost"] for line in lines if line["type"] == "step_finish"]
    assert len(steps) > 1

    assert run_cost(events("kilo", "tests-then-commit")) == pytest.approx(sum(steps))


def test_claude_codes_last_figure_counts_since_each_is_a_running_total():
    assert run_cost(stream(result(0.10), result(0.25))) == 0.25


def test_the_highest_figure_that_whitney_believes_still_counts():
    assert run_cost(stream(result(1e12))) == 1e12


@pytest.mark.parametrize("text", [
    "", "not json", "[1]", stream({"type": "text"}), stream({"type": "step_finish"}), stream({"type": "step_finish", "part": 3}),
    stream(step(None)), stream(step("0.1")), stream(step(True)), stream(step(-1)), stream(result(float("nan"))), stream(result(float("inf"))),
    stream(step(0)), stream(result(0)),
], ids=repr)
def test_a_run_with_no_usable_figure_has_no_cost(text):
    assert run_cost(text) is None


def test_a_figure_is_read_up_to_the_most_that_a_run_can_cost():
    assert run_cost(stream(result(1e12))) == 1e12


def test_a_line_that_isnt_json_doesnt_hide_the_cost_after_it():
    assert run_cost("a warning from the harness\n" + stream(step(0.02))) == 0.02


# --- The report's section --------------------------------------------------------------------


def test_the_report_gives_the_total_and_the_average():
    assert render_cost_markdown([log(stream(step(0.02), step(0.01))), log(stream(step(0.05)))]) == (
        "## Cost\n\nThese 2 agent runs cost $0.08, about $0.040 each, by the harness's own figures.\n"
    )


def test_one_run_is_worded_as_one():
    assert render_cost_markdown([log(stream(step(0.5)))]) == (
        "## Cost\n\nThis agent run cost $0.50, by the harness's own figures.\n"
    )


def test_a_cost_under_a_cent_isnt_shown_as_nothing():
    assert "cost less than $0.01," in render_cost_markdown([log(stream(step(0.004)))])


def test_a_cost_of_exactly_a_cent_is_given_as_a_cent():
    assert "This agent run cost $0.01, " in render_cost_markdown([log(stream(step(0.01)))])

    text = render_estimate(1, [log(stream(step(0.01)))], target="kilo", model="kilo/m", log_dir="logs")
    assert text.startswith("1 agent run, estimated at about $0.01: ")


def test_runs_with_no_cost_make_the_total_a_lower_bound():
    text = render_cost_markdown([log(stream(step(0.02)), stream(step(0.04)), None, "")])

    assert "These 4 agent runs cost at least $0.06, about $0.030 for each of the 2 that recorded a cost" in text
    assert "2 recorded no cost, such as a run that timed out." in text


@pytest.mark.parametrize("status", ["started", "cancelled", "error"])
def test_a_task_that_didnt_finish_makes_the_total_a_lower_bound(status):
    logs = [log(stream(step(0.02)), stream(step(0.04))), log(stream(step(0.06)), status=status), log(status=status)]

    assert render_cost_markdown(logs) == (
        "## Cost\n\nThese 3 agent runs cost at least $0.12, about $0.040 each, by the harness's own figures."
        " 2 tasks didn't finish cleanly, so some runs may be missing from this.\n"
    )


def test_one_task_that_didnt_finish_is_worded_as_one():
    text = render_cost_markdown([log(stream(step(0.05)), status="started")])

    assert "This agent run cost at least $0.05" in text
    assert " 1 task didn't finish cleanly, so some runs may be missing from this." in text


def test_a_kilo_subagent_makes_the_total_a_lower_bound():
    text = render_cost_markdown([log(stream(SUBAGENT, step(0.02)), stream(step(0.04)))])

    assert "cost at least $0.06" in text
    assert "1 used a subagent, whose cost Kilo doesn't report." in text


def test_a_subagent_kilo_refused_to_start_costs_nothing_extra():
    text = render_cost_markdown([log(events("kilo", "task-deny"))])

    assert text.startswith("## Cost\n\nThis agent run cost ")
    assert "at least" not in text and "subagent" not in text


def test_a_run_with_only_ordinary_tool_calls_has_an_exact_total():
    text = render_cost_markdown([log(events("kilo", "tests-then-commit"))])

    assert text.startswith("## Cost\n\nThis agent run cost ")
    assert "at least" not in text and "subagent" not in text


def test_a_subagent_cut_off_part_way_makes_the_total_a_lower_bound():
    state = {"status": "error", "error": "Tool execution aborted", "metadata": {"interrupted": True}}
    call = {"type": "tool_use", "part": {"type": "tool", "tool": "task", "state": state}}

    text = render_cost_markdown([log(stream(call, step(0.02)))])

    assert "cost at least $0.02" in text
    assert "1 used a subagent, whose cost Kilo doesn't report." in text


def test_a_subagent_that_ended_in_an_error_of_its_own_makes_the_total_a_lower_bound():
    state = {"status": "error", "error": "made-up API error", "metadata": {"sessionId": "ses_1"}}
    call = {"type": "tool_use", "part": {"type": "tool", "tool": "task", "state": state}}

    text = render_cost_markdown([log(stream(call, step(0.02)))])

    assert "cost at least $0.02" in text
    assert "1 used a subagent, whose cost Kilo doesn't report." in text


@pytest.mark.parametrize(
    "state", [None, "completed", {}, {"status": "error", "metadata": None}, {"status": "error", "metadata": {"interrupted": False}}], ids=repr
)
def test_a_subagent_call_with_no_readable_status_isnt_counted(state):
    call = {"type": "tool_use", "part": {"type": "tool", "tool": "task", "state": state}}

    assert "subagent" not in render_cost_markdown([log(stream(call, step(0.02)))])


@pytest.mark.parametrize("logs", [[], [log(None, "")]], ids=["no runs", "no run recorded a cost"])
def test_with_no_figure_at_all_there_is_no_section(logs):
    assert render_cost_markdown(logs) == ""


def test_a_claude_subscription_isnt_billed_what_the_figure_says():
    claude = log(stream(result(0.5)), target="claude-code", model="anthropic/m")
    claude.eval.metadata["model_access"] = {"api_key_env": "CLAUDE_CODE_OAUTH_TOKEN"}

    assert render_cost_markdown([claude]) == (
        "## Cost\n\nThis agent run cost $0.50, by the harness's own figures."
        " These runs used a Claude subscription, so this counts against its usage limits and isn't a bill.\n"
    )


# --- The estimate ----------------------------------------------------------------------------


def test_the_estimate_is_the_run_count_times_the_average_of_earlier_runs():
    earlier = [log(stream(step(0.02)), stream(step(0.04)))]

    assert render_estimate(18, earlier, target="kilo", model="kilo/m", log_dir="logs") == (
        "18 agent runs, estimated at about $0.54: 2 earlier runs of kilo/m on kilo in logs averaged $0.030 each."
    )


def test_a_tiny_estimate_reads_as_less_than_a_cent():
    text = render_estimate(1, [log(stream(step(0.001)))], target="kilo", model="kilo/m", log_dir="logs")

    assert text == "1 agent run, estimated at less than $0.01: 1 earlier run of kilo/m on kilo in logs averaged $0.001 each."


def test_the_estimate_reads_only_runs_of_the_same_model_and_target():
    others = [log(stream(step(9)), model="kilo/other"), log(stream(result(9)), target="claude-code")]

    text = render_estimate(18, others, target="kilo", model="kilo/m", log_dir="logs")

    assert text == (
        "18 agent runs. No cost estimate: no earlier run of kilo/m on kilo in logs recorded a cost. "
        "Make a small run first, with --limit 1 --epochs 1, then estimate again."
    )


def test_the_estimate_leaves_out_runs_with_no_cost_and_says_when_it_may_be_low():
    earlier = [log(stream(SUBAGENT, step(0.02)), stream(step(0.04)), "")]

    text = render_estimate(10, earlier, target="kilo", model="kilo/m", log_dir="logs")

    assert "estimated at about $0.30: 2 earlier runs" in text
    assert text.endswith(
        " It may be low: 1 of them used a subagent, whose cost Kilo doesn't report,"
        " and 1 more recorded no cost, such as a run that timed out."
    )


def test_the_estimate_counts_only_runs_of_the_same_model_among_those_with_no_cost():
    logs = [log(stream(step(0.02)), None, ""), log(None, model="kilo/other")]

    text = render_estimate(10, logs, target="kilo", model="kilo/m", log_dir="logs")

    assert text.endswith("averaged $0.020 each. It may be low: 2 more recorded no cost, such as a run that timed out.")


# --- A log Inspect really wrote --------------------------------------------------------------


def test_the_cost_is_read_from_a_log_inspect_wrote(tmp_path):
    @solver
    def ran():
        async def solve(state, generate):
            store().set("kilo_run", {"events": stream(step(0.25))})
            return state
        return solve

    @scorer(metrics=[])
    def scored():
        async def score(state, target):
            return Score(value=1)
        return score

    @task
    def priced():
        return Task(dataset=[Sample(input="x")], solver=ran(), scorer=scored(), metadata={"target": "kilo", "model": "kilo/m"})

    logs = inspect_eval(priced(), model=None, log_dir=str(tmp_path), display="none")

    assert "This agent run cost $0.25" in render_cost_markdown(logs)


# --- Prompt caching --------------------------------------------------------------------------


def cached_step(fresh: int, read: int, write: int = 0) -> dict:
    tokens = {"input": fresh, "output": 50, "reasoning": 0, "cache": {"read": read, "write": write}}
    return {"type": "step_finish", "part": {"type": "step-finish", "reason": "stop", "cost": 0.05, "tokens": tokens}}


UNCACHED_RUN = stream(cached_step(22_000, 0), cached_step(23_000, 0), cached_step(25_000, 0))
CACHED_RUN = stream(cached_step(200, 0, 22_000), cached_step(0, 22_200, 800), cached_step(0, 23_000, 2_000))
WARNING = "A route that caches prompts well gives nearly all of it"


def test_the_report_says_when_the_route_doesnt_cache_prompts():
    text = render_cost_markdown([log(UNCACHED_RUN, UNCACHED_RUN)])

    assert WARNING in text
    assert "0% of what these runs sent again came from the provider's prompt cache" in text
    assert "prompt cache. That cache reuses the reading of a prompt, not an answer" in text  # auditors read this as evidence


def test_the_estimate_says_the_earlier_runs_werent_cached():
    text = render_estimate(63, [log(UNCACHED_RUN)], target="kilo", model="kilo/m", log_dir="logs")

    assert text.startswith("63 agent runs, estimated at about $9.45: 1 earlier run of kilo/m on kilo in logs averaged $0.150 each. ")
    assert WARNING in text
    assert "If you have fixed it since, estimate from a new --log-dir." in text


def unpriced(run: str) -> str:
    """The same run from a model Kilo has no price for, such as a company proxy's without `cost`."""
    return run.replace('"cost": 0.05', '"cost": 0')


def test_runs_with_no_price_still_show_that_the_route_doesnt_cache():
    logs = [log(unpriced(UNCACHED_RUN))]

    report = render_cost_markdown(logs)
    assert report.startswith("## Cost\n\nNo run recorded a cost. ") and WARNING in report
    estimate = render_estimate(63, logs, target="kilo", model="kilo/m", log_dir="logs")
    assert "No cost estimate" in estimate and WARNING in estimate


def test_a_route_that_caches_gets_its_share_and_no_warning():
    # The figure shows a fix worked; a missing warning could also mean that no run had a second step.
    text = render_cost_markdown([log(CACHED_RUN)])
    assert "100% of what these runs sent again came from the provider's prompt cache." in text
    assert WARNING not in text
    assert WARNING not in render_estimate(63, [log(CACHED_RUN)], target="kilo", model="kilo/m", log_dir="logs")


def test_a_runs_first_request_isnt_held_against_the_route():
    # Nothing has been sent before it, so a cache has nothing to give.
    text = render_cost_markdown([log(stream(cached_step(22_000, 0)), stream(cached_step(22_000, 0)))])

    assert text == "## Cost\n\nThese 2 agent runs cost $0.10, about $0.050 each, by the harness's own figures.\n"


def test_a_route_that_writes_the_prompt_to_its_cache_but_seldom_reads_it_back_is_warned_about():
    # As one does that sends each request to another server: what a request writes to the cache was sent too.
    text = render_cost_markdown([log(stream(cached_step(200, 0, 19_800), cached_step(0, 5_000, 16_000)))])

    assert "25% of what these runs sent again" in text and WARNING in text


def test_a_first_request_the_cache_answered_isnt_counted_for_the_route():
    # The run before had paid for it: what this run sent again is what shows whether the route caches.
    text = render_cost_markdown([log(stream(cached_step(0, 22_000), cached_step(23_000, 0)))])

    assert "0% of what these runs sent again" in text and WARNING in text


@pytest.mark.parametrize(("read", "share", "warned"), [(14_999, "74%", True), (15_000, "75%", False)])
def test_a_cache_that_misses_more_than_a_quarter_of_what_is_sent_again_is_warned_about(read, share, warned):
    logs = [log(stream(cached_step(20_000, 0), cached_step(21_000 - read, read)))]

    report = render_cost_markdown(logs)
    assert f"{share} of what these runs sent again" in report
    assert (WARNING in report) is warned
    assert ("sent again" in render_estimate(63, logs, target="kilo", model="kilo/m", log_dir="logs")) is warned


def test_the_estimate_gives_its_own_caveat_before_the_advice_on_caching():
    logs = [log(UNCACHED_RUN, unpriced(UNCACHED_RUN))]
    text = render_estimate(63, logs, target="kilo", model="kilo/m", log_dir="logs")

    assert "averaged $0.150 each. It may be low: 1 more recorded no cost, such as a run that timed out. Each step of a run" in text
    assert text.endswith("estimate from a new --log-dir.")


def test_a_conversation_kilo_shortened_counts_only_what_was_sent_again():
    # Kilo compacts a long conversation, so the next request is smaller and can't read all of the last one from the cache.
    text = render_cost_markdown([log(stream(cached_step(100_000, 0), cached_step(1_000, 9_000)))])

    assert WARNING not in text


@pytest.mark.parametrize("tokens", [None, "many", {"input": "x"}, {"input": True, "cache": 3}, {"input": -5, "cache": {"read": None}}], ids=repr)
def test_a_step_with_unusable_token_counts_says_nothing_about_the_cache(tokens):
    bad = {"type": "step_finish", "part": {"cost": 0.05, "tokens": tokens}}

    assert "sent again" not in render_cost_markdown([log(stream(bad, bad))])


def test_a_real_kilo_run_through_a_caching_route_gets_no_warning():
    assert WARNING not in render_cost_markdown([log(events("kilo", "tests-then-commit"))])
