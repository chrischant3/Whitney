"""Tries first the tests likeliest to catch a mutant, so mutation testing spends less time on the rest (#161).

mutmut runs a mutant's tests until one fails, in the same order for every mutant of a function. Most of a
function's mutants fall to the same few tests, so this remembers what caught the earlier ones and moves it
to the front. Only the order changes: a mutant still survives only when every test that reaches it has passed.

It also corrects two things mutmut's stats run gets wrong, which the order and the choice of tests rest on:
it times a test without its setup, and it credits a shared fixture's work to the first test that uses it.

`tests/conftest.py` registers this module as a plugin, because pytest doesn't call a conftest's own hooks for
a session-scoped fixture. The hooks do nothing outside mutmut's runs.
"""

import json
import os
from collections import defaultdict
from pathlib import Path

import pytest

# A test starts as if it had caught this many mutants in this many seconds. So one not tried yet goes ahead
# of one that takes over a second for each mutant it catches, and falls back if it keeps catching nothing.
FIRST_CATCHES = FIRST_SECONDS = 0.02

_record: Path | None = None  # what caught this function's mutants: {test: [mutants caught, seconds spent]}
_seconds: defaultdict[str, float] = defaultdict(float)  # by test, in this run
_caught_by: str | None = None
_shared: dict = {}  # the functions each shared fixture's setup reached


def _in_stats_run() -> bool:
    return os.environ.get("MUTANT_UNDER_TEST") == "stats"


def _read(record: Path) -> dict[str, tuple[float, float]]:
    """The record, or nothing if there isn't one or anything is wrong with it.

    pytest exits 3 on an error in a hook, which mutmut takes for a caught mutant, so nothing may get out of here.
    """
    try:
        entries = json.loads(record.read_text(encoding="utf-8")).items()
        return {test: (float(catches), float(seconds)) for test, (catches, seconds) in entries}
    except Exception:
        return {}


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items) -> None:
    """Order a mutant's tests by the mutants of its function each has caught per second; ties keep mutmut's order."""
    global _record
    function, _, number = os.environ.get("MUTANT_UNDER_TEST", "").rpartition("__mutmut_")
    if not number.isdigit():
        return
    _seconds.clear()  # mutmut forks each mutant's run from the process that ran its stats and clean runs
    _record = config.rootpath / "killers" / f"{function}.json"
    seen = _read(_record)

    def catches_per_second(item) -> float:
        catches, seconds = seen.get(item.nodeid, (0, 0))
        return (catches + FIRST_CATCHES) / (seconds + FIRST_SECONDS)

    items.sort(key=catches_per_second, reverse=True)


def pytest_runtest_logreport(report) -> None:
    global _caught_by
    if _record is None:
        return
    _seconds[report.nodeid] += report.duration
    if report.failed:
        _caught_by = report.nodeid


def pytest_sessionfinish() -> None:
    """Add this run to the record if a test caught the mutant. If none did, it says nothing about which to try first."""
    if _record is None or _caught_by is None:
        return
    seen = _read(_record)
    for test, seconds in _seconds.items():
        catches, before = seen.get(test, (0, 0))
        seen[test] = (catches + (test == _caught_by), before + seconds)
    _record.parent.mkdir(exist_ok=True)
    # Four mutants of one function can finish together. Replacing the file whole means a reader never sees
    # half of one; the last to finish wins, and losing another's count only makes the order a little worse.
    new = _record.with_suffix(f".{os.getpid()}")
    new.write_text(json.dumps(seen), encoding="utf-8")
    new.replace(_record)


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_makereport(item, call) -> None:
    """In mutmut's stats run, add a test's setup to the time of its call, the only part mutmut counts."""
    if _in_stats_run():
        _seconds[item.nodeid] += call.duration
        if call.when == "call":
            call.duration = _seconds[item.nodeid]


@pytest.hookimpl(wrapper=True)
def pytest_fixture_setup(fixturedef):
    """In mutmut's stats run, note which functions a shared fixture's setup reaches."""
    if fixturedef.scope == "function" or not _in_stats_run():
        return (yield)
    from mutmut.state import state

    reached = state()._stats
    before = set(reached)
    reached.clear()
    try:
        return (yield)
    finally:
        _shared[fixturedef] = set(reached)
        reached.update(before)


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_teardown(item) -> None:
    """In mutmut's stats run, credit a shared fixture's functions to every test that uses it, not just the first."""
    if _in_stats_run():
        from mutmut.state import state

        for fixture in item._request._fixture_defs.values():  # every one it used, asked for by name or not
            state()._stats.update(_shared.get(fixture, ()))
