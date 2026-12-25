"""For a measuring branch only: when each of mutmut's own pytest runs starts and ends, and what each clean test costs."""
import faulthandler, json, os, time

_tests = {}


def _phase():
    name = os.environ.get("MUTANT_UNDER_TEST")
    return None if name is None or "__mutmut_" in name else name or "clean"


def _mutant():
    name = os.environ.get("MUTANT_UNDER_TEST") or ""
    return name if "__mutmut_" in name else None


def pytest_sessionstart(session):
    session.config._started = time.time()
    if _mutant():  # where it is, every 8 seconds that it runs
        folder = session.config.rootpath / "stalls"
        folder.mkdir(exist_ok=True)
        session.config._stall = open(folder / f"{_mutant()}.txt", "w")
        faulthandler.dump_traceback_later(8, repeat=True, file=session.config._stall)
    _tests.clear()  # mutmut's own runs share one process


def pytest_report_teststatus(report):
    if _phase() in ("clean", "stats"):
        _tests.setdefault(report.nodeid, {})[report.when] = round(report.duration, 4)


def pytest_unconfigure(config):
    if _mutant() and hasattr(config, "_stall"):
        faulthandler.cancel_dump_traceback_later()
        config._stall.close()
        with open(config.rootpath / "when.jsonl", "a") as file:
            file.write(json.dumps([_mutant(), os.getpid(), config._started, time.time()]) + "\n")
    phase = _phase()
    if phase and hasattr(config, "_started") and not hasattr(config, "workerinput") and config.rootpath.name == "mutants":
        with open(config.rootpath / "phases.txt", "a") as file:
            file.write(json.dumps([phase, config._started, time.time(), len(_tests)]) + "\n")
        if _tests:
            (config.rootpath / f"times-{phase}.json").write_text(json.dumps(_tests))


def pytest_runtest_logreport(report):
    """In the whole suite's run, when each part of each test ran, and on which worker."""
    folder, worker = os.environ.get("SUITE_TIMES"), os.environ.get("PYTEST_XDIST_WORKER")
    if folder and worker:
        with open(os.path.join(folder, f"{worker}.jsonl"), "a") as file:
            file.write(json.dumps([report.nodeid, report.when, report.start, report.stop]) + "\n")
