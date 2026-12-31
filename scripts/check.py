"""Run the CONSTRAINTS.md checks for one stage of the work.

    python scripts/check.py fast    # after an edit: floor guard + secrets + deletes in tests (seconds)
    python scripts/check.py task --skip-mutation   # before handing work back: + tests (on every core), coverage
    python scripts/check.py task    # in CI on every pull request: the same + mutation of touched functions
    python scripts/check.py full    # + every mutant, the wheel installed in a venv, dependency vulnerabilities. GitHub does it in parts, weekly and on demand
    python scripts/check.py full --max-children 6   # the same with at most 6 mutmut workers, to spare memory
    python scripts/check.py mutation-shard --shard 2/4   # in CI: the 2nd of 4 shares of task's mutants, judged by...
    python scripts/check.py full-shard --shard 2/8 --times last-full-run   # on GitHub: the 2nd of 8 shares of full's mutants, judged by...
    python scripts/check.py mutation-merge --shards-dir shards   # ...this, which merges either kind of shard and judges them as task or full would
    python scripts/check.py equivalent-mutants > scripts/equivalent-mutants.txt   # after a full run, once each survivor is explained in CONSTRAINTS.md

`--skip-mutation` (task or full) runs everything except mutmut and prints a warning
in place of the mutation scores. It is the local default: mutation testing runs in CI
(decided 2026-12-18, #151), so a local run doesn't show the mutation floor or ratchet
hold; the pull request's Checks run does.

`task` judges the touched functions' mutants and the cached survivors fresh, and the rest
from mutmut's cache;
`full` reruns every mutant against the current tests, after deleting mutmut's map of which
tests reach which function so that mutmut rebuilds it. A new worktree starts warm
from a copy of the main checkout's mutants/ (CONSTRAINTS.md, "How to run").

CONSTRAINTS.md is the source of truth; this script mirrors it. The floor,
secrets and the rule on deletes in tests always block. The numbered checks warn until WARN_UNTIL, then block.
Ratchet values ("Measured, not yet enforced") are read from CONSTRAINTS.md.

Exit codes: 0 pass (warnings allowed), 1 a blocking check failed, 2 a tool
couldn't run.
"""

import argparse
import ast
import hashlib
import importlib.metadata
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
PYTHON = sys.executable
CONSTRAINTS = ROOT / "CONSTRAINTS.md"
# Survivors CONSTRAINTS.md explains as equivalent, each with its function's hash when listed (#161).
EQUIVALENT_MUTANTS = ROOT / "scripts" / "equivalent-mutants.txt"

WARN_UNTIL = date(2026, 11, 16)  # numbered checks block from this date (CONSTRAINTS.md, "Enforced with numbers")
CHANGED_LINE_COVERAGE = 80.0
TOUCHED_MUTATION_SCORE = 95.0
TEST_DIRECTORY = "tests/"  # a survivor in a function the diff didn't touch dies only to a changed test
RATCHET_TOLERANCE = 0.5  # percentage points
CACHED_SHARE_NOT_CHECKED = 0.05  # above this share of mutants left out, a cached score only warns
NO_MATCHING_MUTANTS = "Filtered for specific mutants, but nothing matches"  # mutmut 3.8's message
DELETE_HELPER = "deletes.py"  # in tests/: only it, and the tests of its guard, may use rmtree
MUTMUT_HOME_PREFIX = "check-mutmut-home-"
# What mutmut's .meta files hold for each mutant. The rest is for each function, and the same in every shard that ran.
BY_MUTANT = ("exit_code_by_key", "type_check_error_by_key", "durations_by_key", "estimated_durations_by_key")
# Defaults that follow HOME; one set to a folder in the real HOME would take mutmut's tests there.
FOLLOW_HOME = ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME")
# What `git log` is told when gitleaks reads history, so that no commit can hide a file from it: every file as text, whatever
# .gitattributes or a NUL byte makes of it, and not as a converter there makes it; what a merge changed itself, which `git log -p` leaves out (--remerge-diff needs
# git 2.35); and without gitleaks' own --diff-filter, which drops a symlink that a file replaces.
GITLEAKS_HISTORY = "--log-opts=--full-history --all --text --no-textconv --remerge-diff"

PASS, WARN, FAIL, ERROR = "pass", "warn", "FAIL", "ERROR"


def mutation_score(statuses: Iterable[str]) -> float | None:
    """Percent of mutants caught: (killed + timeout) / all except segfaults and skips.

    A segfault says the test process crashed under the mutant, which is
    evidence of neither a good nor a bad test, so it's left out. "no tests"
    counts as not caught. None if nothing is left to score.
    """
    statuses = [s for s in statuses if s not in ("segfault", "skipped")]
    if not statuses:
        return None
    return 100.0 * sum(s in ("killed", "timeout") for s in statuses) / len(statuses)


def mutant_statuses(listing: str) -> dict[str, str]:
    """Mutant name -> status, from `mutmut results --all true`'s "    <name>: <status>" lines."""
    return dict(line.strip().rsplit(": ", 1) for line in listing.splitlines() if ": " in line)


def touched_function_prefixes(path: Path, lines: set[int], src_root: Path = SRC) -> set[str]:
    """mutmut mutant-name prefixes for the functions in `path` that contain any of `lines`."""
    parts = path.relative_to(src_root).with_suffix("").parts
    # mutmut names a package's __init__.py mutants after the package itself.
    module = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
    prefixes = set()
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _spans(node, lines):
            prefixes.add(f"{module}.x_{node.name}__mutmut_")
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and _spans(item, lines):
                    prefixes.add(f"{module}.xǁ{node.name}ǁ{item.name}__mutmut_")
    return prefixes


def every_function_prefix(src_root: Path) -> set[str]:
    """mutmut mutant-name prefixes for every function under `src_root`, whether or not mutmut makes mutants of it."""
    prefixes = set()
    for path in src_root.rglob("*.py"):
        every_line = set(range(1, len(path.read_text(encoding="utf-8").splitlines()) + 1))
        prefixes |= touched_function_prefixes(path, every_line, src_root)
    return prefixes


