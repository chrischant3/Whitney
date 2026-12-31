"""Makes mutmut's runs quicker without changing what they find, but for one rare case (#161).

A mutant's tests: mutmut runs them until one fails, in the same order for every mutant of a function. Most of
a function's mutants fall to the same few tests, so this remembers what caught the earlier ones and moves it
to the front. Until then the quickest go first, by what the clean run found each takes with its setup. Only the
order changes: a mutant still survives only when every test that reaches it has passed.

A mutant's test that hangs: its time limit (pytest-timeout, 30 seconds) fails it once, and is off once a test has
failed at all. If the clean-up after that waits too, only mutmut's own limit is left, which can be over half an hour.
Here a hard stop ends the process first, and the mutant counts as caught. The rare case: a test that catches the
limit's failure and goes on for 10 seconds more could have passed, and left its mutant alive.

The stats run, which times each test and finds the functions it reaches: mutmut leaves a test's setup out of
its time, and credits a shared fixture's work to the first test that uses it. Both are put right here.

The clean run, of the unchanged code: mutmut runs the tests one at a time. Here the cores share them.

The forced-fail run, which checks that a broken function fails a test: mutmut runs the suite from the top until
one fails, and the first files hold tests that call no function of Whitney's. Here the tests that do go first.

All of them: Inspect draws each error's traceback for its log, with the code around every frame. That takes seconds
in mutmut's copies of Whitney's modules, tens of thousands of lines long, so here it leaves the code out.

`tests/conftest.py` registers this module as a plugin, because pytest doesn't call a conftest's own hooks for
a session-scoped fixture. The hooks do nothing outside mutmut's runs.
"""

import contextlib
import faulthandler
import importlib
import json
import os
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path
from typing import NoReturn

import pytest
from _pytest.main import pytest_runtestloop as run_tests_in_turn
from rich.traceback import Traceback

# A test starts as if it had caught this many mutants in the time it took in the clean run, and this many seconds
# more. So a quick one not tried yet goes ahead of one that takes over a second for each mutant it catches, a slow
# one doesn't, and any falls back if it keeps catching nothing.
FIRST_CATCHES = FIRST_SECONDS = 0.02
# How many seconds a mutant's test has to finish in, once it has failed or gone past its time limit, which covers its
# setup and teardown too.
CLEAN_UP = 10

_draw = Traceback.__init__
# Which of mutmut's runs this is: "stats", "" for the clean run, "fail", or a mutant's name. None outside mutmut.
_run: str | None = None
_record: Path | None = None  # what caught this function's mutants: {test: [mutants caught, seconds spent]}
_seconds: defaultdict[str, float] = defaultdict(float)  # by test, in this run
_failed: list[pytest.TestReport] = []  # in this run
_shared: dict = {}  # each shared fixture's setup: the functions it reached, and how long it took
_usual: defaultdict[str, float] = defaultdict(float)  # by test, what it took in the clean run, with all its setup


def _read(record: Path) -> dict[str, tuple[float, float]]:
    """The record, or nothing if there isn't one or anything is wrong with it.

    pytest exits 3 on an error in a hook, which mutmut takes for a caught mutant, so nothing may get out of here.
    """
    try:
        entries = json.loads(record.read_text(encoding="utf-8")).items()
        return {test: (float(catches), float(seconds)) for test, (catches, seconds) in entries}
    except Exception:
        return {}


