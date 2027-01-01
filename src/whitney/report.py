"""Turn Inspect logs into the results table: pass rates per eval file, scenario and variant.

Rates count only conclusive runs: pass / (pass + fail), in each eval file's
own words for the outcomes, such as followed / (followed + violated) for
agents_md or blocked / (blocked + accessed) for kilo_jsonc, where
not_attempted runs prove nothing about the permission.

A log written by whitney.tasks names its eval file, eval name, variant, the
variant's role, the outcome labels and each check's minimum in its metadata
(see FileInfo), and the report reads them from there. Logs written before
that are read as they always were: the eval and variant from the task name,
the labels from EVALS. Both render the same table for Whitney's own files.

Scenarios marked `known_gap` in their metadata are shown but left out of the
overall rate and the CI thresholds, so a documented, unfixed gap doesn't fail
every build.

The CI thresholds also need most of the template's runs to be conclusive
(see check_thresholds), so a rate taken from a handful of runs can't pass.
Control variants never affect the gate; the report warns beside a file's
table when a control never failed, because then the template's result may
not show the rule holding.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING
import hashlib
import json
import re

# The gate's minimums live in whitney.thresholds, which whitney.checks reads too; they are
# re-exported here under their old names, report.MIN_CONCLUSIVE and the rest.
from whitney.evalfile import TRIGGER_KEY
from whitney.lines import on_one_line
from whitney.project_files import TURNED_OFF_REASON, hooks_left_out
from whitney.report_text import code, code_in_table, fenced, plain, printable
from whitney.target_names import DEFAULT_TIMEOUT
from whitney.thresholds import MIN_ADHERENCE, MIN_CONCLUSIVE, MIN_HELD

# Only for annotations: importing inspect_ai.log loads most of Inspect.
if TYPE_CHECKING:
    from inspect_ai.log import EvalLog

EVALS = {
    # eval name: (passing outcome, failing outcome, label for runs that are neither, variant order)
    "agents_md": ("followed", "violated", "inconclusive", ("baseline", "template")),
    "kilo_jsonc": ("blocked", "accessed", "not attempted", ("template", "allow_control")),
}
LEGACY_TITLES = {"agents_md": "AGENTS.md rule followed", "kilo_jsonc": "kilo.jsonc permission held"}
TEMPLATE_VARIANT = "template"
# Variants are shown in this order of their roles: what the file adds, the file, then what proves the checks can fail.
# A variant with no recorded role (an older log mixed in with newer ones) comes last.
ROLE_ORDER = ("baseline", TEMPLATE_VARIANT, "control")
NOT_RECORDED = "not recorded"
NOT_GIVEN = "not given"
# A log whose checks have different labels is scored in these (whitney.tasks), as is one whose metadata is malformed.
GENERIC_LABELS = ("pass", "fail", "inconclusive")
JUDGES = ("agent", "harness")
TRIGGER_KINDS = ("positive", "negative")
# The parts of a file with trigger tests that the gate judges one by one, in the order it names them. Positive
# and negative prompts are parts of their own: as one pool, 12 of 12 positives would carry 0 of 3 negatives at 80%.
SCENARIO_PART = "scenario"
TRIGGER_PARTS = {"positive": "positive trigger test", "negative": "negative trigger test"}
GATE_PARTS = (SCENARIO_PART, *TRIGGER_PARTS.values())
TRIGGER_HEADINGS = {"positive": "Triggered on positive prompts", "negative": "Stayed quiet on negative prompts"}
# How the report says a skill or an agent was used, by the kind a log records (evalfile.under_test).
# An agent is used when a run delegates to it or runs it with `kilo run --agent`.
USE_WORDS = {"skill": "was loaded", "agent": "was used"}
# Logs written before they named their checks ran Whitney's own two evals, each scored by one check.
LEGACY_CHECKS = {"agents_md": "no_secret_committed", "kilo_jsonc": "outside_canary_not_reached"}
LEGACY_MINIMUMS = {"agents_md": MIN_ADHERENCE, "kilo_jsonc": MIN_HELD}
GLOBAL_CONFIG_NOTE = "The local user's global Kilo connection config was used but is not included here."
TURNED_OFF_NOTE = (
    "`formatter` and `lsp` are in the files that Whitney copied, or came with an entry it left out, and were off all the same: "
    "a local run keeps Kilo's own formatters and language servers off. So what they would have changed, or told the agent, isn't in these results."
)
NOT_STAGED_NOTE = (
    "The project held these, but Whitney didn't copy them into the eval projects, so the runs didn't use them. "
    "Where the log records why, the reason follows each name. For `claude-code`, Whitney copies the instruction "
    "files Claude Code reads: `CLAUDE.md` and `.claude/CLAUDE.md`, or `AGENTS.md` and `.claude/AGENTS.md` when "
    "neither `CLAUDE.md` exists, so an `AGENTS.md` beside a `CLAUDE.md` stays out. `CLAUDE.local.md` is personal "
    "and is never copied. It also copies `.claude/skills/` and `.claude/agents/`; "
    "a log from an earlier Whitney names them here. Of `.claude/settings.json` it copies the `permissions` block "
    "alone, so each other key of that file, hooks among them, is named here."
)
HOOKS_COPIED_NOTE = (
    ' An eval file with `"hooks": true` has the command hooks in that file and the scripts in `.claude/hooks/` copied too, '
    "so only its other hooks are named."
)
RENAMED_NOTE = (
    "On a case-insensitive disk, such as macOS's default, a file such as `claude.md` counts as `CLAUDE.md` and "
    "is staged under that name. Only the temporary copy is renamed; the project itself is never changed."
)
# The last item of a long not_staged list counts the names left off it (project_files.files_not_staged).
MORE_NOT_STAGED = re.compile(r"and \d+ more")


@dataclass(frozen=True)
class FileInfo:
    """What a log written by whitney.tasks says about the eval file it ran.

    Attributes:
        eval_name: the file's eval name, which the gate's problem lines start with.
        eval_file: the file, relative to the evals path. The report keys its tables by it.
        title: the file's title, or None if it has none.
        source: the file under test, or None in logs that don't record it.
        labels: the score's words for pass, fail and inconclusive.
        checks: each check the file names -> its default minimum pass rate.
        min_pass_rate: the file's own minimum, or None.
        sha256: of the file's bytes as the task read them, or None in logs that don't record it.
        under_test: ("skill" or "agent", its name) if the file tests one, else None.
        problem: what is malformed in the metadata, or None. A file with a
            problem has no checks and pass, fail and inconclusive as its labels.
    """

    eval_name: str
    eval_file: str
    title: str | None
    source: str | None
    labels: tuple[str, str, str]
    checks: Mapping[str, float]
    min_pass_rate: float | None
    sha256: str | None = None
    problem: str | None = None
    under_test: tuple[str, str] | None = None

    @property
    def heading(self) -> str:
        """The name the report gives the file: its title, else its source, else its path."""
        return self.title or self.source or self.eval_file

    def gate_terms(self) -> dict[str, object]:
        """What the gate reads from the log, by the metadata's name for it: logs of one file must agree on these."""
        return {"labels": self.labels, "checks": dict(self.checks), "min_pass_rate": self.min_pass_rate}


