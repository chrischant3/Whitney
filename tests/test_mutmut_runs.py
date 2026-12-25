"""What makes mutmut's runs quicker, and that it changes nothing they find (tests/mutmut_runs.py, #161).

Each test here runs a small suite in a pytest of its own, as mutmut runs a mutant's tests: in the order
mutmut gives them, stopping at the first failure. MUTANT_UNDER_TEST names the mutant, and the suite's
tests fail for the mutants they are written to catch.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
# The small suites use none of pytest's add-ons, and start in half the time without them.
ENV = os.environ | {"PYTHONPATH": str(TESTS), "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTHON_CPU_COUNT": "4"}
CORES = 4 if sys.version_info >= (3, 13) else os.cpu_count()  # older versions of Python ignore PYTHON_CPU_COUNT
CONFTEST = 'pytest_plugins = ["mutmut_runs"]\n'  # as in tests/conftest.py
# Each test notes that it ran, takes its time, and fails if it is one of those that catch the mutant.
SUITE = """
import os, time
from pathlib import Path
import pytest

def ran(name, seconds=0, catches=()):
    with open("ran.txt", "a") as file:
        file.write(name + " ")
    time.sleep(seconds)
    assert not os.environ.get("MUTANT_UNDER_TEST", "").endswith(tuple(f"__mutmut_{n}" for n in catches))

def test_a(): ran("a")
def test_b(): ran("b")
def test_c(): ran("c", catches=(1, 2, 3))
def test_d(): ran("d", catches=(4,))
"""


@pytest.fixture
def suite(tmp_path):
    """Run the suite for one mutant; return its exit code and the tests that ran, in order."""
    (tmp_path / "conftest.py").write_text(CONFTEST)
    (tmp_path / "test_it.py").write_text(SUITE)

    def run(mutant: str | None, *names: str, files=("test_it.py",)) -> tuple[int, str]:
        (tmp_path / "ran.txt").write_text("")
        env = {k: v for k, v in ENV.items() if k != "MUTANT_UNDER_TEST"}
        if mutant is not None:
            env["MUTANT_UNDER_TEST"] = mutant
        tests = [f"test_it.py::test_{name}" for name in names] or files
        command = [sys.executable, "-m", "pytest", "--rootdir=.", "-x", "-q", "-p", "no:cacheprovider", *tests]
        result = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
        assert "INTERNALERROR" not in result.stdout + result.stderr
        run.printed.append(result.stdout)
        return result.returncode, (tmp_path / "ran.txt").read_text().strip()

    run.folder, run.printed = tmp_path, []
    return run


def test_the_test_that_caught_a_functions_last_mutant_is_tried_first_on_its_next(suite):
    assert suite("whitney.cli.x_parser__mutmut_1") == (1, "a b c")
    assert suite("whitney.cli.x_parser__mutmut_2") == (1, "c")


def test_every_test_still_runs_before_a_mutant_survives(suite):
    suite("whitney.cli.x_parser__mutmut_1")

    code, ran = suite("whitney.cli.x_parser__mutmut_9")

    assert code == 0
    assert sorted(ran.split()) == ["a", "b", "c", "d"]


def test_a_mutant_only_another_test_catches_is_still_caught(suite):
    suite("whitney.cli.x_parser__mutmut_1")

    code, ran = suite("whitney.cli.x_parser__mutmut_4")

    assert code == 1
    assert ran.endswith("d")


def test_what_caught_one_functions_mutants_does_not_change_anothers_order(suite):
    suite("whitney.cli.x_parser__mutmut_1")

    assert suite("whitney.cli.x_parse__mutmut_2") == (1, "a b c")


@pytest.mark.parametrize("run", [None, "stats", "list_all_tests"], ids=["plain", "stats", "listing"])
def test_a_run_with_no_mutant_keeps_the_order_it_was_given_and_records_nothing(suite, run):
    assert suite(run, "d", "b", "a", "c") == (0, "d b a c")
    assert not (suite.folder / "killers").exists()


DRAWS_A_TRACEBACK = """
import os
from rich.console import Console
from rich.traceback import Traceback

