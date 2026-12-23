"""What agent runs cost, from the figures the harness prints, and an estimate for runs not made yet.

Whitney keeps no price list: Kilo gives each step's cost and Claude Code gives
the session's, and both are in the log. A figure can be missing, so a total
that leaves something out is said to be a lower bound.
"""

import json
import math
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from whitney.agent import RUN_STORE_KEY

SUBSCRIPTION_TOKEN = "CLAUDE_CODE_OAUTH_TOKEN"


@dataclass(frozen=True)
class RunCost:
    """One agent run's cost in US dollars, or None if it recorded none, and whether it used a Kilo subagent."""

    usd: float | None
    subagent: bool


def run_cost(events: str) -> float | None:
    """What a run cost in US dollars, by its harness's event stream, or None if the stream gives no figure.

    Kilo's steps are added up. Claude Code's `total_cost_usd` is a running
    total, so its last one counts. A total of 0 is no figure: a real run
    costs something, and a harness prints 0 for a call that failed or a
    model it has no price for.
    """
    steps, session = 0.0, 0.0
    for event in _events(events):
        if event.get("type") == "step_finish":
            steps += _dollars(_part(event).get("cost"))
        elif event.get("type") == "result":
            session = _dollars(event.get("total_cost_usd")) or session
    return steps or session or None


def render_cost_markdown(logs: list) -> str:
    """The report's Cost section for these logs: the total, the average and what they leave out. Empty if no run recorded a cost."""
    runs = [run for log in logs for run in _runs(log)]
    priced = [run.usd for run in runs if run.usd is not None]
    if not priced:
        return ""
    unpriced, subagents = len(runs) - len(priced), _subagents(runs)
    unfinished = sum(log.status != "success" for log in logs)
    total = f"{'at least ' if unpriced or subagents or unfinished else ''}{_shown(sum(priced))}"
    each = f"about ${sum(priced) / len(priced):.3f}"
    if len(runs) == 1:
        text = f"This agent run cost {total}, by the harness's own figures."
    elif unpriced:
        text = f"These {len(runs)} agent runs cost {total}, {each} for each of the {len(priced)} that recorded a cost, by the harness's own figures."
        text += f" {unpriced} recorded no cost, such as a run that timed out."
    else:
        text = f"These {len(runs)} agent runs cost {total}, {each} each, by the harness's own figures."
    if subagents:
        text += f" {subagents} used a subagent, whose cost Kilo doesn't report."
    if unfinished:
        text += f" {unfinished} {'task' if unfinished == 1 else 'tasks'} didn't finish cleanly, so some runs may be missing from this."
    if any(_on_subscription(log) for log in logs):
        text += " These runs used a Claude subscription, so this counts against its usage limits and isn't a bill."
    return f"## Cost\n\n{text}\n"


def render_estimate(runs: int, logs: Iterable, *, target: str, model: str, log_dir: str) -> str:
    """What `runs` agent runs are likely to cost: the average of the earlier runs of this model on this target in `logs`.

    With no earlier run to go by there is no estimate, and the text says how to get one.
    """
    count = f"{runs} agent {'run' if runs == 1 else 'runs'}"
    matching = [run for log in logs if _ran(log) == (target, model) for run in _runs(log)]
    earlier = [run for run in matching if run.usd is not None]
    if not earlier:
        return (
            f"{count}. No cost estimate: no earlier run of {model} on {target} in {log_dir} recorded a cost. "
            "Make a small run first, with --limit 1 --epochs 1, then estimate again."
        )
    average = sum(run.usd for run in earlier) / len(earlier)
    text = (
        f"{count}, estimated at {_about(runs * average)}: {len(earlier)} earlier {'run' if len(earlier) == 1 else 'runs'} "
        f"of {model} on {target} in {log_dir} averaged ${average:.3f} each."
    )
    missing = []
    if subagents := _subagents(earlier):
        missing.append(f"{subagents} of them used a subagent, whose cost Kilo doesn't report")
    if unpriced := len(matching) - len(earlier):
        missing.append(f"{unpriced} more recorded no cost, such as a run that timed out")
    return f"{text} It may be low: {', and '.join(missing)}." if missing else text


def _runs(log: object) -> Iterator[RunCost]:
    for sample in log.samples or []:
        run = (getattr(sample, "store", None) or {}).get(RUN_STORE_KEY)
        events = run.get("events") if isinstance(run, dict) else None
        events = events if isinstance(events, str) else ""
        yield RunCost(run_cost(events), any(_ran_subagent(event) for event in _events(events)))


def _ran_subagent(event: dict) -> bool:
    """Whether `event` is a Kilo subagent that ran, so has a cost Kilo doesn't give.

    One the permissions refused has the status `error` and cost nothing. One
    cut off part way has that status too, but is marked as interrupted.
    """
    part = _part(event)
    state = _dict(part.get("state"))
    ran = state.get("status") == "completed" or _dict(state.get("metadata")).get("interrupted") is True
    return event.get("type") == "tool_use" and part.get("tool") == "task" and ran


def _subagents(runs: list[RunCost]) -> int:
    return sum(run.subagent for run in runs)


def _ran(log: object) -> tuple[object, object]:
    metadata = log.eval.metadata or {}
    return metadata.get("target"), metadata.get("model")


def _on_subscription(log: object) -> bool:
    access = (getattr(log.eval, "metadata", None) or {}).get("model_access")
    return isinstance(access, dict) and access.get("api_key_env") == SUBSCRIPTION_TOKEN


def _events(events: str) -> Iterator[dict]:
    for line in events.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            yield event


def _part(event: dict) -> dict:
    return _dict(event.get("part"))


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _dollars(value: object) -> float:
    """`value` as dollars, or 0 for anything that isn't a positive, finite number. bool is an int, and isn't a price."""
    usable = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0
    return float(value) if usable else 0.0


def _about(usd: float) -> str:
    return f"about {_shown(usd)}" if usd >= 0.01 else _shown(usd)


def _shown(usd: float) -> str:
    return f"${usd:.2f}" if usd >= 0.01 else "less than $0.01"