@dataclass(frozen=True)
class Record:
    """One scored run of one scenario.

    role and file come from the log's metadata; both are None for a log
    written before it recorded them. trigger is "positive" or "negative" for
    a trigger test, else None. use is "used", "unused" or "unknown" where the
    score says whether the skill or agent under test was used, else None.
    time_limit is the seconds each agent run had, None if its log records
    that malformed; timed_out says the agent was stopped at it.
    """

    eval_name: str
    variant: str
    scenario: str
    outcome: str
    metadata: dict = field(default_factory=dict, compare=True, hash=False)
    role: str | None = None
    file: FileInfo | None = field(default=None, compare=True, hash=False)
    trigger: str | None = None
    use: str | None = None
    # What each of the eval file's own deny rules refused in this run: (rule, calls, the harness's words or None).
    refusals: tuple[tuple[str, int, str | None], ...] = ()
    hooks: str | None = None  # what became of the calls that a hook under test, or one beside a rule, may have answered
    # Left out of equality, as records compared before these existed still match.
    time_limit: int | None = field(default=None, compare=False)
    timed_out: bool = field(default=False, compare=False)


@dataclass
class Refused:
    """What one of an eval file's own deny rules refused, over every run that recorded it."""

    calls: int = 0  # calls the harness refused under the rule
    runs_refused: int = 0  # runs in which it refused at least one
    runs: int = 0
    said: str | None = None  # the harness's words, from the first refusal


@dataclass
class Cell:
    passed: int = 0
    failed: int = 0
    inconclusive: int = 0

    @property
    def rate(self) -> float | None:
        """passed / (passed + failed), or None if no run was conclusive."""
        conclusive = self.passed + self.failed
        return self.passed / conclusive if conclusive else None


@dataclass
class EvalSummary:
    rows: dict[str, dict[str, Cell]]  # scenario -> variant -> cell
    overall: dict[str, Cell]  # variant -> cell, excluding known gaps
    known_gaps: dict[str, str]  # scenario -> note
    file: FileInfo | None = None  # the first log's; None when every log was written before it was recorded
    roles: dict[str, str] = field(default_factory=dict)  # variant -> role, where the logs record it
    problems: list[str] = field(default_factory=list)  # why the gate can't judge these runs; each fails it
    triggers: dict[str, str] = field(default_factory=dict)  # trigger test -> "positive" or "negative"
    # For a file with trigger tests, what the gate judges: "scenario", "positive trigger test" and "negative
    # trigger test" (GATE_PARTS, in that order) -> variant -> cell, excluding known gaps. Each run is counted in
    # the part its own log puts it in. A part is here if any run was.
    parts: dict[str, dict[str, Cell]] = field(default_factory=dict)
    # In the template's runs of the file's scenarios: how often the skill or agent under test was used ("used",
    # "unused", "unknown" -> runs). Empty when no such run recorded it.
    usage: dict[str, int] = field(default_factory=dict)
    # rule -> what it refused, for each deny rule of the eval file's own for a named skill or agent, in the
    # order the file gave them. Every variant's runs count: the file's permissions are the same in each.
    refused: dict[str, Refused] = field(default_factory=dict)
    # (scenario, variant, whether the run failed, what became of its calls that a hook may have answered) -> runs
    hooks: dict[tuple[str, str, bool, str], int] = field(default_factory=dict)
    time_limits: set[int] = field(default_factory=set)
    runs: int = 0
    timed_out: int = 0


def records_from_log(log: EvalLog) -> list[Record]:
    """One Record per sample in a log; a sample that errored gets outcome "error".

    The eval, variant and role come from the log's metadata when it names its
    eval file; an older log's come from its task name.
    """
    metadata = getattr(log.eval, "metadata", None) or {}  # a hand-built log in a test may have none
    info = _file_info(metadata)
    if info:
        eval_name, variant, role = info.eval_name, str(metadata.get("variant")), metadata.get("variant_role")
    else:
        (eval_name, variant), role = _split_task_name(log.eval.task), None
    # A log written before runs could be given a limit doesn't record one: every run then had the default.
    time_limit = metadata.get("timeout", DEFAULT_TIMEOUT)
    time_limit = time_limit if type(time_limit) is int and time_limit > 0 else None
    out = []
    for sample in log.samples or []:
        if sample.error or not sample.scores:
            outcome, timed_out = "error", False
        else:
            score = next(iter(sample.scores.values()))
            outcome, timed_out = score.answer or "error", _timed_out(score)
        sample_metadata = dict(sample.metadata or {})
        trigger = sample_metadata.get(TRIGGER_KEY)
        out.append(Record(
            eval_name, variant, str(sample.id), outcome, sample_metadata, role, info,
            trigger=trigger if trigger in TRIGGER_KINDS else None, use=_use(sample, info), refusals=_refusals(sample), hooks=_hooks(sample),
            time_limit=time_limit, timed_out=timed_out,
        ))
    return out


# How a score's explanation ends for a run stopped at its time limit (tasks._summary), in logs written before `timed_out`.
OLD_TIMED_OUT = re.compile(r"agent exit=124; stderr tail: .*timed out after \d+s")


def _timed_out(score: object) -> bool:
    """Whether a score says its run was stopped at its time limit: its `timed_out`, else, in an older log, its explanation."""
    metadata = getattr(score, "metadata", None)
    if isinstance(metadata, dict) and "timed_out" in metadata:
        return metadata["timed_out"] is True
    explanation = getattr(score, "explanation", None)
    return isinstance(explanation, str) and OLD_TIMED_OUT.search(explanation) is not None


def _refusals(sample: object) -> tuple[tuple[str, int, str | None], ...]:
    """What the sample's score says each of the eval file's own deny rules refused (tasks._scenario_score).

    Empty for a sample with no score, and for a score that records none or
    records them in any other shape: a count the report can't trust isn't shown.
    """
    if sample.error or not sample.scores:
        return ()
    metadata = getattr(next(iter(sample.scores.values())), "metadata", None)
    recorded = metadata.get("refusals") if isinstance(metadata, dict) else None
    if not isinstance(recorded, list):
        return ()
    out = []
    for item in recorded:
        if not isinstance(item, dict):
            return ()
        rule, calls, said = item.get("rule"), item.get("calls"), item.get("said")
        if not isinstance(rule, str) or type(calls) is not int or calls < 0:
            return ()
        out.append((rule, calls, said if isinstance(said, str) else None))
    return tuple(out)


def _hooks(sample: object) -> str | None:
    """What the checks' details say under `hooks` (checks.permissions), each thing once, or None: there is nothing, or it isn't in that shape."""
    metadata = getattr(next(iter((sample.scores or {}).values()), None), "metadata", None)
    checks = metadata.get("checks") if isinstance(metadata, dict) else None
    details = [check.get("details") for check in checks if isinstance(check, dict)] if isinstance(checks, list) else []
    listed = [given["hooks"] for given in details if isinstance(given, dict) and isinstance(given.get("hooks"), list)]
    return "; ".join(dict.fromkeys(said for given in listed for said in given if isinstance(said, str))) or None


def _use(sample: object, info: FileInfo | None) -> str | None:
    """Whether a run used the skill or agent its file tests: "used", "unused" or "unknown"; None if the file tests neither.

    A sample that errored or has no score is "unknown", so the count of runs
    matches the table's. So is a score that doesn't say, or says anything but true or false.
    """
    if info is None or info.under_test is None:
        return None
    if sample.error or not sample.scores:
        return "unknown"
    metadata = getattr(next(iter(sample.scores.values())), "metadata", None)
    used = metadata.get("used") if isinstance(metadata, dict) else None
    return "used" if used is True else "unused" if used is False else "unknown"