def mutmut_patterns(prefixes: Iterable[str]) -> list[str]:
    """`mutmut run` arguments that select every mutant of the functions with these name prefixes.

    mutmut 3.8 matches each argument against mutant names with fnmatch, whole name only, so a
    prefix plus `*` selects that function's mutants and nothing in another module. It also
    matches each argument containing `*` against function names (a prefix without its
    `__mutmut_`) to choose the tests of its clean run; when none match it runs the whole suite,
    which took most of the stage's time. So each function also gets `*` plus its name: that
    matches the function itself and, since every mutant name ends in `__mutmut_<n>`, no mutant.
    """
    functions = {prefix.removesuffix("__mutmut_") for prefix in prefixes}
    return sorted({f"{prefix}*" for prefix in prefixes} | {f"*{function}" for function in functions})


def read_equivalents(text: str) -> dict[str, str]:
    """scripts/equivalent-mutants.txt as {mutant name: its function's hash}; `#` lines and blank lines are skipped.

    Raises:
        ValueError: a line isn't a name and a hash, naming the line.
    """
    listed = {}
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        fields = line.split()
        if len(fields) != 2:
            raise ValueError(f"line {number}: expected a mutant name and a hash, got {line.strip()!r}")
        listed[fields[0]] = fields[1]
    return listed


def src_files_changed_since(commit: str | None, root: Path) -> set[str] | None:
    """The files under src/ that differ between `commit` and the working tree, committed or not;
    None if there is no commit or git can't say, as when the commit isn't in this clone."""
    if not commit:
        return None
    result = subprocess.run(["git", "-C", str(root), "diff", "--name-only", commit, "--", "src/"],
                            capture_output=True, text=True)
    return set(result.stdout.split()) if result.returncode == 0 else None


def _source_files(mutant: str) -> set[str]:
    """The files under src/ a mutant's module can be: whitney.cli is src/whitney/cli.py or src/whitney/cli/__init__.py."""
    module = Path("src", *mutant.rpartition("__mutmut_")[0].rpartition(".")[0].split("."))
    return {module.with_suffix(".py").as_posix(), (module / "__init__.py").as_posix()}


def shard_units(prefixes: Iterable[str], survivors: Iterable[str]) -> list[str]:
    """What `task` mutates, as units to deal out to shards (#161): each touched function's prefix,
    then each cached survivor outside those functions, whose own function's unit already covers it."""
    prefixes = sorted(prefixes)
    return prefixes + sorted(s for s in survivors if not any(s.startswith(p) for p in prefixes))


def unit_seconds(units: list[str], took: dict[str, float]) -> dict[str, float]:
    """How long each unit took when mutmut last ran it, from each mutant's seconds; one with no time yet counts as an
    average function."""
    functions = defaultdict(float)
    for mutant, seconds in took.items():
        functions[mutant.rpartition("__mutmut_")[0] + "__mutmut_"] += seconds
    average = sum(functions.values()) / max(len(functions), 1)
    return {unit: functions.get(unit, took.get(unit, average)) for unit in units}


def shard_share(units: list[str], shard: int, shards: int, seconds: dict[str, float] | None = None) -> list[str]:
    """Shard `shard` of `shards`' units (shards count from 1): the longest unit first, each to the shard with the least
    to do, by the units' `seconds`. Without them each shard gets every shards-th."""
    seconds = seconds or dict.fromkeys(units, 0)
    shares: list[list[str]] = [[] for _ in range(shards)]
    for unit in sorted(units, key=seconds.__getitem__, reverse=True):
        min(shares, key=lambda share: (sum(map(seconds.__getitem__, share)), len(share))).append(unit)
    return shares[shard - 1]


def _shard_set_problem(records: list[dict]) -> str | None:
    """Why these shard records aren't one whole run: shards 1 to N once each, from one cache; None if they are."""
    counts = {r["of"] for r in records}
    if len(counts) != 1:
        return "the shards disagree on how many there are"
    numbers = sorted(r["shard"] for r in records)
    if numbers != list(range(1, counts.pop() + 1)):
        return f"expected shards 1 to {records[0]['of']}, found {', '.join(map(str, numbers))}"
    caches = sorted({str(r.get("cache")) for r in records})
    if len(caches) != 1:
        return f"the shards started from different caches: {', '.join(caches)}"
    return None


def _mutant_list_problem(listed: dict[str, dict[str, set[str]]]) -> str | None:
    """Why a full run's shards don't agree on which mutants there are, or None: a mutant left out would only raise the score.

    `listed` is each shard's mutants, by the source file they are in. mutmut has every shard list all of them,
    and writes a list for each file in src/ while pyproject.toml excludes none. A mutant that every shard leaves out
    isn't seen here, and wouldn't be in one unsplit run either.
    """
    files = {(Path("src") / path.relative_to(SRC)).as_posix() for path in SRC.rglob("*.py")}
    first = min(listed, default=None)
    for shard, mutants in sorted(listed.items()):
        if files != set(mutants):
            return f"{shard}'s lists of mutants don't match the files in src/: {', '.join(sorted(files ^ set(mutants))[:5])}"
        for file in sorted(files):
            if mutants[file] != listed[first][file]:
                return f"{first} and {shard} list different mutants in {file}"
    return None


def owns(units: Iterable[str], name: str) -> bool:
    """Whether mutant `name` is in these units: a touched function's (prefix ending `__mutmut_`) or a survivor's own."""
    return any(name.startswith(u) if u.endswith("__mutmut_") else name == u for u in units)


def installed_requirements(distributions: Iterable) -> list[str]:
    """`name==version` for each installed distribution, once each, leaving out editable installs.

    An editable install is this repo's own source, not a published package to look up. Every
    copy of its name is left out, since an editable install can also leave an egg-info folder
    in src/ that records no direct_url.json.
    """
    distributions = list(distributions)
    editable = set()
    for dist in distributions:
        direct_url = dist.read_text("direct_url.json")
        if direct_url and json.loads(direct_url).get("dir_info", {}).get("editable"):
            editable.add(dist.metadata["Name"].lower())
    pins = {}
    for dist in distributions:
        name = dist.metadata["Name"].lower()
        if name not in editable:
            pins.setdefault(name, f"{name}=={dist.version}")
    return sorted(pins.values())


def _spans(node: ast.AST, lines: set[int]) -> bool:
    start = min([node.lineno, *(d.lineno for d in getattr(node, "decorator_list", []))])
    return any(start <= n <= node.end_lineno for n in lines)


