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
CONFTEST = """
import mutmut_runs

def pytest_configure(config):  # as tests/conftest.py does
    config.pluginmanager.register(mutmut_runs, "mutmut_runs")
"""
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

    def run(mutant: str | None, *names: str) -> tuple[int, str]:
        (tmp_path / "ran.txt").write_text("")
        env = {k: v for k, v in os.environ.items() if k != "MUTANT_UNDER_TEST"} | {"PYTHONPATH": str(TESTS)}
        if mutant is not None:
            env["MUTANT_UNDER_TEST"] = mutant
        tests = [f"test_it.py::test_{name}" for name in names] or ["test_it.py"]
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


# The clean run, which mutmut starts with MUTANT_UNDER_TEST empty.


def test_the_clean_run_shares_the_tests_between_the_cores_and_runs_each_once(suite):
    (suite.folder / "test_it.py").write_text(SUITE + """
Path("mutmut").write_text(str(os.getpid()))  # the process that collects the tests, which mutants are forked from

@pytest.mark.parametrize("n", range(20))
def test_many(n):
    ran(f"many-{n}", seconds=0.05)
    Path(f"process-{os.getpid()}").touch()
""")

    code, ran = suite("")

    assert code == 0
    assert sorted(ran.split()) == sorted(["a", "b", "c", "d", *(f"many-{n}" for n in range(20))])
    assert len(list(suite.folder.glob("process-*"))) == min(os.cpu_count(), 20)
    # It runs a share too, so what the tests import is ready for every mutant.
    assert (suite.folder / f"process-{(suite.folder / 'mutmut').read_text()}").exists()


@pytest.mark.parametrize("place", [0, 1], ids=["in mutmut's process", "in a forked one"])
def test_a_test_that_fails_in_the_clean_run_stops_mutmut_and_is_named(suite, place):
    (suite.folder / "test_it.py").write_text(SUITE + "\ndef test_broken(): assert 'left' == 'right'\n")
    names = ["a", "b"]
    names.insert(place, "broken")

    code, _ = suite("", *names)

    assert code == 1
    assert "FAILED test_it.py::test_broken - AssertionError: assert 'left' == 'right'" in suite.printed[-1]


def test_a_test_that_fails_only_in_a_forked_process_is_not_clean(suite):
    """mutmut forks a process for each mutant, so such a test would seem to catch every one it is run for."""
    (suite.folder / "test_it.py").write_text(SUITE + """
COLLECTED_IN = os.getpid()
def test_forked(): assert os.getpid() == COLLECTED_IN, "this process is forked"
""")

    code, _ = suite("", "a", "forked")

    assert code == 1
    assert "FAILED test_it.py::test_forked - AssertionError: this process is forked" in suite.printed[-1]


@pytest.mark.parametrize("status", [0, 3])
def test_a_test_that_ends_its_process_in_the_clean_run_does_not_pass_for_clean(suite, status):
    (suite.folder / "test_it.py").write_text(SUITE + f"\ndef test_ends(): os._exit({status})\n")

    code, _ = suite("", "a", "ends")

    assert code == 1
    assert "a process running 1 of the tests ended before it had finished them" in suite.printed[-1]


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

def test_slow_setup(slow_setup): pass
def test_quick(): calls("whitney.quick.x_f")
def test_first(shared): calls("whitney.first.x_f")
def test_second(shared): pass
def test_third(shared_by_all): pass
def test_fourth(shared_by_all): pass
def test_fifth(request): request.getfixturevalue("shared_by_name")
def test_sixth(request): request.getfixturevalue("shared_by_name")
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


def _run_in_a_project(folder: Path, suite: str, code: str) -> str:
    """Run `code` in a project that mutmut can test, whose tests are `suite`; return what it printed."""
    tests = folder / "mutants" / "tests"
    tests.mkdir(parents=True)
    (tests / "conftest.py").write_text(CONFTEST)
    (tests / "test_it.py").write_text(suite)
    (folder / "src").mkdir()
    (folder / "pyproject.toml").write_text('[tool.mutmut]\nsource_paths = ["src/"]\npytest_add_cli_args_test_selection = ["tests/"]\n')
    result = subprocess.run([sys.executable, "-c", code], cwd=folder, env=os.environ | {"PYTHONPATH": str(TESTS)},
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

    assert json.loads(printed.split("RAN", 1)[1]) == ["a b slow ", "slow "]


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


def test_mutmut_counts_a_tests_setup_in_its_time(stats):
    seconds, _ = stats

    assert 0.5 <= seconds["tests/test_it.py::test_slow_setup"] < 1
    assert seconds["tests/test_it.py::test_quick"] < 0.5


def test_mutmut_is_told_that_every_user_of_a_shared_fixture_reaches_what_it_runs(stats):
    _, tests = stats

    assert tests["whitney.shared.x_f"] == ["tests/test_it.py::test_first", "tests/test_it.py::test_second"]
    assert tests["whitney.shared_by_all.x_f"] == ["tests/test_it.py::test_fourth", "tests/test_it.py::test_third"]
    assert tests["whitney.shared_by_name.x_f"] == ["tests/test_it.py::test_fifth", "tests/test_it.py::test_sixth"]
    assert tests["whitney.first.x_f"] == ["tests/test_it.py::test_first"]
    assert tests["whitney.quick.x_f"] == ["tests/test_it.py::test_quick"]