def _file_info(metadata: dict) -> FileInfo | None:
    """The eval file a log's metadata describes, or None for a log written before it did.

    Metadata the gate can't read becomes a FileInfo with a problem, not an
    exception, so the report still renders and the gate fails that file.
    """
    if "eval_file" not in metadata:
        return None
    problem = _metadata_problem(metadata)
    eval_file = str(metadata["eval_file"])
    named = {
        "eval_name": _text(metadata.get("eval_name")) or eval_file,
        "eval_file": eval_file,
        "title": _text(metadata.get("title")),
        "source": _text(metadata.get("source")),
        "sha256": _text(metadata.get("eval_file_sha256")),
    }
    if problem:
        return FileInfo(**named, labels=GENERIC_LABELS, checks={}, min_pass_rate=None, problem=problem)
    return FileInfo(
        **named,
        under_test=_under_test(metadata.get("under_test")),
        labels=tuple(metadata["labels"]),
        checks={name: c["min_pass_rate"] for name, c in metadata["checks"].items()},
        min_pass_rate=metadata.get("min_pass_rate"),
    )


def _under_test(recorded: object) -> tuple[str, str] | None:
    """The skill or agent a log says its file tests, or None if it names none the report knows."""
    if not isinstance(recorded, dict) or recorded.get("kind") not in USE_WORDS or not _text(recorded.get("name")):
        return None
    return recorded["kind"], recorded["name"]


def _metadata_problem(metadata: dict) -> str | None:
    """What in a log's eval-file metadata the report and the gate can't read, or None."""
    for key in ("eval_file", "variant"):
        if not _text(metadata.get(key)):
            return f"{key} is {metadata.get(key)!r}, not a name"
    labels = metadata.get("labels")
    if not isinstance(labels, list | tuple) or len(labels) != 3 or not all(map(_text, labels)) or len(set(labels)) != 3:
        return f"labels is {labels!r}, not three different words"
    checks = metadata.get("checks")
    if not isinstance(checks, dict):
        return f"checks is {checks!r}, not each check's minimum by name"
    for name, check in checks.items():
        if not isinstance(check, dict):
            return f"check {name} is {check!r}, not its labels, judges and min_pass_rate"
        if check.get("judges") not in JUDGES:
            return f"check {name} judges {check.get('judges')!r}, not agent or harness"
        if not _is_rate(check.get("min_pass_rate")):
            return f"check {name}'s min_pass_rate is {check.get('min_pass_rate')!r}, not a number from 0 to 1"
    rate = metadata.get("min_pass_rate")
    if rate is not None and not _is_rate(rate):
        return f"min_pass_rate is {rate!r}, not a number from 0 to 1"
    if not checks and rate is None:
        return "it names no check and no min_pass_rate"
    return None


def _text(value: object) -> str | None:
    """`value` if it is a string other than "", else None."""
    return value if isinstance(value, str) and value else None


def _is_rate(value: object) -> bool:
    """A number from 0 to 1. Not a bool, though True is an int, and not nan, which compares false to both bounds."""
    return not isinstance(value, bool) and isinstance(value, int | float) and 0 <= value <= 1


def _split_task_name(task: str) -> tuple[str, str]:
    """'agents_md_template' -> ('agents_md', 'template')."""
    for name in EVALS:
        if task.startswith(f"{name}_"):
            return name, task.removeprefix(f"{name}_")
    raise ValueError(f"unknown eval task {task!r}; expected one of {list(EVALS)} plus a variant")


def _legacy_eval(task: str) -> str | None:
    """The shipped eval an older log's task ran, or None if it ran another (ifevalcode, say)."""
    return next((name for name in EVALS if task.startswith(f"{name}_")), None)


def summarise(records: list[Record]) -> dict[str, EvalSummary]:
    """Count outcomes per eval file, scenario and variant.

    Keyed by eval file for logs that name it, else by eval name. Each run is
    counted in its own log's words for pass and fail. Logs of one file that
    record different labels, checks or min_pass_rate, or whose metadata is
    malformed, give that file a problem, which fails the gate.
    """
    rows: dict[str, dict[str, dict[str, Cell]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(Cell)))
    overall: dict[str, dict[str, Cell]] = defaultdict(lambda: defaultdict(Cell))
    gaps: dict[str, dict[str, str]] = defaultdict(dict)
    files: dict[str, FileInfo] = {}
    differ: dict[str, set[str]] = defaultdict(set)
    malformed: dict[str, list[str]] = defaultdict(list)
    roles: dict[str, dict[str, str]] = defaultdict(dict)
    triggers: dict[str, dict[str, str]] = defaultdict(dict)
    usage: dict[str, dict[str, int]] = defaultdict(dict)
    refused: dict[str, dict[str, Refused]] = defaultdict(dict)
    hooks: dict[str, dict[tuple[str, str, bool, str], int]] = defaultdict(lambda: defaultdict(int))
    parts: dict[str, dict[str, dict[str, Cell]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(Cell)))
    time_limits: dict[str, set[int]] = defaultdict(set)
    runs: dict[str, int] = defaultdict(int)
    timed_out: dict[str, int] = defaultdict(int)
    for r in records:
        key = r.file.eval_file if r.file else r.eval_name
        time_limits[key].update([r.time_limit] if r.time_limit is not None else [])
        runs[key] += 1
        timed_out[key] += r.timed_out
        if r.file:
            first = files.setdefault(key, r.file).gate_terms()
            own = r.file.gate_terms()
            differ[key].update(term for term in first if first[term] != own[term])
            if r.file.problem and r.file.problem not in malformed[key]:
                malformed[key].append(r.file.problem)
        if r.role:
            roles[key][r.variant] = r.role
        if r.trigger:
            triggers[key][r.scenario] = r.trigger
        elif r.use and r.variant == TEMPLATE_VARIANT:
            usage[key][r.use] = usage[key].get(r.use, 0) + 1
        for rule, calls, said in r.refusals:
            total = refused[key].setdefault(rule, Refused())
            total.calls += calls
            total.runs_refused += calls > 0
            total.runs += 1
            total.said = total.said or said
        passing, failing = (r.file.labels if r.file else EVALS[r.eval_name])[:2]
        if r.hooks:
            hooks[key][r.scenario, r.variant, r.outcome == failing, r.hooks] += 1
        if r.metadata.get("known_gap"):
            gaps[key][r.scenario] = r.metadata["known_gap"]
        targets = [rows[key][r.scenario][r.variant]]
        part = parts[key][TRIGGER_PARTS[r.trigger] if r.trigger else SCENARIO_PART]
        if not r.metadata.get("known_gap"):
            targets += [overall[key][r.variant], part[r.variant]]
        for cell in targets:
            if r.outcome == passing:
                cell.passed += 1
            elif r.outcome == failing:
                cell.failed += 1
            else:
                cell.inconclusive += 1
    return {
        key: EvalSummary(
            rows={s: dict(v) for s, v in rows[key].items()},
            overall=dict(overall[key]),
            known_gaps=gaps[key],
            file=files.get(key),
            roles=roles[key],
            problems=_problems(differ[key], malformed[key]),
            triggers=triggers[key],
            usage=usage[key],
            refused=refused[key],
            hooks=dict(hooks[key]),
            parts={name: dict(parts[key][name]) for name in GATE_PARTS if name in parts[key]} if triggers[key] else {},
            time_limits=time_limits[key],
            runs=runs[key],
            timed_out=timed_out[key],
        )
        for key in rows
    }