def read_ratchets(text: str) -> dict[str, float]:
    """Metric -> recorded percentage, from the rows of CONSTRAINTS.md with only a percentage in the second cell.

    A metric with a second row anywhere in the file is left out: which row is the recorded one
    isn't known, and the other could be a lower bar.
    """
    rows = [cells for row in text.splitlines() if len(cells := [c.strip() for c in row.strip().strip("|").split("|")]) >= 2]
    times = Counter(cells[0] for cells in rows)
    return {
        cells[0]: float(m.group(1))
        for cells in rows
        if times[cells[0]] == 1 and (m := re.fullmatch(r"(\d+(?:\.\d+)?)%", cells[1]))
    }


def ratchet_holds(today: float, recorded: float, tolerance: float = RATCHET_TOLERANCE) -> bool:
    """True unless today's value fell more than `tolerance` points below the recorded one."""
    return today >= recorded - tolerance


def mutmut_env(home: str, environ: dict[str, str]) -> dict[str, str]:
    """The environment `mutmut run` gets: the caller's, with HOME at `home` and nothing else pointing into the real one.

    A mutant can hand the code under test the caller's environment, and a test's
    teardown then acts on the real HOME; one such run deleted a developer's files
    (issue #175). The tests guard their teardowns; this keeps the real HOME out of
    reach if one is missed.
    """
    return {**{k: v for k, v in environ.items() if k not in FOLLOW_HOME}, "HOME": home}


def scannable_git(environ: dict[str, str]) -> dict[str, str]:
    """`environ` with two of the person's own git settings overruled, for the git that gitleaks runs.

    gitleaks finds nothing in a diff in colour, and reads nothing at all once git has warned
    that it will change a file's line ends.
    """
    first = int(environ.get("GIT_CONFIG_COUNT") or 0)
    settings = {"GIT_CONFIG_COUNT": str(first + 2)}
    for n, name in enumerate(("color.diff", "core.safecrlf"), first):
        settings |= {f"GIT_CONFIG_KEY_{n}": name, f"GIT_CONFIG_VALUE_{n}": "false"}
    return {**environ, **settings}


def top_level(folder: Path) -> set[str]:
    """The names directly in `folder`; empty if it can't be read."""
    try:
        return set(os.listdir(folder))
    except OSError:
        return set()


def rmtree_lines(source: str) -> list[int]:
    """The lines of a Python file that use or import an `rmtree`; a mention in text or a comment isn't one."""
    return sorted({
        node.lineno
        for node in ast.walk(ast.parse(source))
        if (isinstance(node, ast.Attribute) and node.attr == "rmtree") or (isinstance(node, ast.alias) and node.name == "rmtree")
    })


def _run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, **kwargs)