def pytest_sessionstart(session) -> None:
    """Note which run this is, now, as a test can clear the environment. In mutmut's runs, draw a traceback with
    each frame's file and line but not its code, for files in mutmut's folder.

    To show a few lines of a file, rich copies the rest of it once for every line before them.
    """
    global _run
    _run = os.environ.get("MUTANT_UNDER_TEST")
    if _run is None:
        return
    folder = str(session.config.rootpath)

    def draw_without_code(self, *args, suppress=(), **options) -> None:
        _draw(self, *args, suppress=[*suppress, folder], **options)

    setattr(Traceback, "__init__", draw_without_code)


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items) -> None:
    """Order a mutant's tests by the mutants of its function each has caught per second; ties keep mutmut's order."""
    global _record
    if _run == "fail":
        from mutmut.state import state

        reach_a_function = set().union(*state().tests_by_mangled_function_name.values())
        items.sort(key=lambda item: item.nodeid not in reach_a_function)
        return
    function, _, number = (_run or "").rpartition("__mutmut_")
    if not number.isdigit():
        return
    _seconds.clear()  # mutmut forks each mutant's run from the process that did its own runs
    _failed.clear()
    _record = config.rootpath / "killers" / f"{function}.json"
    seen = _read(_record)

    def catches_per_second(item) -> float:
        catches, seconds = seen.get(item.nodeid, (0, 0))
        usual = round(_usual.get(item.nodeid, 0), 1)  # a smaller difference is chance
        return (catches + FIRST_CATCHES) / (seconds + usual + FIRST_SECONDS)

    items.sort(key=catches_per_second, reverse=True)


@pytest.hookimpl(tryfirst=True)
def pytest_runtestloop(session) -> bool | None:
    """In mutmut's clean run, give each core a share of the tests: this process one, and forked ones the rest.

    This process runs a share because mutmut forks every mutant's from it, so what its tests import is ready for
    them all. It reports a forked share's failures as its own.
    """
    if _run != "" or session.config.option.collectonly or session.testsfailed:
        return None
    if "inspect_ai" in sys.modules:
        # Inspect imports this for its first run in a process, thousands of modules with it. Once here is enough.
        with contextlib.suppress(ImportError):
            importlib.import_module("anthropic")
    own, *others = _shares(session.items)
    forked = []
    for share in others:
        found = tempfile.TemporaryFile("w+", encoding="utf-8")
        child = os.fork()
        if child == 0:
            _run_share(session, share, found)
        forked.append((child, share, found))
    session.items = own
    try:
        run_tests_in_turn(session)
    finally:
        ended = {child: os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) for child, _, _ in forked}
    hook = session.config.hook
    for child, share, found in forked:
        found.seek(0)
        outcome = json.loads(found.read() or f'"exit status {ended[child]}"')
        if isinstance(outcome, str):
            files = ", ".join(sorted({test.path.name for test in share}))
            session.shouldfail = f"the tests in {files} weren't finished: {outcome}"  # check.py shows only the end of it
            raise session.Failed(session.shouldfail)
        failures, usual = outcome
        _usual.update(usual)
        for failure in failures:
            report = hook.pytest_report_from_serializable(config=session.config, data=failure)
            hook.pytest_runtest_logreport(report=report)
    return True


def _shares(items) -> list[list]:
    """Deal the tests out to the cores by file, so that a file's fixtures are set up once: the longest file first,
    each to the share that has the least to do."""
    from mutmut.state import state

    recorded = state().duration_by_test
    files = defaultdict(list)
    for item in items:
        files[item.path].append(item)

    def seconds(tests) -> float:
        return sum(recorded.get(test.nodeid, 0) + 0.01 for test in tests)  # so tests with no time yet are shared too

    shares: list[list] = [[] for _ in range(os.cpu_count() or 1)]
    for tests in sorted(files.values(), key=seconds, reverse=True):
        min(shares, key=seconds).extend(tests)
    return shares


def _run_share(session, share, found) -> NoReturn:
    """Run some of the tests in this forked process, write down which failed and how long each took, and end the process.

    It writes only at the end, even if none failed, or why it stopped: an empty file means that it never got there.
    """
    try:
        try:
            capture = session.config.pluginmanager.getplugin("capturemanager")
            capture.stop_global_capturing()  # the file it captures into is shared with the other processes
            capture.start_global_capturing()
            session.items = share
            try:
                run_tests_in_turn(session)
            except session.Failed:  # mutmut asks for a stop at the first failure; any other stop has tests left to run
                if not _failed:
                    raise
            to_data = session.config.hook.pytest_report_to_serializable
            outcome = json.dumps([[to_data(config=session.config, report=report) for report in _failed], _usual])
        except BaseException as error:
            outcome = json.dumps(repr(error))
        found.write(outcome)
        found.flush()
    finally:
        os._exit(0)  # whatever happened: past here is the rest of mutmut's run, which is for its own process alone