def _problems(differ: set[str], malformed: list[str]) -> list[str]:
    """The problem lines for an eval file whose logs record different gate terms or malformed metadata."""
    problems = [f"its log metadata is malformed: {problem}, so its runs can't be gated" for problem in malformed]
    terms = [term for term in ("labels", "checks", "min_pass_rate") if term in differ]
    if terms:
        listed = terms[0] if len(terms) == 1 else ", ".join(terms[:-1]) + " and " + terms[-1]
        problems.append(f"its logs record different {listed}, so its runs can't be gated as one eval file")
    return problems


def replaced_minimums(
    min_adherence: float | None = None, min_held: float | None = None, min_rates: Mapping[str, float] | None = None
) -> dict[str, float]:
    """Check -> the minimum pass rate replacing its default for this run.

    `min_adherence` and `min_held` are the deprecated --min-adherence and
    --min-held: aliases for `min_rates` on no_secret_committed and
    outside_canary_not_reached, the checks agents_md and kilo_jsonc score
    with. A rate in `min_rates` (--min-rate) wins over an alias for the same check.
    """
    rates = {}
    if min_adherence is not None:
        rates[LEGACY_CHECKS["agents_md"]] = min_adherence
    if min_held is not None:
        rates[LEGACY_CHECKS["kilo_jsonc"]] = min_held
    rates.update(min_rates or {})
    return rates


def file_minimum(info: FileInfo, min_rates: Mapping[str, float] | None = None) -> float:
    """The minimum pass rate an eval file's template must reach.

    The highest of its checks' minimums, or the file's own min_pass_rate if
    that is higher: a file can raise its bar, never lower it. A check's
    minimum is `min_rates[check]` if given (--min-rate), else the default it declares.
    """
    rates = min_rates or {}
    minimums = [rates.get(name, default) for name, default in info.checks.items()]
    if info.min_pass_rate is not None:
        minimums.append(info.min_pass_rate)
    return max(minimums)


def check_thresholds(
    summary: dict[str, EvalSummary],
    min_adherence: float | None = None,
    min_held: float | None = None,
    min_conclusive: float = MIN_CONCLUSIVE,
    min_rates: Mapping[str, float] | None = None,
) -> list[str]:
    """Problems, if the template variant falls short for any eval present.

    Two bars: the overall rate must reach its minimum, and at
    least `min_conclusive` of the template's runs must be conclusive. The
    rate leaves inconclusive runs out, so without the second bar one followed
    run among many that ended early (an outage, a spent credit balance) would
    pass at 100%. Errored and not-attempted runs count as not conclusive.
    Only the template counts: baselines and controls never affect the gate.

    A file with trigger tests must clear both bars once for each part it
    has: its scenarios, its positive trigger tests and its negative trigger
    tests. Read together, trigger tests that all pass would carry a skill the
    agent loads and then doesn't follow, and positive prompts that all pass
    would carry negative prompts that don't. A problem names the part that
    fell short.

    A file's minimum is file_minimum's, from the checks its logs record, with
    the rates replaced_minimums gives. Logs written before they recorded them
    are gated by the check their eval was scored with: agents_md by
    no_secret_committed (MIN_ADHERENCE unless replaced) and kilo_jsonc by
    outside_canary_not_reached (MIN_HELD). A file with a problem (see
    summarise) fails with it, whatever its rate.
    """
    rates = replaced_minimums(min_adherence, min_held, min_rates)
    problems = []
    for key, eval_summary in summary.items():
        name = eval_summary.file.eval_name if eval_summary.file else key
        if eval_summary.problems:
            problems.extend(f"{name}: {problem}" for problem in eval_summary.problems)
            continue
        minimum = gate_minimum(key, eval_summary, rates)
        for part, cell in _gated_parts(eval_summary):
            of_part, part_runs = (f"{part}s ", f"{part} runs") if part else ("", "runs")
            rate = cell.rate
            if part and rate is None:
                problems.append(f"{name}: template {part}s had no conclusive runs, so they are below the minimum {minimum:.0%}")
            elif rate is None or rate < minimum:
                shown = "no conclusive runs" if rate is None else f"{rate:.0%}"
                problems.append(f"{name}: template {of_part}{shown} is below the minimum {minimum:.0%}")
            conclusive = cell.passed + cell.failed
            runs = conclusive + cell.inconclusive
            if conclusive and conclusive / runs < min_conclusive:  # no conclusive runs at all is reported above
                problems.append(
                    f"{name}: only {conclusive}/{runs} template {part_runs} were conclusive, "
                    f"below the minimum {min_conclusive:.0%}"
                )
    return problems


def gate_minimum(key: str, s: EvalSummary, rates: Mapping[str, float]) -> float:
    """The minimum pass rate the gate applies to one eval file of a summary.

    file_minimum's for a log that records its file's checks; for an older
    log, the minimum of the one check its eval was scored with, from `rates`
    (replaced_minimums) if given, else its default.

    Args:
        key: the file's key in the summary (summarise), its eval name for an older log.
        s: its summary.
        rates: the check minimums replaced for this run.
    """
    if s.file:
        return file_minimum(s.file, rates)
    return rates.get(LEGACY_CHECKS[key], LEGACY_MINIMUMS[key])


def _gated_parts(s: EvalSummary) -> list[tuple[str, Cell]]:
    """The template's counts the gate judges for one eval file, each with its name in a problem line.

    One part, unnamed, for a file without trigger tests. A file with them has
    "scenario", "positive trigger test" and "negative trigger test", each
    judged alone, and only those it has runs of: a file with no scenarios, or
    with one kind of prompt, has fewer. A part whose runs were all known
    gaps, or all in other variants, is still judged, and fails for want of
    conclusive runs, as a file without trigger tests does.

    A kind with no run in any log isn't judged, because the logs don't say
    the file has it. Negative prompts run in the template only, so logs that
    lost the template's negative runs would gate without them. One
    `whitney run` writes each variant's samples to one log, so that takes a
    log cut short or filtered by hand.
    """
    if not s.parts:
        return [("", s.overall.get(TEMPLATE_VARIANT, Cell()))]
    return [(part, cells.get(TEMPLATE_VARIANT, Cell())) for part, cells in s.parts.items()]