class Checks:
    """Runs checks, records outcomes, and prints a summary."""

    def __init__(
        self, base: str, today: date, run=None, mutants: Path | None = None, max_children: int | None = None,
        equivalents: dict[str, str] | None = None, equivalents_text: str | None = None,
    ) -> None:
        """`run` runs a command in the repo root, as `_run` does, and `mutants` is mutmut's
        folder; tests pass stand-ins for both. `max_children` caps mutmut's workers; None
        leaves mutmut its default of one per core."""
        self.base = base
        self.max_children = max_children
        self.run = run or _run
        self.mutants = mutants or ROOT / "mutants"
        self.equivalents_error = None
        if equivalents is None:
            if equivalents_text is None and EQUIVALENT_MUTANTS.is_file():
                equivalents_text = EQUIVALENT_MUTANTS.read_text(encoding="utf-8")
            try:
                equivalents = read_equivalents(equivalents_text or "")
            except ValueError as e:  # reported where the list is used, so `fast` and the tests still run
                self.equivalents_error, equivalents = f"{EQUIVALENT_MUTANTS.relative_to(ROOT)} {e}", {}
        self.equivalents = equivalents
        self.numbered_outcome = WARN if today < WARN_UNTIL else FAIL
        self.results: list[tuple[str, str, str]] = []

    def record(self, name: str, outcome: str, detail: str = "") -> None:
        self.results.append((name, outcome, detail))
        print(f"[{outcome}] {name}" + (f": {detail}" if detail else ""), flush=True)

    def numbered(self, name: str, ok: bool, detail: str) -> None:
        self.record(name, PASS if ok else self.numbered_outcome, detail)

    def exit_code(self) -> int:
        outcomes = {o for _, o, _ in self.results}
        return 2 if ERROR in outcomes else 1 if FAIL in outcomes else 0

    # fast ---------------------------------------------------------------

    def floor(self) -> None:
        result = _run([PYTHON, str(ROOT / "scripts" / "floor_guard.py"), "--base", self.base])
        outcome = {0: PASS, 1: FAIL}.get(result.returncode, ERROR)
        self.record("floor guard", outcome, (result.stdout + result.stderr).strip() if outcome != PASS else "")

    def secrets(self) -> None:
        """Scan with gitleaks all of history, what `git add` staged, what changed since, and new files.

        gitleaks can't be told to read an uncommitted file as text, so a key in one that git calls
        binary is found only once it's committed; the floor guard flags a new .gitattributes, which
        can make git call any file so. gitleaks' own rules leave out some files by name, such as
        images and lock files.
        """
        def gitleaks(kind: str, *args: str) -> list[str]:
            # Without --ignore-gitleaks-allow a comment hides a key, and the floor guard lets CONSTRAINTS.md and its own files name that comment.
            return ["gitleaks", kind, "--redact", "--no-banner", "--no-color", "--ignore-gitleaks-allow", "--exit-code", "1", *args]

        untracked = _run(["git", "ls-files", "--others", "--exclude-standard", "-z"]).stdout.split("\0")
        scans = [
            ("history", [gitleaks("git", GITLEAKS_HISTORY, ".")]),
            # --pre-commit reads `git diff`, which leaves out what is staged; neither sees a file git doesn't track.
            ("uncommitted", [gitleaks("git", "--pre-commit", "."), gitleaks("git", "--staged", ".")]),
            ("untracked", [gitleaks("dir", f"./{f}") for f in untracked if f]),
        ]
        for label, commands in scans:
            outcome, detail = PASS, ""
            for command in commands:
                result = _run(command, env=scannable_git(dict(os.environ)))
                # When the git that gitleaks runs fails, or warns, gitleaks says ERR, finds nothing in what it didn't read, and exits 0.
                failed = [line for line in result.stderr.splitlines() if re.search(r"\bERR\b", line)]
                if result.returncode != 0 or failed:
                    outcome = FAIL if result.returncode == 1 else ERROR
                    said = (failed or result.stderr.strip().splitlines()[-1:] or [""])[0]
                    detail = f"{said}; to see where: {shlex.join(command)} -v"
                    break
            self.record(f"secrets ({label})", outcome, detail)

    def test_deletes(self, tests: Path = ROOT / "tests") -> None:
        """Only tests/deletes.py and its own tests may use rmtree; its remove_tree makes a test say why it ignores errors (#175)."""
        found = []
        for path in sorted(tests.rglob("*.py")):
            name = path.relative_to(tests).as_posix()
            if name in (DELETE_HELPER, f"test_{DELETE_HELPER}"):
                continue
            try:
                found += [f"{name}:{line}" for line in rmtree_lines(path.read_text(encoding="utf-8"))]
            except (SyntaxError, ValueError):
                found.append(f"{name}: can't be read as Python")
        detail = f"use remove_tree from tests/{DELETE_HELPER}, not rmtree: {', '.join(found)}" if found else ""
        self.record("test deletes", FAIL if found else PASS, detail)

    # task ---------------------------------------------------------------

    def tests_and_coverage(self) -> float | None:
        """Run the whole suite on every core under coverage; return the project's line coverage in percent.

        `-n auto` is only here: mutmut runs its own workers, so its pytest runs don't get it.
        pytest-cov combines the xdist workers' coverage into one coverage.xml.
        """
        result = self.run(
            [PYTHON, "-m", "pytest", "-q", "-n", "auto", "--cov=whitney", "--cov-report=xml:coverage.xml"]
        )
        if result.returncode != 0:
            self.record("tests", FAIL, result.stdout.strip().splitlines()[-1] if result.stdout else result.stderr[-300:])
            return None
        self.record("tests", PASS, result.stdout.strip().splitlines()[-1])
        # The terminal report rounds to whole percent; the XML has the exact rate.
        rate = re.search(r'<coverage[^>]*\bline-rate="([\d.]+)"', (ROOT / "coverage.xml").read_text())
        return 100.0 * float(rate.group(1)) if rate else None

    def changed_line_coverage(self) -> None:
        result = _run(
            [PYTHON, "-m", "diff_cover.diff_cover_tool", "coverage.xml", f"--compare-branch={self.base}",
             "--include-untracked", f"--fail-under={CHANGED_LINE_COVERAGE}"]
        )
        summary = next((l for l in result.stdout.splitlines() if l.startswith(("Coverage:", "No lines"))), "")
        if result.returncode not in (0, 1):
            self.record("changed-line coverage", ERROR, result.stderr.strip()[-300:])
        else:
            self.numbered(f"changed-line coverage ≥ {CHANGED_LINE_COVERAGE:.0f}%", result.returncode == 0, summary)

    def mutation(self, ratchets: dict[str, float], prefixes: set[str], stage: str, rerun_survivors: bool = True) -> None:
        """Run mutmut for `stage`, then judge the touched functions and the project ratchet.

        `full` reruns every mutant against the current tests. `task` reruns the mutants of the
        functions named by `prefixes`, and every mutant the cache says survived, so its project
        score comes from mutmut's cache: those fresh results plus every other mutant's last one.
        A cached survivor is rerun wherever it is because a new or stronger test can kill it
        without the diff touching its function, as a pull request that only adds tests does.
        A cached kill isn't rerun: only `full` measures a test that got weaker. When
        `rerun_survivors` is False, because the diff changes nothing under tests/, `task` leaves
        them out: a survivor in a touched function is rerun as one of its mutants anyway, and one
        elsewhere can only die to a changed test. Rerunning 109 of them took ten minutes (#161).
        """
        # With any name given, mutmut reruns every mutant it selects; with none it keeps every
        # cached verdict, so a weaker test would never be measured. "*" selects every mutant
        # and, for mutmut's clean run, every test.
        survivors = self._cached_survivors() if stage == "task" and rerun_survivors else []
        selection = [*mutmut_patterns(prefixes), *survivors] if stage == "task" else ["*"]
        if stage == "full":
            # mutmut 3.8.1 adds a test to its map of which tests reach which function only when
            # the test is new, so an existing test that starts reaching a function is never run
            # against that function's mutants. Deleting the map makes mutmut rebuild all of it.
            (self.mutants / "mutmut-stats.json").unlink(missing_ok=True)
        if selection:
            selected = "every mutant" if stage == "full" else f"{len(prefixes)} touched functions and {len(survivors)} cached survivors"
            if not self._run_mutmut(selection, stage, selected):
                return
        elif stage == "task" and not rerun_survivors:
            self.record("mutation run", PASS, "skipped: no function touched and nothing under tests/ changed; the scores come from the cache")
        self.judge_mutation(ratchets, prefixes, cached=stage == "task")

    def _run_mutmut(self, selection: list[str], stage: str, selected: str, label: str = "") -> bool:
        """`mutmut run` on `selection`, recording what that is, as `selected` says it, and for how long; False if it failed."""
        cap = ["--max-children", str(self.max_children)] if self.max_children else []
        self._drop_stale_copies()
        real_home = Path.home()
        before = top_level(real_home)
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix=MUTMUT_HOME_PREFIX, ignore_cleanup_errors=True) as home:
            run = self.run([PYTHON, "-m", "mutmut", "run", *cap, *selection], env=mutmut_env(home, dict(os.environ)))
        # So a slow run can be read (#161): it is either the mutants selected or mutmut's fixed work.
        self.record("mutation run", PASS, f"{label}{selected} selected; mutmut ran for {time.monotonic() - started:.1f}s")
        self._judge_real_home(real_home, before, top_level(real_home), label)
        output = run.stdout + run.stderr
        # mutmut stops with an AssertionError when no mutant matches the selection, as when the
        # touched functions have no mutants. In task there is nothing to judge then; in full,
        # no mutants at all means mutmut found nothing to mutate, which is a broken setup.
        no_mutants_touched = run.returncode != 0 and stage == "task" and NO_MATCHING_MUTANTS in output
        if run.returncode != 0 and not no_mutants_touched:
            self.record("mutation testing", ERROR, output.strip()[-300:])
            return False
        return True

    def _drop_stale_copies(self) -> None:
        """Delete the copies in mutants/src/ that aren't Python, so mutmut copies them in again.

        It copies a file only when mutants/ doesn't have it, and remakes only the Python ones, so a
        Dockerfile changed since the last run would be tested as that run left it (#225). The .meta
        files are mutmut's verdicts, not copies.
        """
        for path in list((self.mutants / "src").rglob("*")):
            if path.is_file() and path.suffix not in (".py", ".meta"):
                path.unlink()

    def judge_mutation(self, ratchets: dict[str, float], prefixes: set[str], cached: bool, measured: bool = True) -> None:
        """Judge the project ratchet and the touched functions from mutmut's results in mutants/.

        `measured` is False when nothing ran mutmut: mutants/ is then the cache as the last full run
        left it, so a project score that holds is that run's figure, and only a warning here.
        """
        results = self.run([PYTHON, "-m", "mutmut", "results", "--all", "true"])
        if results.returncode != 0:
            self.record("mutation results", ERROR, (results.stdout + results.stderr).strip()[-300:])
            return
        statuses = mutant_statuses(results.stdout)
        self._project_mutation_ratchet(statuses, ratchets, cached=cached, measured=measured)
        self._touched_mutation_score(statuses, prefixes)

    def mutation_shard(self, prefixes: set[str], shard: int, shards: int, rerun_survivors: bool = True) -> None:
        """Run mutmut on shard `shard` of `shards`' share of what `task` would mutate, for `merge_mutation_shards`."""
        survivors = self._cached_survivors() if rerun_survivors else []
        self._run_shard("task", shard_units(prefixes, survivors), self._seconds_in(self.mutants), self._cache_commit(), shard, shards)

    def full_shard(self, shard: int, shards: int, times: Path | None = None) -> None:
        """Run mutmut on shard `shard` of `shards`' share of every function in src/, for `merge_mutation_shards`.

        From scratch, as `full` is: a verdict already in mutants/ would stand for any mutant that no shard ran, and
        mutmut would keep an old map of which tests reach which function.
        `times` is an earlier full run's mutants/, kept somewhere else, and says only how long each function took.
        """
        if self.mutants.exists():
            self.record("mutation run", ERROR, f"a full run's shard starts from scratch, and {self.mutants} is there already")
            return
        commit = self.run(["git", "rev-parse", "HEAD"]).stdout.strip()
        took = self._seconds_in(times) if times else {}
        self._run_shard("full", sorted(every_function_prefix(SRC)), took, f"none, at {commit}", shard, shards)

    def _run_shard(self, stage: str, everything: list[str], took: dict[str, float], cache: str | None, shard: int, shards: int) -> None:
        """Run mutmut on shard `shard`'s share of the units in `everything`, dealt by the seconds each mutant `took`, and
        say in mutants/shard.json which units those are, and which `cache` it started from. Judges nothing (#161)."""
        split = [shard_share(everything, k, shards, unit_seconds(everything, took)) for k in range(1, shards + 1)]
        units = split[shard - 1]
        if took:  # a shard with other times, as from another full run of the commit, or other survivors splits the work differently
            cache = f"{cache} dealt as {hashlib.sha256(json.dumps(split).encode()).hexdigest()[:12]}"
        self.mutants.mkdir(parents=True, exist_ok=True)
        # "ran" because a shard dealt nothing leaves mutants/ as the cache had it: old function hashes, no new functions.
        record = {"shard": shard, "of": shards, "units": units, "ran": bool(units), "cache": cache}
        if stage == "full":
            record["full"] = True
        (self.mutants / "shard.json").write_text(json.dumps(record))
        label = f"shard {shard}/{shards}: "
        if not units:
            self.record("mutation run", PASS, f"{label}nothing to run")
            return
        functions = [u for u in units if u.endswith("__mutmut_")]
        survivors = [u for u in units if not u.endswith("__mutmut_")]
        selected = f"{len(functions)} touched functions and {len(survivors)} cached survivors"
        if stage == "full":
            by = "the last full run's times" if took else "number: no earlier times"
            selected = f"{len(functions)} functions (shared out by {by})"
        self._run_mutmut([*mutmut_patterns(functions), *survivors], stage, selected, label)

    def merge_mutation_shards(self, shard_dirs: list[Path]) -> bool:
        """Write mutants/src's .meta files from the shards' own, each mutant's verdict and times from the shard
        that ran it; the rest are the cache's, which every shard started from. False if a shard is missing its record.

        A full run's shards started from no cache, so there it is also False if they don't list the same mutants, or
        have no list for a file in src/, or if a mutant has no verdict. What else a pull request starts from is kept
        too: one shard's stats, as each timed every test, and what caught each function's mutants (tests/mutmut_runs.py)."""
        if not shard_dirs:
            self.record("mutation shards", ERROR, "no shard results to merge")
            return False
        records = {}
        for folder in shard_dirs:
            record = folder / "shard.json"
            if not record.is_file():
                self.record("mutation shards", ERROR, f"{folder.name} has no shard.json, so which mutants it ran is unknown")
                return False
            records[folder] = json.loads(record.read_text())
        problem = _shard_set_problem(list(records.values()))
        if problem:
            self.record("mutation shards", ERROR, problem)
            return False
        merged: dict[Path, dict] = {}
        listed: dict[str, dict[str, set[str]]] = {folder.name: {} for folder in shard_dirs if records[folder]["ran"]}
        # Each file's .meta is built on the first shard's copy, so a shard that ran mutmut, which wrote every file afresh, goes first.
        for folder in sorted(shard_dirs, key=lambda f: (not records[f]["ran"], f.name)):
            units = records[folder]["units"]
            for meta in sorted((folder / "src").rglob("*.meta")):
                data = json.loads(meta.read_text(encoding="utf-8"))
                kept = merged.setdefault(meta.relative_to(folder), data)
                listed.setdefault(folder.name, {})[meta.relative_to(folder).with_suffix("").as_posix()] = set(data["exit_code_by_key"])
                mine = {mutant for mutant in data["exit_code_by_key"] if owns(units, mutant)}
                for field in BY_MUTANT:
                    kept.setdefault(field, {}).update({m: value for m, value in data.get(field, {}).items() if m in mine})
        full = any(record.get("full") for record in records.values())  # as `main` asks it
        problem = _mutant_list_problem(listed) if full else None
        if problem:
            self.record("mutation shards", ERROR, problem)
            return False
        for relative, data in merged.items():
            (self.mutants / relative).parent.mkdir(parents=True, exist_ok=True)
            (self.mutants / relative).write_text(json.dumps(data), encoding="utf-8")
        if not full:
            return True
        for folder in shard_dirs:
            if (folder / "killers").is_dir():  # none if it caught nothing
                shutil.copytree(folder / "killers", self.mutants / "killers", dirs_exist_ok=True)
        shutil.copy(shard_dirs[0] / "mutmut-stats.json", self.mutants)  # last: mutation-full.yml takes it to mean all is merged
        verdicts = {mutant: code for data in merged.values() for mutant, code in data["exit_code_by_key"].items()}
        without = sorted(mutant for mutant, code in verdicts.items() if code is None)
        if without:
            self.record("mutation shards", ERROR, f"{len(without)} of {len(verdicts)} mutants have no result: {', '.join(without[:5])}")
        return not without

    def _judge_real_home(self, real_home: Path, before: set[str], after: set[str], label: str = "") -> None:
        """Say whether the real HOME's top level came through mutmut's run whole (issue #175)."""
        gone = sorted(before - after)
        if gone:
            shown = ", ".join(gone[:10]) + (f" and {len(gone) - 10} more" if len(gone) > 10 else "")
            self.record("real HOME kept", ERROR, f"{label}{len(gone)} of {len(before)} entries at the top of {real_home} went during mutmut's run: {shown}")
        else:
            self.record("real HOME kept", PASS, f"{label}mutmut ran with a HOME of its own; all {len(before)} entries at the top of {real_home} are still there")

    def _cached_survivors(self) -> list[str]:
        """The mutants mutmut's cache says survived or no test reached, less the known equivalent ones
        whose function is unchanged since they were listed; none if the cache can't be read.

        No test can kill an equivalent mutant, so rerunning it on every pull request buys nothing;
        the weekly `full` still runs it. A listed mutant whose function changed has a new hash and is
        rerun, and the out-of-date entries are named so the list can be written again.
        """
        results = self.run([PYTHON, "-m", "mutmut", "results", "--all", "true"])
        if results.returncode != 0:
            return []
        statuses = mutant_statuses(results.stdout)
        survivors = sorted(name for name, status in statuses.items() if status in ("survived", "no tests"))
        if self.equivalents_error:
            self.record("equivalent mutants list", ERROR, self.equivalents_error)
        if not self.equivalents:
            return survivors
        listed = {name for name in survivors if name in self.equivalents and self._function_hash(name) == self.equivalents[name]}
        # The hashes compared are the restored cache's, from before mutmut regenerates, so they can't see a
        # function changed since the last full run; the file it is in can. Unknown means none is left out.
        changed = src_files_changed_since(self._cache_commit(), ROOT)
        moved = {name for name in listed if changed is None or _source_files(name) & changed}
        known = listed - moved
        why = "git couldn't say what changed" if changed is None else "their file changed"
        self.record("known equivalent mutants", PASS, f"{len(known)} left out of the rerun ({EQUIVALENT_MUTANTS.relative_to(ROOT)})"
                    + (f"; {len(moved)} rerun because {why} since the cached full run" if moved else ""))
        stale = sorted(set(self.equivalents) - listed)
        if stale:
            self.record("equivalent mutants list", WARN,
                        f"{len(stale)} entries are out of date (their function changed, or they no longer survive): "
                        f"{', '.join(stale[:5])}; check them against CONSTRAINTS.md, then rewrite the list with "
                        "`python scripts/check.py equivalent-mutants` after a full run")
        return [name for name in survivors if name not in known]

    def _function_hash(self, mutant: str) -> str | None:
        """The hash mutmut's .meta records for the function `mutant` belongs to; None if it has none."""
        module, _, function = mutant.rpartition("__mutmut_")[0].rpartition(".")
        return (self._function_hashes(module) or {}).get(function)

    def _seconds_in(self, mutants: Path) -> dict[str, float]:
        """How long each mutant took when mutmut last ran it, from its results in `mutants`, in the same order for every shard."""
        took = {}
        for meta in sorted((mutants / "src").rglob("*.meta")):
            durations = json.loads(meta.read_text(encoding="utf-8")).get("durations_by_key", {})
            took.update({mutant: seconds for mutant, seconds in durations.items() if seconds})
        return took

    def _cache_commit(self) -> str | None:
        """The commit mutmut's cache in mutants/ was built from (mutmut-stats.json); None if it doesn't say."""
        try:
            return json.loads((self.mutants / "mutmut-stats.json").read_text(encoding="utf-8")).get("git_commit")
        except (OSError, ValueError):
            return None

    def print_equivalents(self) -> bool:
        """Print each cached survivor and its function's hash, the format of scripts/equivalent-mutants.txt."""
        results = self.run([PYTHON, "-m", "mutmut", "results", "--all", "true"])
        if results.returncode != 0:
            print((results.stdout + results.stderr).strip()[-300:], file=sys.stderr)
            return False
        survivors = sorted(n for n, s in mutant_statuses(results.stdout).items() if s in ("survived", "no tests"))
        for name in survivors:
            digest = self._function_hash(name)
            if digest is None:  # no .meta for its module: it couldn't be told apart from a changed function
                print(f"left out: {name} has no function hash in mutants/", file=sys.stderr)
            else:
                print(f"{name} {digest}")
        return True

    def _touched_mutation_score(self, statuses: dict[str, str], prefixes: set[str]) -> None:
        """Judge the touched functions' mutants against TOUCHED_MUTATION_SCORE.

        A touched function with no mutants is named, not judged. mutmut hashes in its .meta
        only the functions it made mutants of, so a hashed function with no mutant under its
        prefix means the prefix is wrong, and that is an error rather than a pass.
        """
        name = f"mutation score (touched functions) ≥ {TOUCHED_MUTATION_SCORE:.0f}%"
        without_mutants = []
        for prefix in sorted(prefixes):
            function = prefix.removesuffix("__mutmut_")
            module, _, key = function.rpartition(".")
            hashed = self._mutated_functions(module)
            if hashed is None:
                self.record("mutation testing", ERROR, f"mutmut has no record of {module}, so the prefix for {function} is wrong")
                return
            has_mutants = any(n.startswith(prefix) for n in statuses)
            if key in hashed and not has_mutants:
                self.record("mutation testing", ERROR, f"mutmut made mutants of {function} but none match {prefix}*")
                return
            if not has_mutants:
                without_mutants.append(function)
        touched = [s for n, s in statuses.items() if any(n.startswith(p) for p in prefixes)]
        score = mutation_score(touched)
        if score is None:
            reason = f"no mutants in the touched functions: {', '.join(without_mutants)}" if prefixes else "no touched functions"
            self.record(name, PASS, reason)
            return
        survivors = sorted(n for n, s in statuses.items() if s in ("survived", "no tests") and any(n.startswith(p) for p in prefixes))
        detail = f"{score:.1f}% of {len(touched)} mutants" + (
            f"; survivors include {', '.join(survivors[:5])} (see `mutmut show <name>`)" if survivors else ""
        ) + (f"; no mutants in {', '.join(without_mutants)}" if without_mutants else "")
        self.numbered(name, score >= TOUCHED_MUTATION_SCORE, detail)

    def _mutated_functions(self, module: str) -> set[str] | None:
        """The functions mutmut made mutants of in `module`, from its .meta; None if it has none."""
        hashes = self._function_hashes(module)
        return None if hashes is None else set(hashes)

    def _function_hashes(self, module: str) -> dict[str, str] | None:
        """{function: hash} for `module` from its .meta; None if it has none."""
        path = self.mutants / "src" / Path(*module.split("."))
        for meta in (path.with_name(path.name + ".py.meta"), path / "__init__.py.meta"):
            if meta.is_file():
                return json.loads(meta.read_text(encoding="utf-8")).get("hash_by_function_name", {})
        return None

    def _recorded(self, metric: str, ratchets: dict[str, float]) -> float | None:
        """The figure CONSTRAINTS.md records for `metric`. None is an error, so a check never goes missing without a word."""
        if metric not in ratchets:
            self.record(f"{metric.lower()} must not fall", ERROR,
                        f"CONSTRAINTS.md needs one row for `{metric}`, with only a percentage in its second cell")
        return ratchets.get(metric)

    def _project_mutation_ratchet(self, statuses: dict[str, str], ratchets: dict[str, float], cached: bool, measured: bool = True) -> None:
        """Judge the project mutation score against its ratchet.

        A cached score is still enforced, not just reported: every result in it is one mutmut
        measured, so a fall in it is a finding until `full` measures otherwise. Mutants mutmut
        has not checked since their function changed have no result yet, so they are left out
        of a cached score and counted. When more than CACHED_SHARE_NOT_CHECKED of them are left
        out, or there are no results at all, a score that holds is only a warning.
        """
        recorded = self._recorded("Mutation score (project)", ratchets)
        if recorded is None:
            return
        name = "mutation score (project, cached; run `check.py full` to refresh)" if cached else "mutation score (project)"
        not_checked = sum(s == "not checked" for s in statuses.values()) if cached else 0
        project = mutation_score(s for s in statuses.values() if not (cached and s == "not checked"))
        if project is None:
            if cached:
                self.record(f"{name} must not fall", WARN, "no cached mutation results; run `check.py full`")
            else:
                self.record(f"{name} must not fall", ERROR, "mutmut reported no results")
            return
        detail = f"{project:.1f}% (recorded {recorded:.1f}%)" + (f"; {not_checked} not checked, left out" if not_checked else "")
        holds = ratchet_holds(project, recorded)
        if holds and not_checked > CACHED_SHARE_NOT_CHECKED * len(statuses):
            covered = len(statuses) - not_checked
            self.record(f"{name} must not fall", WARN,
                        f"{detail}; cached score covers {covered} of {len(statuses)} mutants; run `check.py full`")
            return
        if holds and not measured:
            self.record(f"{name} must not fall", WARN, f"{detail}; nothing was mutated in this run, so this is the last full run's figure")
            return
        self.numbered(f"{name} must not fall", holds, detail)

    def touched_prefixes(self) -> set[str]:
        """mutmut mutant-name prefixes of the src/ functions the diff since the merge base touches."""
        sys.path.insert(0, str(ROOT / "scripts"))
        from floor_guard import collect

        diff = collect(self.base)
        if diff is None:
            self.record("touched functions", ERROR, f"git couldn't compare with {self.base}, so which functions to judge isn't known")
            return set()
        lines_by_file: dict[str, set[int]] = {}
        for line in diff[0]:
            if line.file.startswith("src/") and line.file.endswith(".py"):
                lines_by_file.setdefault(line.file, set()).add(line.line)
        prefixes = set()
        for file, lines in lines_by_file.items():
            if (ROOT / file).is_file():
                prefixes |= touched_function_prefixes(ROOT / file, lines)
        return prefixes

    def tests_changed(self) -> bool:
        """Whether the diff since the merge base changes anything under tests/; True if git can't say."""
        sys.path.insert(0, str(ROOT / "scripts"))
        from floor_guard import collect

        diff = collect(self.base)
        if diff is None:
            return True
        added, removed, deleted = diff
        return any(f.startswith(TEST_DIRECTORY) for f in {line.file for line in added + removed} | set(deleted))

    def coverage_ratchet(self, total: float | None, ratchets: dict[str, float]) -> None:
        if total is not None and (recorded := self._recorded("Project coverage", ratchets)) is not None:
            self.numbered("project coverage must not fall", ratchet_holds(total, recorded), f"{total:.1f}% (recorded {recorded:.1f}%)")

    # full ---------------------------------------------------------------

    def installed_package(self) -> None:
        """Run the tests that install the built wheel in a temporary venv (tests/test_packaging.py).

        They are marked `packaging` and left out of the default run, which builds the wheel
        and reads its contents but doesn't install it.
        """
        result = self.run([PYTHON, "-m", "pytest", "-q", "-m", "packaging", "tests/test_packaging.py"])
        outcome = {0: PASS, 1: FAIL}.get(result.returncode, ERROR)
        last = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else result.stderr.strip()[-300:]
        self.record("installed package", outcome, last)

    def dependencies(self, distributions: Iterable | None = None) -> None:
        """Scan the installed distributions for advisories at high or above, with no severity, or for malware.

        OSV gives most malware no severity, and one that is missing can't be said to be low.
        The list is built in-process rather than from `pip freeze`, which a uv venv may not have.
        An empty list is an error: osv-scanner would otherwise fail on it, or a later version pass it.
        """
        requirements_list = installed_requirements(importlib.metadata.distributions() if distributions is None else distributions)
        if not requirements_list:
            self.record("dependency vulnerabilities", ERROR, "found no installed distributions to scan")
            return
        with tempfile.TemporaryDirectory() as tmp:
            requirements = Path(tmp) / "requirements.txt"
            requirements.write_text("\n".join(requirements_list) + "\n")
            # --no-resolve: an installed environment is already the full transitive set.
            result = self.run(["osv-scanner", "scan", "--no-resolve", "-L", f"requirements.txt:{requirements}"])
        if result.returncode not in (0, 1):
            self.record("dependency vulnerabilities", ERROR, result.stderr.strip()[-300:])
            return
        found = re.search(r"\((\d+) Critical, (\d+) High, \d+ Medium, \d+ Low, (\d+) Unknown\)", result.stdout)
        if result.returncode == 1 and not found:
            self.record("dependency vulnerabilities", ERROR, "osv-scanner found vulnerabilities, but its summary has changed and check.py can't read "
                        "how severe they are; run osv-scanner on requirements.lock, and bring Checks.dependencies up to date")
            return
        critical, high, unknown = map(int, found.groups()) if found else (0, 0, 0)
        malware = sorted(set(re.findall(r"\bMAL-[\w-]+", result.stdout)))
        count = max(critical + high + unknown, len(malware))  # malware can have a low score
        detail = f"{count} found" if count else "none"
        if malware:
            detail += f", malware: {', '.join(malware)}"
        elif unknown:
            detail += f" ({unknown} with no severity, which can hide a high one)"
        self.numbered("dependency vulnerabilities (high or above)", count == 0, detail)