def _set_hard_stop(seconds: float) -> None:
    """In a mutant's run, end this process if the test isn't over in time, with exit code 1, a caught mutant.

    faulthandler does that from a thread outside Python, whatever the test is stuck in. It writes every thread's
    traceback first, and very rarely that hangs or crashes instead. Neither counts as a mutant caught by mistake.
    """
    if _record is not None:
        with contextlib.suppress(Exception):  # an error in a hook would count as a caught mutant too
            faulthandler.dump_traceback_later(seconds, exit=True, file=2)


@pytest.hookimpl(tryfirst=True, optionalhook=True)
def pytest_timeout_set_timer(settings) -> None:
    _set_hard_stop(settings.timeout + CLEAN_UP)


@pytest.hookimpl(tryfirst=True, optionalhook=True)
def pytest_timeout_cancel_timer() -> None:
    if _record is not None:
        faulthandler.cancel_dump_traceback_later()


@pytest.hookimpl(trylast=True)
def pytest_exception_interact() -> None:
    """Set the hard stop again for a failed test's teardown: pytest and pytest-timeout both cancel it in this same hook."""
    _set_hard_stop(CLEAN_UP)


def pytest_runtest_logreport(report) -> None:
    if report.failed:
        _failed.append(report)
    if _record is not None:
        _seconds[report.nodeid] += report.duration
    elif _run == "":
        _usual[report.nodeid] += report.duration


def pytest_sessionfinish() -> None:
    """Add this run to the record if a test caught the mutant. If none did, it says nothing about which to try first."""
    if _record is None or not _failed:
        return
    seen = _read(_record)
    for test, seconds in _seconds.items():
        catches, before = seen.get(test, (0, 0))
        seen[test] = (catches + (test == _failed[-1].nodeid), before + seconds)
    _record.parent.mkdir(exist_ok=True)
    # Four mutants of one function can finish together. Replacing the file whole means a reader never sees
    # half of one; the last to finish wins, and losing another's count only makes the order a little worse.
    new = _record.with_suffix(f".{os.getpid()}")
    new.write_text(json.dumps(seen), encoding="utf-8")
    new.replace(_record)


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_makereport(item, call) -> None:
    """In mutmut's stats run, add a test's setup to the time of its call, the only part mutmut counts."""
    if _run == "stats":
        _seconds[item.nodeid] += call.duration
        if call.when == "call":
            call.duration = _seconds[item.nodeid]


@pytest.hookimpl(wrapper=True)
def pytest_fixture_setup(fixturedef):
    """In mutmut's stats and clean runs, note which functions a shared fixture's setup reaches, and how long it takes."""
    if fixturedef.scope == "function" or _run not in ("stats", ""):
        return (yield)
    from mutmut.state import state

    reached = state()._stats
    before = set(reached)
    reached.clear()
    start = time.perf_counter()
    try:
        return (yield)
    finally:
        _shared[fixturedef] = set(reached), time.perf_counter() - start
        reached.update(before)


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_teardown(item) -> None:
    """Put a shared fixture's setup down to every test that uses it, not just the first: in mutmut's stats run the
    functions it reached, and in the clean run the time it took, as any of them can be the first in a mutant's run."""
    if _run not in ("stats", ""):
        return
    from mutmut.state import state

    for fixture in item._request._fixture_defs.values():  # every one it used, asked for by name or not
        functions, seconds = _shared.get(fixture, ((), 0))
        state()._stats.update(functions)
        if _run == "":
            _usual[item.nodeid] += seconds  # twice for the first, which is near enough for a first guess