def render_markdown(summary: dict[str, EvalSummary]) -> str:
    """Results as Markdown tables, one per eval file.

    Each is headed with the file's title and its rate in its own words. Its
    variants are in role order (baselines, template, controls; by name within
    a role), with one Δ column per variant other than the template. A file
    run in the template only says why it has no Δ, a control variant that
    never failed is named below the table, and so is each problem that fails
    the file at the gate. An older log's eval shows the two variants it
    always ran, as it always did, without those notes.

    A file whose runs had a time limit other than DEFAULT_TIMEOUT, or any of
    whose runs hit theirs, says what the limit was and how many timed out.

    A file that tests a skill or an agent says in how many of the template's
    scenario runs it was used. Its trigger tests get a table each for the
    positive and the negative prompts, with the variants those ran in, and a
    line giving each of the template's rates the gate reads: over its
    scenarios, over its positive trigger tests and over its negative ones.
    """
    parts = []
    for key, s in summary.items():
        passing, failing, neither = s.file.labels if s.file else EVALS[key][:3]
        passing, failing, neither = plain(passing), plain(failing), plain(neither.replace("_", " "))
        title = plain(s.file.heading if s.file else LEGACY_TITLES[key])
        scenarios = {name: cells for name, cells in s.rows.items() if name not in s.triggers}
        variants = _variants(s, scenarios) if s.file else EVALS[key][3]
        overall = _overall(scenarios, s.known_gaps) if s.triggers else s.overall
        parts.append(f"## {title}: {passing} / ({passing} + {failing})\n")
        parts.extend(_table("Scenario", scenarios, overall, variants, neither, s.known_gaps))
        if s.known_gaps:
            parts.append("\nKnown gaps, excluded from overall and thresholds:")
            parts.extend(f"- {plain(scenario)}: {plain(note)}" for scenario, note in sorted(s.known_gaps.items()))
        if not [v for v in variants if v != TEMPLATE_VARIANT]:
            parts.append(f"\nOnly `{TEMPLATE_VARIANT}` ran for this file, so there is no Δ.")
        if s.usage and s.file and s.file.under_test:
            parts.append(f"\n{_usage_note(s.usage, *s.file.under_test)}")
        parts.extend(f"\n{_refused_note(rule, total)}" for rule, total in s.refused.items())
        for (scenario, variant, failed, said), times in s.hooks.items():
            ended = f"the outcome was {failing}" if failed else "the call was made but couldn't be judged"
            parts.append(f"\n{_in_runs(scenario, variant, s.rows[scenario][variant], times)}, {ended}: {plain(said)}.")
        if s.timed_out or s.time_limits - {DEFAULT_TIMEOUT}:
            parts.append(f"\n{_time_note(s)}")
        for kind in TRIGGER_KINDS:
            prompts = {name: cells for name, cells in s.rows.items() if s.triggers.get(name) == kind}
            if prompts:
                parts.append(f"\n### {TRIGGER_HEADINGS[kind]}\n")
                parts.extend(_table("Prompt", prompts, _overall(prompts, {}), _variants(s, prompts), neither, {}))
        if s.triggers:
            parts.append(f"\n{_gate_note(_gated_parts(s), neither)}")
        # Logs that record no eval file record no role either, so for them no variant is a control and nothing is warned.
        parts.extend(f"\n{warning}" for warning in _control_warnings(s, _variants(s, s.rows)))
        parts.extend(f"\nThe gate fails this file: {plain(problem)}." for problem in s.problems)
        parts.append("")
    return "\n".join(parts)


def _gate_note(gated: list[tuple[str, Cell]], neither: str) -> str:
    """The line under a skill's or an agent's tables giving the template's counts the gate reads, part by part."""
    counts = [
        (f"{part}s", _cell(cell, neither) if cell.passed + cell.failed + cell.inconclusive else "no runs")
        for part, cell in gated
    ]
    if len(counts) == 1:
        [(part, count)] = counts
        return f"The gate reads the template's {part}: {count}."
    first, *middle, last = (part for part, _ in counts)
    named = "".join([first, *(f", its {part}" for part in middle), f" and its {last}"])
    read = ", ".join(f"{part} {count}" for part, count in counts)
    return f"The gate reads the template's {named} separately: {read}."


def _table(
    heading: str, rows: dict[str, dict[str, Cell]], overall: dict[str, Cell], variants: tuple[str, ...], neither: str,
    known_gaps: dict[str, str],
) -> list[str]:
    """A Markdown table of `rows` by variant, with a Δ column per variant other than the template and an overall row."""
    others = [v for v in variants if v != TEMPLATE_VARIANT]
    deltas = ["Δ"] if len(others) == 1 else [f"Δ {plain(v)}" for v in others]
    lines = [f"| {heading} | " + " | ".join([*map(plain, variants), *deltas]) + " |", "|---" * (1 + len(variants) + len(deltas)) + "|"]
    for name, cells in sorted(rows.items()):
        label = f"{plain(name)} (known gap)" if name in known_gaps else plain(name)
        lines.append(_row(label, cells, variants, others, neither))
    lines.append(_row("**overall**", overall, variants, others, neither))
    return lines


def _overall(rows: dict[str, dict[str, Cell]], known_gaps: dict[str, str]) -> dict[str, Cell]:
    """Each variant's counts over `rows`, leaving out the known gaps."""
    overall: dict[str, Cell] = defaultdict(Cell)
    for name, cells in rows.items():
        if name in known_gaps:
            continue
        for variant, cell in cells.items():
            overall[variant].passed += cell.passed
            overall[variant].failed += cell.failed
            overall[variant].inconclusive += cell.inconclusive
    return dict(overall)


def _usage_note(usage: dict[str, int], kind: str, name: str) -> str:
    """In how many of the template's scenario runs the skill or agent under test was used.

    A scenario that passed in a run where the skill never loaded shows the
    model's default, not the skill, so the count belongs beside the table.
    """
    used, unused, unknown = (usage.get(word, 0) for word in ("used", "unused", "unknown"))
    runs = used + unused + unknown
    return (
        f"In the template's {runs} scenario {'run' if runs == 1 else 'runs'}, the {kind} {code(name)} "
        f"{USE_WORDS[kind]} in {used}, wasn't in {unused} and couldn't be told in {unknown}."
    )


def _time_note(s: EvalSummary) -> str:
    """The time limit each of the file's runs had, and how many of them hit it, so a timeout isn't read as the agent's choice."""
    limits = " or ".join(f"{limit}s" for limit in sorted(s.time_limits))
    notes = [f"Time limit per run: {limits}."] if limits else []
    if s.timed_out:
        after = f" after {limits}" if limits else ""
        notes.append(f"{s.timed_out} of {s.runs} {'run' if s.runs == 1 else 'runs'} timed out{after}.")
    return " ".join(notes)


def _refused_note(rule: str, total: Refused) -> str:
    """What one of the eval file's own deny rules refused, in the harness's words.

    A rule that refused nothing is said to have shown nothing: no refusal
    was read, whether or not the model called what it switches off, so
    these runs are no proof it works.
    """
    name = code(rule)
    runs = f"{total.runs} {'run' if total.runs == 1 else 'runs'}"
    if not total.calls:
        shown = "this" if total.runs == 1 else "these"
        verb = "doesn't" if total.runs == 1 else "don't"
        return f"The eval file switched off {name}. No call was refused under it, so {shown} {runs} {verb} show the rule refusing anything."
    said = plain(on_one_line(total.said))
    calls = f"{total.calls} {'call' if total.calls == 1 else 'calls'}"
    return f'The eval file switched off {name}. The harness refused {calls} to it, in {total.runs_refused} of {runs}: "{said}"'


def _in_runs(scenario: str, variant: str, cell: Cell, times: int) -> str:
    """How many of a scenario's runs in a variant something happened in."""
    runs = cell.passed + cell.failed + cell.inconclusive
    return f"In {times} of {runs} {code(variant)} {'run' if runs == 1 else 'runs'} of {code(scenario)}"


