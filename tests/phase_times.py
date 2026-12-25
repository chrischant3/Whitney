"""For a measuring branch only: when each of mutmut's own pytest runs starts and ends, and what each clean test costs."""
import json, os, time

_tests = {}


def _phase():
    name = os.environ.get("MUTANT_UNDER_TEST")
    return None if name is None or "__mutmut_" in name else name or "clean"


def pytest_sessionstart(session):
    session.config._started = time.time()
    _tests.clear()  # mutmut's own runs share one process


def pytest_report_teststatus(report):
    if _phase() in ("clean", "stats"):
        _tests.setdefault(report.nodeid, {})[report.when] = round(report.duration, 4)


def pytest_unconfigure(config):
    phase = _phase()
    if phase and hasattr(config, "_started") and not hasattr(config, "workerinput") and config.rootpath.name == "mutants":
        with open(config.rootpath / "phases.txt", "a") as file:
            file.write(json.dumps([phase, config._started, time.time(), len(_tests)]) + "\n")
        if _tests:
            (config.rootpath / f"times-{phase}.json").write_text(json.dumps(_tests))


def pytest_runtest_logreport(report):
    """Which tests failed, and why: check.py prints only how many."""
    if report.failed and os.environ.get("FAILED_TESTS") and "PYTEST_XDIST_WORKER" not in os.environ:
        with open(os.environ["FAILED_TESTS"], "a") as file:
            file.write(f"=== {report.nodeid} ({report.when})\n{report.longreprtext[-3000:]}\n")