def test_it():
    console = Console(width=1000)  # so a long folder name doesn't break "in test_it" over two lines
    with console.capture() as drawn:
        try:
            1 / 0
        except ZeroDivisionError:
            console.print(Traceback(width=None, suppress=["/elsewhere"]))
    assert "in test_it" in drawn.get() and "ZeroDivisionError" in drawn.get()
    assert ("1 / 0" in drawn.get()) == (os.environ.get("MUTANT_UNDER_TEST") is None)
"""


@pytest.mark.parametrize("run", [None, "stats", "", "whitney.cli.x_parser__mutmut_9"], ids=["plain", "stats", "clean", "mutant"])
def test_a_traceback_drawn_in_mutmuts_runs_leaves_out_the_code(suite, run):
    """Or drawing it goes through mutmut's copy of the module, tens of thousands of lines, once for every frame."""
    (suite.folder / "test_draws.py").write_text(DRAWS_A_TRACEBACK)

    code, _ = suite(run, files=["test_draws.py"])

    assert code == 0, suite.printed


# What ends a mutant's test that its time limit doesn't.


@pytest.fixture
def limits(suite):
    """Give the suite's tests a time limit and a hard stop, both in seconds, for the 30 and 40 of a real run."""
    def set_to(limit: float, stop: float) -> None:
        (suite.folder / "conftest.py").write_text(CONFTEST + f"import mutmut_runs, time\nmutmut_runs.CLEAN_UP = {stop - limit}\n")
        (suite.folder / "pytest.ini").write_text(f"[pytest]\naddopts = -p pytest_timeout --timeout={limit}\n")

    return set_to


WAITS = """
import pytest, time
from test_it import ran

def waits():
    ran("waits")
    time.sleep(8)
    ran("was_not_stopped")

def test_that_cleans_up_after_its_time_limit():
    try:
        time.sleep(8)
    finally:
        waits()

@pytest.fixture
def waits_in_teardown():
    yield
    waits()

def test_that_fails_before_its_teardown(waits_in_teardown):
    assert False
"""


@pytest.mark.parametrize("test", ["test_that_cleans_up_after_its_time_limit", "test_that_fails_before_its_teardown"])
def test_a_mutant_whose_test_waits_when_nothing_is_left_to_end_it_is_stopped_and_counts_as_caught(suite, limits, test):
    """mutmut's own limit is 15 times what all the function's tests take, so one such mutant took 35 minutes of a full run."""
    limits(1, stop=3)
    (suite.folder / "test_waits.py").write_text(WAITS)

    assert suite("whitney.agent.x__output__mutmut_16", files=[f"test_waits.py::{test}"]) == (1, "waits")


def test_a_test_that_goes_past_its_time_limit_still_has_time_to_clean_up(suite, limits):
    """Or a process that its teardown should have ended is left running."""
    limits(1, stop=3)
    (suite.folder / "test_slow.py").write_text("""
import pytest, time
from test_it import ran

@pytest.fixture
def tidies_up():
    yield
    time.sleep(0.3)
    ran("tidied")

def test_slow(tidies_up): time.sleep(8)
""")

    assert suite("whitney.agent.x__output__mutmut_16", files=["test_slow.py"]) == (1, "tidied")


def test_the_hard_stop_is_for_each_test_and_not_for_the_whole_run(suite, limits):
    """Or a mutant that no test catches would count as caught."""
    limits(9, stop=1.5)
    (suite.folder / "test_slow.py").write_text("import time\n" + "".join(f"def test_{n}(): time.sleep(0.6)\n" for n in range(3)))
    with (suite.folder / "conftest.py").open("a") as conftest:
        conftest.write("def pytest_sessionfinish(): time.sleep(1.7)\n")  # after the last test

    assert suite("whitney.cli.x_parser__mutmut_9", files=["test_slow.py"])[0] == 0


def test_a_test_with_a_longer_time_limit_of_its_own_has_a_later_hard_stop(suite, limits):
    limits(1, stop=1.5)
    (suite.folder / "test_slow.py").write_text("import pytest, time\n@pytest.mark.timeout(9)\ndef test_slow(): time.sleep(2)\n")

    assert suite("whitney.cli.x_parser__mutmut_9", files=["test_slow.py"])[0] == 0