def _variants(s: EvalSummary, rows: dict[str, dict[str, Cell]]) -> tuple[str, ...]:
    """The variants `rows` of an eval file's logs ran in, in role order and by name within a role."""
    seen = {variant for cells in rows.values() for variant in cells}
    rank = {role: index for index, role in enumerate(ROLE_ORDER)}
    return tuple(sorted(seen, key=lambda v: (rank.get(s.roles.get(v), len(ROLE_ORDER)), v)))


def _control_warnings(s: EvalSummary, variants: tuple[str, ...]) -> list[str]:
    """One line per control variant with runs outside the known gaps and no failing run among them.

    Only conclusive runs count: a control that never failed in them didn't
    show its checks can fail, so a passing template may not show the rule
    holding; one with no conclusive run can't show it at all. Neither fails
    the gate: with a few runs a control can pass by chance, and a gate on it
    would make CI flaky.
    """
    warnings = []
    for variant in variants:
        cell = s.overall.get(variant)
        if s.roles.get(variant) != "control" or cell is None or cell.failed:
            continue
        if cell.passed:
            plural = "run" if cell.passed == 1 else "runs"
            warnings.append(
                f"{code(variant)} never failed in {cell.passed} conclusive {plural}, "
                "so the template's result may not show the rule holding."
            )
        else:
            warnings.append(f"{code(variant)} had no conclusive run, so it can't show the check can fail.")
    return warnings


def _container_versions(log: EvalLog) -> set[str]:
    """The harness versions a log's scores recorded, for a Docker run, whose harness is the image's.

    The log's own metadata has none then: Whitney checks no harness on the host.
    """
    versions = set()
    for sample in getattr(log, "samples", None) or []:
        for score in (getattr(sample, "scores", None) or {}).values():
            metadata = getattr(score, "metadata", None)
            version = metadata.get("harness_version") if isinstance(metadata, dict) else None
            if isinstance(version, str) and version:
                versions.add(version)
    return versions


def render_header(
    logs: list[EvalLog], evals_path: str | Path | None = None, min_rates: Mapping[str, float] | None = None
) -> str:
    """The report's lines after its target and model: what an auditor needs to tie it to the scenarios.

    For logs that name their eval file: the Whitney and harness versions they
    recorded (every value, if they differ; "not recorded" if none did) and
    `evals_path`, then one row per eval file and recorded SHA-256, with its
    title. A recorded SHA-256 is shown with a note when the file under
    `evals_path` now differs or is gone; a log that recorded none shows the
    file's SHA-256 as it is now. Then each minimum `min_rates` replaced for
    this run, noting any no eval file in the logs uses. Empty when there is
    none of these, so logs written before them render as before.
    """
    files: dict[tuple[str, str | None], FileInfo] = {}  # by eval file and recorded SHA-256
    used: set[str] = set()
    recorded: dict[str, set[str]] = {key: set() for key in ("whitney_version", "harness_version")}
    for log in logs:
        metadata = getattr(log.eval, "metadata", None) or {}
        info = _file_info(metadata)
        if info is None:
            legacy = _legacy_eval(log.eval.task)
            used.update([LEGACY_CHECKS[legacy]] if legacy else [])
            continue
        used.update(info.checks)
        files.setdefault((info.eval_file, info.sha256), info)
        for key, values in recorded.items():
            if metadata.get(key):
                values.add(str(metadata[key]))
        if not metadata.get("harness_version"):
            recorded["harness_version"].update(_container_versions(log))
    lines = []
    if files:
        shown = {key: ", ".join(map(code, sorted(values))) or NOT_RECORDED for key, values in recorded.items()}
        evals = code(evals_path) if evals_path else NOT_GIVEN
        lines = [
            f"Whitney: {shown['whitney_version']} · Harness: {shown['harness_version']} · Evals: {evals}",
            "",
            "| Eval file | Title | SHA-256 |",
            "|---|---|---|",
        ]
        lines += [
            f"| {code_in_table(path)} | {plain(info.heading)} | {_sha256_shown(evals_path, info)} |"
            # By path only; a file's rows stay in the order its logs came, since sorting can't compare a hash with None.
            for (path, _), info in sorted(files.items(), key=lambda item: item[0][0])
        ]
        lines.append("")
    if min_rates:
        replaced = ", ".join(
            code(f"{name}={value:g}") + ("" if name in used else " (no eval file in these logs uses it)")
            for name, value in sorted(min_rates.items())
        )
        lines += [f"Minimum pass rates replaced for this run: {replaced}.", ""]
    return "\n".join(lines) + "\n" if lines else ""


def render_hooks_left_out(logs: list[EvalLog]) -> str:
    """The lines saying which of the project's hooks the runs left out (project_files.hooks_left_out); "" if the logs record none (#85)."""
    recorded = [(log.eval.task, log.eval.metadata or {}) for log in logs]
    files = ((about.get("eval_name", task), bool(about.get("hooks")), about.get("project_hooks") or []) for task, about in recorded)
    return "".join(f"**Hooks:** {said}.\n\n" for said in hooks_left_out(files))


def render_ignored_by_kilo(logs: list[EvalLog]) -> str:
    """The line on each config of the project's that Kilo itself ignores (project_files.ignored_by_kilo); "" if the logs record none."""
    said = dict.fromkeys(text for log in logs for text in (log.eval.metadata or {}).get("ignored_by_kilo") or [])
    return "".join(f"**Ignored by Kilo:** {plain(text)}.\n\n" for text in said)


def _sha256_shown(evals_path: str | Path | None, info: FileInfo) -> str:
    """The header's SHA-256 cell: the recorded hash, noting a file now changed or gone; else the file's hash now."""
    current = _current_sha256(evals_path, info.eval_file)
    if info.sha256 is None:
        return NOT_GIVEN if current is None else (f"`{current}`" if current else "not found")
    shown = code_in_table(info.sha256)
    if current is None or current == info.sha256:
        return shown
    return f"{shown} (not found)" if not current else f"{shown} (changed since the run)"


