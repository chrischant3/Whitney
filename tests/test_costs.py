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


@pytest.mark.parametrize("text", [
    "", "not json", "[1]", stream({"type": "text"}), stream({"type": "step_finish"}), stream({"type": "step_finish", "part": 3}),
    stream(step(None)), stream(step("0.1")), stream(step(True)), stream(step(-1)), stream(result(float("nan"))),
    stream(step(0)), stream(result(0)),
], ids=repr)
def test_a_run_with_no_usable_figure_has_no_cost(text):
    assert run_cost(text) is None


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