@pytest.mark.parametrize("run", [None, "stats", "", "fail"], ids=["plain", "stats", "clean", "forced fail"])
def test_a_run_of_the_unchanged_code_has_no_hard_stop(suite, limits, run):
    limits(9, stop=0.5)
    names = [f"test_slow{n}.py" for n in range(CORES if run == "" else 1)]  # one for each process the clean run is shared between
    for name in names:
        (suite.folder / name).write_text("import time\ndef test_slow(): time.sleep(1)\n")

    assert suite(run, files=names)[0] == 0


# The clean run, which mutmut starts with MUTANT_UNDER_TEST empty.


MANY = """
import os
from pathlib import Path
import pytest

Path("mutmut").write_text(str(os.getpid()))  # the process that collects the tests, which mutants are forked from

@pytest.mark.parametrize("n", range(3))
def test_many(n):
    with open(f"process-{os.getpid()}", "a") as file:
        file.write(f"{Path(__file__).stem}-{n} ")
"""


def test_the_clean_run_shares_the_files_between_the_cores_and_runs_each_test_once(suite):
    names = [f"test_file{n}" for n in range(CORES * 2)]
    for name in names:
        (suite.folder / f"{name}.py").write_text(MANY)

    code, _ = suite("", files=[f"{name}.py" for name in names])

    assert code == 0
    ran = {path.name: path.read_text().split() for path in suite.folder.glob("process-*")}
    assert sorted(sum(ran.values(), [])) == sorted(f"{name}-{n}" for name in names for n in range(3))
    assert len(ran) == CORES
    for tests in ran.values():  # a file's tests stay together and in order, so they share its fixtures
        assert tests == [f"{name}-{n}" for name in dict.fromkeys(t.rpartition("-")[0] for t in tests) for n in range(3)]
    # It runs a share too, so what the tests import is ready for every mutant.
    assert f"process-{(suite.folder / 'mutmut').read_text()}" in ran


def test_what_inspect_loads_for_its_first_run_is_loaded_before_the_clean_run_is_shared_out(suite):
    """Or every share would load it at the same time, and its first Inspect run come close to the time limit."""
    (suite.folder / "inspect_ai.py").touch()
    (suite.folder / "anthropic.py").touch()
    for name in ("test_one.py", "test_two.py"):
        (suite.folder / name).write_text("import sys, inspect_ai\ndef test_it(): assert 'anthropic' in sys.modules\n")

    assert suite("", files=["test_one.py", "test_two.py"])[0] == 0


@pytest.fixture
def clean_run(suite):
    """Do a clean run in which one test does `body`, in mutmut's own process or in the last one forked; return its exit code."""
    def run(body: str, forked: bool) -> int:
        # With no times yet, the files with the most tests go first, a file to each core.
        others = [f"test_others{n}.py" for n in range(CORES - 1 if forked else 0)]
        for name in others:
            (suite.folder / name).write_text("def test_a(): pass\ndef test_b(): pass\n")
        (suite.folder / "test_broken.py").write_text(f"import os, pytest\nMUTMUT = os.getpid()\n\ndef test_broken(request): {body}\n")
        code, _ = suite("", files=[*others, "test_broken.py"])
        return code

    return run


@pytest.mark.parametrize("forked", [False, True], ids=["in mutmut's process", "in a forked one"])
def test_a_test_that_fails_in_the_clean_run_stops_mutmut_and_is_named(suite, clean_run, forked):
    assert clean_run("assert 'left' == 'right'", forked) == 1
    assert "FAILED test_broken.py::test_broken - AssertionError: assert 'left' == 'right'" in suite.printed[-1]


@pytest.mark.parametrize("forked", [False, True], ids=["in mutmut's process", "in a forked one"])
def test_a_test_whose_teardown_fails_in_the_clean_run_stops_mutmut_and_is_named(suite, clean_run, forked):
    assert clean_run("request.addfinalizer(lambda: 1 / 0)", forked) == 1
    assert "ERROR test_broken.py::test_broken - ZeroDivisionError" in suite.printed[-1]


def test_a_test_that_fails_only_in_a_forked_process_is_not_clean(suite, clean_run):
    """mutmut forks a process for each mutant, so such a test would seem to catch every one it is run for."""
    assert clean_run("assert os.getpid() == MUTMUT, 'this process is forked'", forked=True) == 1
    assert "FAILED test_broken.py::test_broken - AssertionError: this process is forked" in suite.printed[-1]