def _at_least_one(text: str) -> int:
    number = int(text)
    if number < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, not {number}")
    return number


def _shard(text: str) -> tuple[int, int]:
    shard, _, shards = text.partition("/")
    if not (shard.isdigit() and shards.isdigit() and 1 <= int(shard) <= int(shards)):
        raise argparse.ArgumentTypeError(f"must be K/N with K from 1 to N, not {text}")
    return int(shard), int(shards)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("stage", choices=("fast", "task", "full", "mutation-shard", "full-shard", "mutation-merge", "equivalent-mutants"))
    p.add_argument("--base", default="origin/main", help="branch the change will merge into")
    p.add_argument("--skip-mutation", action="store_true",
                   help="task or full: run everything except mutation testing, and warn that it was skipped")
    p.add_argument(
        "--max-children", type=_at_least_one, default=None,
        help="at most this many mutmut workers (default: one per core); fewer keep a laptop responsive",
    )
    p.add_argument("--shard", type=_shard, metavar="K/N", help="mutation-shard or full-shard: run the Kth of N shares of task's or full's mutants")
    p.add_argument("--times", type=Path, help="full-shard: an earlier full run's mutants/, moved elsewhere, to share the functions out by how long each took")
    p.add_argument("--shards-dir", type=Path, help="mutation-merge: the folder holding each shard's results, mutation-shard-*/")
    args = p.parse_args(argv)
    if args.stage in ("mutation-shard", "full-shard") and args.shard is None:
        p.error(f"{args.stage} needs --shard K/N")
    if args.stage == "mutation-merge" and args.shards_dir is None:
        p.error("mutation-merge needs --shards-dir")
    return args