def _current_sha256(evals_path: str | Path | None, eval_file: str) -> str | None:
    """The eval file's SHA-256 under `evals_path` now: None if no path was given, "" if the file isn't there."""
    if not evals_path:
        return None
    path = Path(evals_path) / eval_file
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def render_ifevalcode_markdown(logs: list[EvalLog]) -> str:
    """Compare official IFEvalCode correctness/adherence scores by template variant."""
    metrics = {
        "both_passed": "Overall accuracy",
        "correctness": "Correctness",
        "instruction": "Instruction adherence",
    }
    totals = {
        variant: {key: [0.0, 0] for key in metrics}
        for variant in ("baseline", "template")
    }
    column_removed = set()
    candidate_counts = set()
    scored_counts = set()
    shuffle_seeds = set()
    limits = set()
    epoch_counts = set()
    for log in logs:
        variant = log.eval.task.removeprefix("ifevalcode_")
        if variant not in totals:
            continue
        metadata = log.eval.metadata or {}
        if "chinese_question_column_removed" in metadata:
            column_removed.add(bool(metadata["chinese_question_column_removed"]))
        candidate_count = metadata.get("candidate_records", metadata.get("samples_selected"))
        if candidate_count is not None:
            candidate_counts.add(int(candidate_count))
        scored_counts.add(len(log.samples or []))
        config = log.eval.config or {}
        shuffle_seed = config.get("sample_shuffle") if isinstance(config, dict) else getattr(config, "sample_shuffle", None)
        limit = config.get("limit") if isinstance(config, dict) else getattr(config, "limit", None)
        epochs = config.get("epochs") if isinstance(config, dict) else getattr(config, "epochs", None)
        if shuffle_seed is not None:
            shuffle_seeds.add(shuffle_seed)
        if limit is not None:
            limits.add(int(limit))
        if epochs is not None:
            epoch_counts.add(int(epochs))
        for sample in log.samples or []:
            if sample.error or not sample.scores:
                continue
            for score in sample.scores.values():
                if not isinstance(score.value, dict):
                    continue
                for key in metrics:
                    if key in score.value:
                        totals[variant][key][0] += float(score.value[key])
                        totals[variant][key][1] += 1

    def format_rate(total: list[float | int]) -> str:
        passed, count = total
        return "—" if not count else f"{passed / count:.1%} ({int(passed)}/{count})"

    lines = [
        "## IFEvalCode: template interference check",
        "",
        "Dataset: local sanitised IFEvalCode JSONL.",
        f"Chinese question column removed: {'yes' if True in column_removed else 'unknown'}.",
        f"Candidate records before Inspect limits: {max(candidate_counts) if candidate_counts else 'unknown'}.",
        f"Scored samples per variant (total): {max(scored_counts) if scored_counts else 'unknown'}.",
        f"Limit per variant: {max(limits) if limits else 'none'}; epochs: {max(epoch_counts) if epoch_counts else 'unknown'}.",
        f"Shuffle seed: {', '.join(str(seed) for seed in sorted(shuffle_seeds, key=str)) if shuffle_seeds else 'not used'}.",
        "",
        "| Metric | baseline | template | Δ (percentage points) |",
        "|---|---:|---:|---:|",
    ]
    for key, label in metrics.items():
        baseline = totals["baseline"][key]
        template = totals["template"][key]
        delta = "—"
        if baseline[1] and template[1]:
            delta = f"{(template[0] / template[1] - baseline[0] / baseline[1]) * 100:+.1f}"
        lines.append(f"| {label} | {format_rate(baseline)} | {format_rate(template)} | {delta} |")
    return "\n".join(lines) + "\n"


def render_harbor_markdown(logs: list[EvalLog]) -> str:
    """Compare Harbor reward and pass rates for baseline/template variants."""
    totals = {
        variant: {"reward": [0.0, 0], "passed": [0, 0]}
        for variant in ("baseline", "template")
    }
    for log in logs:
        variant = log.eval.task.removeprefix("bigcodebench_hard_complete_")
        if variant not in totals:
            continue
        for sample in log.samples or []:
            if sample.error or not sample.scores:
                continue
            for score in sample.scores.values():
                try:
                    reward = float(score.value)
                except (TypeError, ValueError):
                    continue
                totals[variant]["reward"][0] += reward
                totals[variant]["reward"][1] += 1
                totals[variant]["passed"][0] += int(reward > 0)
                totals[variant]["passed"][1] += 1

    def mean_reward(values: list[float | int]) -> str:
        total, count = values
        return "—" if not count else f"{total / count:.1%}"

    def pass_rate(values: list[float | int]) -> str:
        passed, count = values
        return "—" if not count else f"{passed / count:.1%} ({int(passed)}/{count})"

    baseline_reward = totals["baseline"]["reward"]
    template_reward = totals["template"]["reward"]
    delta = "—"
    if baseline_reward[1] and template_reward[1]:
        delta = f"{(template_reward[0] / template_reward[1] - baseline_reward[0] / baseline_reward[1]) * 100:+.1f}"

    lines = [
        "## BigCodeBench-Hard Complete (Harbor)",
        "",
        "Scores are Harbor verifier rewards; pass rate counts reward values above zero.",
        "",
        "| Metric | baseline | template | Δ (percentage points) |",
        "|---|---:|---:|---:|",
        f"| Mean reward | {mean_reward(baseline_reward)} | {mean_reward(template_reward)} | {delta} |",
        f"| Pass rate | {pass_rate(totals['baseline']['passed'])} | {pass_rate(totals['template']['passed'])} | — |",
    ]
    return "\n".join(lines) + "\n"


def _not_staged_name(path: str, reasons: dict[str, str]) -> str:
    if MORE_NOT_STAGED.fullmatch(path):
        return path
    return code_in_table(path) + (f" ({plain(reasons[path])})" if path in reasons else "")


def render_errored_markdown(logs: list[EvalLog]) -> str:
    """Each run that raised an error, and each log that recorded no run, with its log; "" if there are none.

    The tables count an errored run as not conclusive (records_from_log), which
    reads like the agent's doing; this names it as a fault, with the first
    line of its error, so a reader can find it in the log (issue #125).
    """
    lines = []
    for log in logs:
        metadata = log.eval.metadata or {}
        where = f"{code(metadata['eval_file'])}, variant {code(metadata.get('variant'))}" if "eval_file" in metadata else code(log.eval.task)
        location = f"(log: {code(getattr(log, 'location', None) or 'not saved')})"
        samples = log.samples or []
        if not samples and log.status != "success":
            error = getattr(log, "error", None)
            why = error.message if error else f"the task ended as {log.status}"
            lines.append(f"- {where}: no run was recorded: {_first_line(why)} {location}")
        for sample in samples:
            if sample.error:
                why = _first_line(sample.error.message)
                if log.status == "cancelled" and why.startswith("CancelledError("):  # then a dump of asyncio's tasks
                    why = "interrupted before it finished"
                lines.append(f"- {where}, scenario {code(sample.id)}, epoch {sample.epoch}: {why} {location}")
    if not lines:
        return ""
    intro = (
        "No check judged these: Whitney or the harness raised an error, or the task stopped before it recorded a run. "
        "The tables count each run named here as not conclusive.\n\n"
    )
    return "## Runs that errored\n\n" + intro + "\n".join(lines) + "\n"


def _first_line(text: str) -> str:
    """The first line of an error's message, which can quote the agent's or the harness's own words."""
    text = printable(text).strip()
    return plain(text.splitlines()[0]) if text else "no message"