@pytest.mark.parametrize("ends, why", [("os._exit(0)", "exit status 0"), ("os._exit(3)", "exit status 3"),
                                       ("os.kill(os.getpid(), 9)", "exit status -9"), ("pytest.exit('enough')", "Exit('enough')"),
                                       ("raise type('Unspeakable', (KeyboardInterrupt,), {'__repr__': None})", "exit status 0")])
def test_a_test_that_ends_its_process_in_the_clean_run_does_not_pass_for_clean(suite, clean_run, ends, why):
    assert clean_run(ends, forked=True) == 1
    assert f"the tests in test_broken.py weren't finished: {why}" in suite.printed[-1]


@pytest.mark.parametrize("forked", [False, True], ids=["in mutmut's process", "in a forked one"])
def test_a_clean_run_that_stops_early_does_not_pass_for_clean_though_no_test_failed(clean_run, forked):
    assert clean_run("request.session.shouldfail = 'out of time'", forked) == 1


def test_a_slow_test_that_catches_mutants_does_not_keep_out_a_quick_one_not_tried_yet(suite):
    (suite.folder / "test_it.py").write_text(SUITE + '\ndef test_slow(): ran("slow", seconds=1.2, catches=(1, 2, 3))\n')

    assert suite("whitney.cli.x_parser__mutmut_1", "slow", "a", "c") == (1, "slow")
    assert suite("whitney.cli.x_parser__mutmut_2", "slow", "a", "c") == (1, "a c")
    assert suite("whitney.cli.x_parser__mutmut_3", "slow", "a", "c") == (1, "c")


def test_quick_tests_that_never_catch_anything_give_way_to_a_slower_one_that_does(suite):
    (suite.folder / "test_it.py").write_text(SUITE + '\ndef test_slower(): ran("slower", seconds=0.3, catches=(1, 2))\n')

    assert suite("whitney.cli.x_parser__mutmut_1", "a", "b", "slower") == (1, "a b slower")
    assert suite("whitney.cli.x_parser__mutmut_2", "a", "b", "slower") == (1, "slower")


@pytest.mark.parametrize("damage", [
    b"", b'{"test_it.py::test_c": [1,', b"\xff",  # can't be read
    b"[]", b"null", b'{"test_it.py::test_c": [1]}', b'{"test_it.py::test_c": [1, null]}',  # read, but isn't a record
    b'{"test_it.py::test_c": {"catches": 1, "seconds": 2}}',
])
def test_a_damaged_record_is_ignored_and_never_counts_as_catching_a_mutant(suite, damage):
    suite("whitney.cli.x_parser__mutmut_1")
    [record] = (suite.folder / "killers").iterdir()
    record.write_bytes(damage)

    assert suite("whitney.cli.x_parser__mutmut_9") == (0, "a b c d")
    assert suite("whitney.cli.x_parser__mutmut_2") == (1, "a b c")


def test_a_test_whose_setup_catches_a_mutant_is_remembered_too(suite):
    (suite.folder / "test_it.py").write_text(SUITE + """
@pytest.fixture
def broken():
    ran("broken", catches=(1, 2))

def test_uses_it(broken): pass
""")

    assert suite("whitney.cli.x_parser__mutmut_1", "a", "uses_it") == (1, "a broken")
    assert suite("whitney.cli.x_parser__mutmut_2", "a", "uses_it") == (1, "broken")


# What mutmut's own stats run records, through mutmut's own runner.