def main(argv: list[str] | None = None) -> int:
    """Run the named stage and return the exit code."""
    args = parse_args(argv)
    checks = Checks(args.base, date.today(), max_children=args.max_children)
    ratchets = read_ratchets(CONSTRAINTS.read_text(encoding="utf-8"))

    if args.stage == "equivalent-mutants":  # prints the list, so no check results after it
        return 0 if checks.print_equivalents() else 2
    # The sharded stages (#161) are the mutation part of `task` or `full`, split across CI jobs; the
    # floor, secrets, tests and coverage run in a job of their own.
    if args.stage == "mutation-shard":
        checks.mutation_shard(checks.touched_prefixes(), *args.shard, rerun_survivors=checks.tests_changed())
    elif args.stage == "full-shard":
        checks.full_shard(*args.shard, times=args.times)
    elif args.stage == "mutation-merge":
        shards = sorted(p for p in args.shards_dir.iterdir() if p.is_dir() and p.name.startswith("mutation-shard-"))
        if checks.merge_mutation_shards(shards):
            records = [json.loads((s / "shard.json").read_text()) for s in shards if (s / "shard.json").is_file()]
            full, ran = (any(r.get(key) for r in records) for key in ("full", "ran"))
            checks.judge_mutation(ratchets, checks.touched_prefixes(), cached=not full, measured=ran)
    else:
        _run_stage(checks, args, ratchets)
    code = checks.exit_code()
    print({0: "\nchecks: pass", 1: "\nchecks: blocked", 2: "\nchecks: a tool couldn't run"}[code])
    return code


def _run_stage(checks: "Checks", args: argparse.Namespace, ratchets: dict[str, float]) -> None:
    """fast, task or full."""
    checks.floor()
    checks.secrets()
    checks.test_deletes()
    if args.stage in ("task", "full"):
        total = checks.tests_and_coverage()
        checks.changed_line_coverage()
        checks.coverage_ratchet(total, ratchets)
        if args.skip_mutation:
            checks.record("mutation testing", WARN, "skipped (--skip-mutation); the mutation scores weren't judged")
        else:
            checks.mutation(ratchets, checks.touched_prefixes(), args.stage, rerun_survivors=checks.tests_changed())
    if args.stage == "full":
        checks.installed_package()
        checks.dependencies()


if __name__ == "__main__":
    sys.exit(main())
