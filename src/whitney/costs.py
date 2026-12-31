"""What agent runs cost, from the figures the harness prints, an estimate for runs not made yet, and a cap on what a run costs.

Whitney keeps no price list: Kilo gives each step's cost and Claude Code gives
the session's, and both are in the log. A figure can be missing, so a total
that leaves something out is said to be a lower bound.
"""

import json
import math
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass
from uuid import uuid4

from inspect_ai import Task
from inspect_ai.solver import TaskState
from inspect_ai.util import EarlyStop

from whitney.agent import RUN_STORE_KEY
from whitney.lines import split_lines
from whitney.report_text import code

CACHING_GUIDE = "https://github.com/chrischant3/Whitney/blob/main/docs/prompt-caching.md"
WORKING_CACHE = 0.75  # of what a log's runs sent again, working routes gave 0.80 or more (docs/results/2026-12-24-shared-prompt-cache.md)
SUBSCRIPTION_TOKEN = "CLAUDE_CODE_OAUTH_TOKEN"
CAP_KEY = "cost_cap"  # in the metadata of each task of a run that has a cap: its amount, and an ID the run's tasks share
MOST_IN_A_RUN = 1e12  # of dollars or tokens; no harness prints more, and sums of such figures can stop being numbers
UNREADABLE = (ValueError, OverflowError, RecursionError)  # what reading a line that no harness prints can raise
UNPRICED_RUNS = 3  # once this many agent runs have finished and none recorded a cost, a cap can't be applied


@dataclass(frozen=True)
class RunCost:
    """One agent run's cost in US dollars, or None if it recorded none, and whether it used a Kilo subagent.

    `resent` is how many prompt tokens its requests repeated from the request
    before, and `cached` how many of those came from the provider's cache.
    An `unreadable` one printed what no harness does, so none of it is known.
    """

    usd: float | None
    subagent: bool
    resent: float = 0
    cached: float = 0
    unreadable: bool = False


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
            steps += _amount(_part(event).get("cost"))
        elif event.get("type") == "result":
            session = _amount(event.get("total_cost_usd")) or session
    return steps or session or None


def render_cost_markdown(logs: list) -> str:
    """The report's Cost section for these logs: the total, the average, what they leave out and how well prompts were cached.

    Empty if no run recorded a cost or sent a prompt twice.
    """
    runs = [run for log in logs for run in _runs(log)]
    priced = [run.usd for run in runs if run.usd is not None]
    caching = _caching(runs)
    if not priced:
        return f"## Cost\n\nNo run recorded a cost. {caching}\n" if caching else ""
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
    return f"## Cost\n\n{text}\n" + (f"\n{caching}\n" if caching else "")