STATS_SUITE = """
import time
import pytest
from mutmut.stats import record_trampoline_hit

def calls(name):  # what mutmut's wrapper around a function does when a test reaches it
    record_trampoline_hit(name, caller=None)

@pytest.fixture
def slow_setup():
    time.sleep(0.5)

@pytest.fixture(scope="module")
def shared():
    calls("whitney.shared.x_f")

@pytest.fixture(scope="session")
def shared_by_all():
    calls("whitney.shared_by_all.x_f")

@pytest.fixture(scope="module")
def shared_by_name():
    calls("whitney.shared_by_name.x_f")

@pytest.fixture(scope="session")
def shared_with_one_that_clears_its_environment():
    calls("whitney.shared_by_cleared.x_f")

def test_slow_setup(slow_setup): pass
def test_quick(): calls("whitney.quick.x_f")
def test_first(shared): calls("whitney.first.x_f")
def test_second(shared): pass
def test_third(shared_by_all): pass
def test_fourth(shared_by_all): pass
def test_fifth(request): request.getfixturevalue("shared_by_name")
def test_sixth(request): request.getfixturevalue("shared_by_name")
def test_seventh(shared_with_one_that_clears_its_environment): pass
def test_eighth(shared_with_one_that_clears_its_environment, monkeypatch): monkeypatch.delenv("MUTANT_UNDER_TEST")
"""
RUN_STATS = """
import json
from mutmut.mutation.trampoline import set_mutant_under_test
from mutmut.runners.harness import PytestRunner
from mutmut.state import state
set_mutant_under_test("stats")
assert PytestRunner().run_stats(tests=[]) == 0
tests = {name: sorted(found) for name, found in state().tests_by_mangled_function_name.items()}
print("STATS" + json.dumps([state().duration_by_test, tests]))
"""