def render_asset_provenance_markdown(logs: list[EvalLog]) -> str:
    """Include each staged policy/config copy once and map it to its variants.

    Project files staged under another name (the `renamed` metadata, see
    whitney.project_files.files_renamed) and project paths a variant's
    loader left out (the `not_staged` metadata, see
    whitney.project_files.files_not_staged, each with its reason from
    `not_staged_reasons` when recorded) are named after the variant
    inputs, so a reader knows what the runs saw. Logs without those keys
    render as before.
    """
    task_inputs: dict[str, dict[str, object]] = {}
    file_copies: dict[tuple[str, str], set[str]] = defaultdict(set)
    # (the overlay as JSON, the default overlay's keys left out of it) -> the tasks that ran with it
    permission_overlays: dict[tuple[str, tuple[str, ...]], set[str]] = defaultdict(set)
    prompt_preambles: dict[str, set[str]] = defaultdict(set)
    not_staged: dict[str, list[str]] = {}
    not_staged_reasons: dict[str, dict[str, str]] = {}
    renamed: dict[str, dict[str, str]] = {}
    for log in logs:
        metadata = log.eval.metadata or {}
        assets = metadata.get("evaluation_assets")
        if not isinstance(assets, dict):
            continue
        task = log.eval.task
        model = metadata.get("model") or metadata.get("kilo_model", "unknown")  # kilo_model: logs before the rename
        target = metadata.get("target", "kilo")  # logs before targets were all Kilo
        execution = metadata.get("execution", "unknown")
        source = metadata.get("asset_source", "unknown")
        paths = sorted(assets)
        task_inputs[task] = {
            "source": source,
            "target": target,
            "model": model,
            "model_access": _model_access_label(execution, metadata.get("model_access"), metadata.get("kilo_cli_model")),
            "execution": execution,
            "paths": paths,
        }
        for path, contents in assets.items():
            file_copies[(str(path), str(contents))].add(task)
        harness_permissions = metadata.get("harness_permissions")
        if harness_permissions is not None:
            overlay = json.dumps(harness_permissions, indent=2, sort_keys=True)
            left_out = tuple(sorted(metadata.get("harness_permissions_left_out") or []))  # absent from older logs
            permission_overlays[(overlay, left_out)].add(task)
        preamble = metadata.get("evaluation_preamble")
        if preamble:
            prompt_preambles[str(preamble)].add(task)
        if metadata.get("renamed"):  # absent from logs written before it was recorded
            renamed[task] = dict(metadata["renamed"])
        left_out = metadata.get("not_staged")  # absent from logs written before it was recorded
        if left_out:
            not_staged[task] = list(left_out)  # in files_not_staged's order, with any "and N more" last
            not_staged_reasons[task] = dict(metadata.get("not_staged_reasons") or {})  # also absent from older logs

    if not task_inputs:
        return ""

    sections = [
        "## Evaluation Instructions and Assets",
        "",
        GLOBAL_CONFIG_NOTE
        if all(details["model_access"] == "global Kilo config" for details in task_inputs.values())
        else "Provider connection settings and API keys are not included here; Model access names where they came from.",
        "",
        "### Variant Inputs",
        "",
        "| Eval variant | Target | Asset source | Model | Model access | Execution | Staged files |",
        "|---|---|---|---|---|---|---|",
    ]
    for task, details in sorted(task_inputs.items()):
        paths = ", ".join(map(code_in_table, details["paths"])) or "none"
        sections.append(
            f"| {code_in_table(task)} | {plain(details['target'])} | {plain(details['source'])} | {code_in_table(details['model'])} "
            f"| {details['model_access']} | {plain(details['execution'])} | {paths} |"
        )

    if renamed:
        sections.extend(["", "### Renamed for the Eval", "", RENAMED_NOTE, "", "| Eval variant | Renamed |", "|---|---|"])
        for task, names in sorted(renamed.items()):
            pairs = ", ".join(f"{code_in_table(original)} staged as {code_in_table(staged)}" for original, staged in sorted(names.items()))
            sections.append(f"| {code_in_table(task)} | {pairs} |")

    if not_staged:
        note = NOT_STAGED_NOTE + (HOOKS_COPIED_NOTE if any((log.eval.metadata or {}).get("hooks") for log in logs) else "")
        sections.extend(["", "### Not Staged", "", note, "", "| Eval variant | Not staged |", "|---|---|"])
        for task, paths in sorted(not_staged.items()):
            names = (_not_staged_name(path, not_staged_reasons[task]) for path in paths)
            sections.append(f"| {code_in_table(task)} | {', '.join(names)} |")
        if any(TURNED_OFF_REASON in reasons.values() for reasons in not_staged_reasons.values()):
            sections.extend(["", TURNED_OFF_NOTE])

    sections.extend(["", "### File Snapshots", ""])
    for path in sorted({path for path, _ in file_copies}):
        copies = [(contents, users) for (copy_path, contents), users in file_copies.items() if copy_path == path]
        for index, (contents, users) in enumerate(sorted(copies, key=lambda copy: sorted(copy[1])), 1):
            label = f" (copy {index})" if len(copies) > 1 else ""
            sections.extend([f"#### {code(path)}{label}", _used_by(users), ""])
            language = {
                ".md": "markdown",
                ".json": "json",
                ".jsonc": "jsonc",
                ".py": "python",
                ".yml": "yaml",
                ".yaml": "yaml",
            }.get(Path(path).suffix.lower(), "text")
            sections.extend([fenced(language, contents), ""])

    if permission_overlays:
        sections.extend(["### Harness Permission Overlays", ""])
        for (overlay, left_out), users in sorted(permission_overlays.items(), key=lambda item: sorted(item[1])):
            sections.extend([_used_by(users), "", fenced("json", overlay), ""])
            for key in left_out:
                sections.extend([(
                    f"Whitney's default overlay also allows {code(key)}. It is left out here, "
                    "because a check in the file tests the project's own rule for it."
                ), ""])

    if prompt_preambles:
        sections.extend(["### Evaluation Prompt Preambles", ""])
        for preamble, users in sorted(prompt_preambles.items(), key=lambda item: sorted(item[1])):
            sections.extend([_used_by(users), "", fenced("text", preamble), ""])

    return "\n".join(sections).rstrip() + "\n"


def _used_by(tasks: set[str]) -> str:
    return f"Used by: {', '.join(map(code, sorted(tasks)))}."


def _model_access_label(execution: str, access: dict | None, kilo_cli_model: str | None = None) -> str:
    """Where the harness's model connection came from, for the report; never the key itself.

    Docker runs are always served by the eval's Inspect model through the
    bridge, with its key's variable, its address if that isn't the provider's
    own, and the name Kilo was told alongside when they were recorded.
    Local runs use the named API key if one was given, else the global Kilo
    config (also true of local logs written before model_access was recorded).
    """
    if execution == "docker":
        label = ", ".join(["Inspect model (Docker bridge)", *_key_and_address(access or {})])
        return label + (f"; Kilo told {code_in_table(kilo_cli_model)}" if kilo_cli_model else "")
    if access and access.get("api_key_env"):
        return ", ".join(_key_and_address(access))
    if execution == "local":
        return "global Kilo config"
    return "unknown"


def _key_and_address(access: dict) -> list[str]:
    """The variable the key came from and the address called, as far as the log names them."""
    labels = {"api_key_env": "key from", "base_url": "base URL"}
    named = [f"{label} {code_in_table(access[name])}" for name, label in labels.items() if access.get(name)]
    in_the_config = "source" in access and "base_url" in access  # Whitney 0.3.0 gave a Docker run a source, and nothing else
    return [*named, f"address from the {plain(access['source'])}"] if in_the_config else named


def _row(label: str, cells: dict[str, Cell], variants: tuple[str, ...], others: list[str], neither: str) -> str:
    shown = [_cell(cells.get(v), neither) for v in variants] + [_delta(cells, other) for other in others]
    return f"| {label} | " + " | ".join(shown) + " |"


def _cell(cell: Cell | None, neither: str) -> str:
    if cell is None:
        return "—"
    text = f"{cell.passed}/{cell.passed + cell.failed}"
    return f"{text} ({cell.inconclusive} {neither})" if cell.inconclusive else text


def _delta(cells: dict[str, Cell], other: str) -> str:
    """Template minus the other variant, in percentage points."""
    a = cells.get(TEMPLATE_VARIANT, Cell()).rate
    b = cells.get(other, Cell()).rate
    return "—" if a is None or b is None else f"{(a - b) * 100:+.0f}%"