def render_estimate(runs: int, logs: Iterable, *, target: str, model: str, log_dir: str) -> str:
    """What `runs` agent runs are likely to cost: the average of the earlier runs of this model on this target in `logs`.

    With no earlier run to go by there is no estimate, and the text says how to get one.
    """
    count = f"{runs} agent {'run' if runs == 1 else 'runs'}"
    matching = [run for log in logs if _ran(log) == (target, model) for run in _runs(log)]
    earlier = [run for run in matching if run.usd is not None]
    caching = _caching(matching, only_poor=True)
    advice = f" {caching} If you have fixed it since, estimate from a new --log-dir." if caching else ""
    if not earlier:
        return (
            f"{count}. No cost estimate: no earlier run of {model} on {target} in {log_dir} recorded a cost. "
            f"Make a small run first, with --limit 1 --epochs 1, then estimate again.{advice}"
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
    if missing:
        text += f" It may be low: {', and '.join(missing)}."
    return text + advice


class CostCap:
    """A cap on what the agent runs of one `whitney run` cost: once the finished ones reach it, no more start.

    It is each task's `early_stopping`, which Inspect asks before it starts a
    run. With `--max-samples auto`, whitney.pace asks it instead. It can count only what the harness reports, and only when a run
    ends, so the runs in progress when it is reached go over it. If none of
    the first UNPRICED_RUNS to finish recorded a cost it would never be
    reached, so it stops the run then too, and when a run's cost can't be read.
    """

    stopped = False

    def __init__(self, usd: float) -> None:
        self._usd = usd
        self._mark = {"usd": usd, "run": uuid4().hex}
        self._costs: list[float | None] = []

    def watch(self, task: Task) -> None:
        """Apply the cap to `task`, and mark it so that unmade_runs can tell from its log what wasn't run."""
        clean_up = task.cleanup

        async def count_and_clean_up(state: TaskState) -> None:  # Inspect calls this for a run that errored too
            self._count(state.store.get(RUN_STORE_KEY))
            await clean_up(state)

        task.cleanup, task.early_stopping = count_and_clean_up, self
        task.metadata[CAP_KEY] = self._mark

    def _count(self, run: dict | None) -> None:
        if run is None:  # it errored before its agent ran
            return
        cost = _run(run)
        self._costs.append(cost.usd)
        priced = _priced(self._costs)
        unpriced = not priced and len(self._costs) >= UNPRICED_RUNS
        if cost.unreadable or unpriced or math.fsum(priced) >= self._usd:
            self.stopped = True

    def has_room_beside(self, running: int) -> bool:
        """Whether the `running` runs in progress would end under the cap if each cost as much as the dearest so far, so that one more may start.

        Two may run before any cost is known. Once the cap has stopped the run there is room for all, since they are only skipped.
        """
        if self.stopped:
            return True
        priced = _priced(self._costs)
        if not priced:
            return running < 2
        return math.fsum(priced) + running * max(priced) < self._usd

    async def start_task(self, task: object, samples: list, epochs: int) -> str:
        return CAP_KEY

    async def schedule_sample(self, id: str | int, epoch: int) -> EarlyStop | None:
        return EarlyStop(id=id, epoch=epoch) if self.stopped else None

    async def complete_sample(self, id: str | int, epoch: int, scores: dict) -> None:
        """Nothing: Inspect doesn't call this for a run that errored, so watch counts them all."""

    async def complete_task(self) -> dict:
        return {}


def render_cap_markdown(logs: list) -> tuple[str, list[str]]:
    """The report's section on the agent runs a cost cap left unmade, and a gate problem for each `whitney run` it stopped.

    Returns ("", []) if there are none.
    """
    capped: dict[tuple[str, float], list] = {}
    for log in logs:
        if mark := (log.eval.metadata or {}).get(CAP_KEY):
            capped.setdefault((mark["run"], mark["usd"]), []).append(log)
    parts, problems = [], []
    for (_, usd), run_logs in capped.items():
        unmade = [(log.eval.metadata, missing) for log in run_logs if (missing := unmade_runs(log))]
        if unmade:
            why = _why_stopped(usd, [run for log in run_logs for run in _runs(log)])
            lines = [f"- {code(metadata['eval_file'])}, variant {code(metadata['variant'])}: {_listed(missing)}" for metadata, missing in unmade]
            parts.append("\n".join([f"{why} No more were started, so these weren't made and this run can't pass:", "", *lines, ""]))
            count = sum(missing.total() for _, missing in unmade)
            not_made = "run wasn't made" if count == 1 else "runs weren't made"
            problems.append(f"the cost cap (--max-cost-usd {usd:g}) stopped the run, so {count} agent {not_made}")
    return ("\n".join(["## Not run: the cost cap\n", *parts]) if parts else ""), problems


def unmade_runs(log: object) -> Counter:
    """Scenario ID -> how many of its runs a cost cap left unmade, by this log. Empty if something else cut the task short.

    They are the runs the log planned and doesn't hold. Inspect's own record
    of what it skipped isn't in the log of a task it scored no run of.
    """
    if CAP_KEY not in (log.eval.metadata or {}) or log.status not in ("success", "error") or log.error:
        return Counter()
    planned = Counter({id_: log.eval.config.epochs for id_ in log.eval.dataset.sample_ids})
    return planned - Counter(sample.id for sample in log.samples or [])


def _why_stopped(usd: float, runs: list[RunCost]) -> str:
    """Why a cap of `usd` stopped the run whose logs hold these agent runs."""
    costs = [run.usd for run in runs]
    spent = math.fsum(_priced(costs))
    if spent >= usd:
        return f"The agent runs made cost {_shown(spent)}, which reached the cap (`--max-cost-usd {usd:g}`)."
    if any(run.unreadable for run in runs):
        return f"An agent run's output has a line in it that can't be read, so what it cost isn't known and the cap (`--max-cost-usd {usd:g}`) couldn't be applied."
    if costs.count(None) >= UNPRICED_RUNS:
        return (
            f"None of the first {UNPRICED_RUNS} agent runs to finish recorded a cost, so the cap (`--max-cost-usd {usd:g}`) couldn't be "
            "applied: the runs failed or timed out, or the harness has no price for this model."
        )
    return f"The cap (`--max-cost-usd {usd:g}`) stopped this run. Some of its logs aren't here, so this report can't say what it had cost."


def _listed(unmade: Counter) -> str:
    return ", ".join(f"{code(id_)} ({count} {'run' if count == 1 else 'runs'})" for id_, count in unmade.items())


def _priced(costs: Iterable[float | None]) -> list[float]:
    return [usd for usd in costs if usd is not None]


def _runs(log: object) -> Iterator[RunCost]:
    for sample in log.samples or []:
        run = (getattr(sample, "store", None) or {}).get(RUN_STORE_KEY)
        yield _run(run if isinstance(run, dict) else {})


def run_cost_record(run: dict) -> dict:
    """What a run cost, for its record's `cost`, which _run reads (agent.redact_run)."""
    return asdict(_run(run))


def _run(run: dict) -> RunCost:
    """A run's cost by its record's `cost`, which one has only if its events don't say the same (agent.redact_run), or else by those."""
    cost, events = run.get("cost"), run.get("events")
    try:
        if isinstance(cost, dict):
            usd, resent, cached = (_amount(cost.get(name)) for name in ("usd", "resent", "cached"))
            return RunCost(usd or None, cost.get("subagent") is True, resent, cached, cost.get("unreadable") is True)
        events = events if isinstance(events, str) else ""
        return RunCost(run_cost(events), any(_ran_subagent(event) for event in _events(events)), *_sent_again(events))
    except UNREADABLE:
        return RunCost(None, False, unreadable=True)


def _sent_again(events: str) -> tuple[float, float]:
    """How many prompt tokens a Kilo run's requests repeated from the one before, and how many of those the cache gave.

    Each step sends the whole conversation again. The first repeats nothing,
    and one after Kilo has shortened the conversation repeats at most itself.
    """
    before = resent = cached = 0.0
    for event in _events(events):
        if event.get("type") == "step_finish":
            tokens = _dict(_part(event).get("tokens"))
            cache = _dict(tokens.get("cache"))
            read = _amount(cache.get("read"))
            prompt = _amount(tokens.get("input")) + read + _amount(cache.get("write"))
            again = min(before, prompt)
            before, resent, cached = prompt, resent + again, cached + min(read, again)
    return resent, cached


def _caching(runs: list[RunCost], *, only_poor: bool = False) -> str:
    """How much of what these runs sent again the provider's cache gave, and where to read up if that's little.

    Empty if they sent nothing twice, which says nothing about the route, or
    with only_poor if the cache works.
    """
    resent, cached = sum(run.resent for run in runs), sum(run.cached for run in runs)
    if not resent or (only_poor and cached / resent >= WORKING_CACHE):
        return ""
    text = (
        f"Each step of a run sends the whole conversation again: {int(100 * cached / resent)}% of what these runs sent again came from the provider's "
        "prompt cache. That cache reuses the reading of a prompt, not an answer, so it changes the price."
    )
    if cached / resent < WORKING_CACHE:
        text += f" A route that caches prompts well gives nearly all of it, at a small part of the price. How to fix it: {CACHING_GUIDE}"
    return text


def _ran_subagent(event: dict) -> bool:
    """Whether `event` is a Kilo subagent that ran, so has a cost Kilo doesn't give.

    One the permissions refused has the status `error` and cost nothing. One
    cut off part way has that status too, but is marked as interrupted, and one
    that ended in an error of its own has the `sessionId` of what it started.
    """
    part = _part(event)
    state = _dict(part.get("state"))
    metadata = _dict(state.get("metadata"))
    ran = state.get("status") == "completed" or metadata.get("interrupted") is True or "sessionId" in metadata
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
    for line in split_lines(events):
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


def _amount(value: object) -> float:
    """`value` as a number of dollars or tokens, or 0 for anything that isn't a positive, finite number. bool is an int, and isn't a price.

    Raises:
        OverflowError: it is more than MOST_IN_A_RUN.
    """
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 < value < math.inf:
        return 0.0
    if value > MOST_IN_A_RUN:
        raise OverflowError("more than an agent run can cost or read")
    return float(value)


def _about(usd: float) -> str:
    return f"about {_shown(usd)}" if usd >= 0.01 else _shown(usd)


def _shown(usd: float) -> str:
    return f"${usd:.2f}" if usd >= 0.01 else "less than $0.01"