def _run_in_a_project(folder: Path, suite: str, code: str, other_suite: str = "") -> str:
    """Run `code` in a project that mutmut can test, whose tests are `suite` (and `other_suite`); return what it printed."""
    tests = folder / "mutants" / "tests"
    tests.mkdir(parents=True)
    (tests / "conftest.py").write_text(CONFTEST)
    (tests / "test_it.py").write_text(suite)
    (tests / "test_other.py").write_text(other_suite)
    (folder / "src").mkdir()
    (folder / "pyproject.toml").write_text('[tool.mutmut]\nsource_paths = ["src/"]\npytest_add_cli_args_test_selection = ["tests/"]\n')
    result = subprocess.run([sys.executable, "-c", code], cwd=folder, env=ENV,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


@pytest.fixture
def stats(tmp_path) -> tuple[dict[str, float], dict[str, list[str]]]:
    """How long mutmut thinks each test takes, and which tests it thinks reach each function."""
    printed = _run_in_a_project(tmp_path, STATS_SUITE, RUN_STATS)
    return json.loads(printed.split("STATS", 1)[1].splitlines()[0])


# To check that a broken function fails a test, mutmut runs the whole suite until one does.
FORCED_FAIL_SUITE = """
import os
from mutmut.stats import record_trampoline_hit

def ran(name):
    with open("ran.txt", "a") as file:
        file.write(name + " ")

def test_a_script(): ran("script")
def test_a_document(): ran("document")
def test_a_function():
    ran("function")
    record_trampoline_hit("whitney.cli.x_parser", caller=None)
    assert os.environ["MUTANT_UNDER_TEST"] != "fail"
"""
RUN_FORCED_FAIL = """
from mutmut.mutation.trampoline import set_mutant_under_test
from mutmut.runners.harness import PytestRunner
runner = PytestRunner()
set_mutant_under_test("stats")
assert runner.run_stats(tests=[]) == 0
open("mutants/ran.txt", "w").close()
set_mutant_under_test("fail")
assert runner.run_forced_fail() == 1
"""


def test_the_forced_fail_run_starts_with_the_tests_that_reach_a_function(tmp_path):
    _run_in_a_project(tmp_path, FORCED_FAIL_SUITE, RUN_FORCED_FAIL)

    assert (tmp_path / "mutants" / "ran.txt").read_text() == "function "


# mutmut runs its stats and clean runs in the process it then forks each mutant's from.
RUN_AS_MUTMUT_DOES = """
import json, os
from mutmut.mutation.trampoline import set_mutant_under_test
from mutmut.runners.harness import PytestRunner
runner = PytestRunner()
tests = [f"tests/test_it.py::test_{name}" for name in ("a", "b", "slow_at_first")]
set_mutant_under_test("stats")
assert runner.run_stats(tests=tests) == 0
set_mutant_under_test("")
assert runner.run_tests(mutant_name=None, tests=tests) == 0
ran = []
for number in (1, 2):
    open("mutants/ran.txt", "w").close()
    set_mutant_under_test(f"whitney.cli.x_parser__mutmut_{number}")
    child = os.fork()
    if child == 0:
        os._exit(runner.run_tests(mutant_name=None, tests=tests))
    assert os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 1
    ran.append(open("mutants/ran.txt").read())
print("\\nRAN" + json.dumps(ran))
"""


def test_what_a_test_took_in_mutmuts_own_runs_does_not_count_against_it_for_a_mutant(tmp_path):
    slow_at_first = """
def test_slow_at_first():
    ran("slow", seconds=1.5 if os.environ["MUTANT_UNDER_TEST"] == "stats" else 0, catches=(1, 2))
"""

    printed = _run_in_a_project(tmp_path, SUITE + slow_at_first, RUN_AS_MUTMUT_DOES)

    _, second = json.loads(printed.split("RAN", 1)[1])
    assert second == "slow "


RUN_A_SURVIVOR_AFTER_THE_FORCED_FAIL = """
import os
from mutmut.mutation.trampoline import set_mutant_under_test
from mutmut.runners.harness import PytestRunner
runner = PytestRunner()
set_mutant_under_test("fail")
assert runner.run_forced_fail() == 1
set_mutant_under_test("whitney.cli.x_parser__mutmut_9")
child = os.fork()
if child == 0:
    os._exit(runner.run_tests(mutant_name=None, tests=[]))
assert os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 0
"""


def test_the_test_that_failed_in_the_forced_fail_run_is_not_said_to_have_caught_a_mutant(tmp_path):
    fails_when_forced = '\ndef test_forced(): assert os.environ["MUTANT_UNDER_TEST"] != "fail"\n'

    _run_in_a_project(tmp_path, SUITE + fails_when_forced, RUN_A_SURVIVOR_AFTER_THE_FORCED_FAIL)

    assert not (tmp_path / "mutants" / "killers").exists()


SHARES_A_SLOW_SETUP = """
import time
import pytest
from test_it import ran

@pytest.fixture(scope="session")
def shared():
    time.sleep(0.6)

def test_first_user(shared): ran("first_user")
def test_second_user(shared): ran("second_user")
"""
RUN_FIRST_MUTANT = """
import os
from mutmut.mutation.trampoline import set_mutant_under_test
from mutmut.runners.harness import PytestRunner
runner = PytestRunner()
tests = [f"tests/test_other.py::test_{name}_user" for name in ("first", "second")] + [f"tests/test_it.py::test_{name}" for name in ("slow", "a", "b")]
set_mutant_under_test("")
assert runner.run_tests(mutant_name=None, tests=tests) == 0
open("mutants/ran.txt", "w").close()
set_mutant_under_test("whitney.cli.x_parser__mutmut_1")
child = os.fork()
if child == 0:
    os._exit(runner.run_tests(mutant_name=None, tests=tests))
assert os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 0
"""


def test_a_functions_first_mutant_tries_last_the_tests_that_the_clean_run_found_slow(tmp_path):
    """Every user of a slow shared fixture is slow: whichever is tried first has to set it up."""
    slow = '\ndef test_slow(): ran("slow", seconds=0.3)\n'

    _run_in_a_project(tmp_path, SUITE + slow, RUN_FIRST_MUTANT, SHARES_A_SLOW_SETUP)

    ran = (tmp_path / "mutants" / "ran.txt").read_text().split()
    assert [sorted(ran[:2]), ran[2], sorted(ran[3:])] == [["a", "b"], "slow", ["first_user", "second_user"]]


def test_mutmut_counts_a_tests_setup_in_its_time(stats):
    seconds, _ = stats

    assert 0.5 <= seconds["tests/test_it.py::test_slow_setup"] < 1
    assert seconds["tests/test_it.py::test_quick"] < 0.5


def test_mutmut_is_told_that_every_user_of_a_shared_fixture_reaches_what_it_runs(stats):
    _, tests = stats

    assert tests["whitney.shared.x_f"] == ["tests/test_it.py::test_first", "tests/test_it.py::test_second"]
    assert tests["whitney.shared_by_all.x_f"] == ["tests/test_it.py::test_fourth", "tests/test_it.py::test_third"]
    assert tests["whitney.shared_by_name.x_f"] == ["tests/test_it.py::test_fifth", "tests/test_it.py::test_sixth"]
    assert tests["whitney.shared_by_cleared.x_f"] == ["tests/test_it.py::test_eighth", "tests/test_it.py::test_seventh"]
    assert tests["whitney.first.x_f"] == ["tests/test_it.py::test_first"]
    assert tests["whitney.quick.x_f"] == ["tests/test_it.py::test_quick"]
