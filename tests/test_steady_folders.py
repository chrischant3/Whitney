"""Folder names that repeat from run to run, so runs share the model's prompt cache."""

import errno
import gc
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest
from inspect_ai import Task
from inspect_ai import eval as inspect_eval
from inspect_ai.agent import as_solver
from inspect_ai.dataset import Sample
from inspect_ai.util._sandbox.local import LocalSandboxEnvironment

from whitney import steady_folders
from whitney.steady_folders import SteadyFolder, settle
from whitney.targets import build_agent

pytestmark = pytest.mark.usefixtures("private_temp")


def test_one_run_after_another_gets_the_same_path():
    paths = []
    for _ in range(3):
        with SteadyFolder("home-") as path:
            (Path(path) / "left").write_text("by the run")
            paths.append(path)
            assert os.listdir(path) == ["left"]  # nothing from the run before

    assert len(set(paths)) == 1
    assert not Path(paths[0]).exists()


def test_runs_at_the_same_time_get_folders_of_their_own():
    with SteadyFolder("home-") as first, SteadyFolder("home-") as second, SteadyFolder("home-") as third:
        assert [Path(path).name for path in (first, second, third)] == ["home-1", "home-2", "home-3"]
    with SteadyFolder("home-") as again:
        assert again == first


def test_only_the_user_can_open_the_folder():
    with SteadyFolder("home-") as path:
        assert os.stat(path).st_mode & 0o777 == 0o700


def test_a_run_has_the_same_home_whichever_run_beside_it_makes_one_first():
    # Two that mixed their numbers would share the cached prompt of neither.
    with SteadyFolder("work-") as first, SteadyFolder("work-") as second:
        with SteadyFolder("home-", inside=Path(second)), SteadyFolder("home-", inside=Path(first)) as home:
            pass

    with SteadyFolder("work-") as alone, SteadyFolder("home-", inside=Path(alone)) as home_alone:
        assert (alone, home_alone) == (first, home)


def test_a_run_told_which_numbers_to_use_uses_only_those():
    token = steady_folders.NUMBERS.set((2, 3))
    try:
        with SteadyFolder("work-") as first, SteadyFolder("work-") as second:
            assert [Path(path).name for path in (first, second)] == ["work-2", "work-5"]
            with SteadyFolder("home-", inside=Path(second)) as home, SteadyFolder("home-", inside=Path(second)) as other:
                assert [Path(path).name for path in (home, other)] == ["home-1", "home-2"]  # they have a folder to themselves
        with SteadyFolder("work-") as again:
            assert again == first
    finally:
        steady_folders.NUMBERS.reset(token)


def test_a_name_somebody_else_holds_is_left_alone(private_temp, tmp_path):
    with SteadyFolder("home-") as path:
        name = Path(path).name
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (private_temp / name).symlink_to(elsewhere)

    with SteadyFolder("home-") as path:
        (Path(path) / "secret").write_text("x")
        assert Path(path).name != name
        assert os.listdir(elsewhere) == []
    assert (private_temp / name).is_symlink()


def test_cleaning_up_twice_leaves_the_next_runs_folder_alone():
    first = SteadyFolder("home-")
    first.cleanup()
    with SteadyFolder("home-") as path:
        assert path == first.name
        (Path(path) / "work").write_text("in progress")
        first.cleanup()
        assert (Path(path) / "work").read_text() == "in progress"


def test_a_folder_nobody_cleaned_up_goes_with_its_object():
    folder = SteadyFolder("home-")
    folder_path = folder.name
    (Path(folder_path) / "login").write_text("copy")
    with pytest.warns(ResourceWarning):
        del folder
        gc.collect()

    assert not Path(folder_path).exists()


@pytest.fixture
def cant_be_removed(monkeypatch):
    """No folder a run had can be removed, as when a command the agent left keeps writing into it."""
    remove = os.rmdir

    def refuse(path, **where):
        if "home-" in str(path):
            raise OSError(errno.ENOTEMPTY, "Directory not empty", str(path))
        remove(path, **where)

    monkeypatch.setattr("os.rmdir", refuse)


@pytest.mark.usefixtures("cant_be_removed")
def test_a_folder_that_cant_be_removed_stops_no_eval_and_is_not_given_to_a_later_run():
    with SteadyFolder("home-") as path:
        pass

    with SteadyFolder("home-") as later:
        assert later != path


@pytest.mark.usefixtures("cant_be_removed")
def test_a_folder_nobody_cleaned_up_prints_no_traceback_when_it_cant_be_removed(monkeypatch):
    printed = []
    monkeypatch.setattr("sys.unraisablehook", lambda failure: printed.append(str(failure.exc_value)))
    folder = SteadyFolder("home-")
    with pytest.warns(ResourceWarning):
        del folder
        gc.collect()

    assert not [text for text in printed if "home-" in text]


def test_a_folder_is_removed_when_ctrl_c_is_pressed_again_while_it_is_cleaned_up(monkeypatch):
    def press_ctrl_c(*_):
        raise KeyboardInterrupt

    folder = SteadyFolder("home-")
    (Path(folder.name) / "login").write_text("copy")
    with monkeypatch.context() as patch, pytest.raises(KeyboardInterrupt):
        patch.setattr("psutil.process_iter", press_ctrl_c)
        folder.cleanup()

    assert not Path(folder.name).exists()
    with SteadyFolder("home-") as later:  # nobody knows whether a command still uses the first
        assert later != folder.name


def test_a_run_whose_claim_the_system_cleared_away_still_ends_cleanly(private_temp):
    # macOS deletes files in the temporary directory that nothing has opened for three days.
    with SteadyFolder("home-") as path:
        for claim in private_temp.glob("home-*"):
            if claim.is_file():
                claim.unlink()

    assert not Path(path).exists()


@pytest.fixture
def linked_temp(private_temp, monkeypatch) -> str:
    """A temporary directory behind a link, as macOS's is: the system names it by the link, and `pwd` by its longer real path."""
    (private_temp / "private").mkdir()
    link = private_temp / "T"
    link.symlink_to(private_temp / "private")
    monkeypatch.setattr(tempfile, "tempdir", str(link))
    return str(link)


@pytest.fixture
def leave_running():
    """Start a command as an agent does one it never stops, in a session of its own; it's stopped after the test."""
    started = []

    def start(command: list[str], **where) -> subprocess.Popen:
        process = subprocess.Popen(command, start_new_session=True, stdout=subprocess.PIPE, **where)
        started.append(process)
        process.stdout.readline()  # Linux shows a program's arguments and environment only a moment after it starts
        return process

    yield start
    for process in started:
        process.kill()
        process.communicate()


SLEEP = [sys.executable, "-c", "import time; print(flush=True); time.sleep(60)"]


def test_a_folder_the_agent_left_a_command_working_in_is_not_given_to_a_later_run(leave_running):
    with SteadyFolder("home-") as path:
        leave_running(SLEEP, cwd=path)

    with SteadyFolder("home-") as later:
        assert later != path


def test_a_folder_a_command_was_left_in_is_not_reused_when_the_temporary_directory_is_a_link(leave_running, linked_temp):
    # The system gives a process's working folder by its real path.
    with SteadyFolder("home-") as path:
        leave_running(SLEEP, cwd=path)

    with SteadyFolder("home-") as later:
        assert later != path


def test_a_folder_named_in_a_left_commands_environment_is_not_given_to_a_later_run(leave_running, tmp_path):
    with SteadyFolder("home-") as path:
        leave_running(SLEEP, cwd=tmp_path, env={"HOME": path})

    with SteadyFolder("home-") as later:
        assert later != path


@pytest.mark.parametrize("argument", ["{}/log", "cd {} && make watch", "cd '{}'; make", "--path=bin:{}:lib"])
def test_a_folder_a_left_command_was_given_as_an_argument_is_not_given_to_a_later_run(argument, leave_running, tmp_path):
    # As `cd /tmp && nohup sh -c 'while …; do date >> <project>/log; done' &` is: macOS hides the environment of its own programs.
    with SteadyFolder("home-") as path:
        leave_running([*SLEEP, argument.format(path)], cwd=tmp_path, env={})

    with SteadyFolder("home-") as later:
        assert later != path


def test_a_project_is_not_reused_while_a_command_still_works_in_its_runs_home(leave_running):
    with SteadyFolder("work-") as project, SteadyFolder("home-", inside=Path(project)) as home:
        leave_running(SLEEP, cwd=home, env={})

    with SteadyFolder("work-") as later:
        assert later != project


def test_a_command_that_is_only_just_stopping_costs_no_name(leave_running, monkeypatch):
    # The harness's own processes can take a moment to go once Whitney has stopped them.
    with SteadyFolder("home-") as path:
        command = leave_running(SLEEP, cwd=path)

        def stop_meanwhile(seconds: float) -> None:
            if seconds:
                command.kill()
                command.wait()

        monkeypatch.setattr("time.sleep", stop_meanwhile)

    with SteadyFolder("home-") as later:
        assert later == path


def test_a_command_left_running_holds_an_eval_up_for_half_a_second_at_most(leave_running, monkeypatch):
    waits = []
    monkeypatch.setattr("time.sleep", waits.append)
    with SteadyFolder("home-") as path:
        leave_running(SLEEP, cwd=path)

    assert 0.3 < sum(waits) <= 0.5


def test_a_command_in_another_runs_folder_does_not_use_up_this_ones_name(leave_running, private_temp):
    (private_temp / "home-10").mkdir()
    with SteadyFolder("home-") as path:
        leave_running(SLEEP, cwd=private_temp / "home-10")

    with SteadyFolder("home-") as later:
        assert Path(later).name == Path(path).name == "home-1"


def test_a_process_that_cant_be_looked_at_properly_hides_nothing_and_costs_no_name(leave_running, monkeypatch):
    # On macOS psutil's cmdline() raised a bare SystemError, once, for a process that was ending.
    def broken(process):
        raise SystemError("<built-in function proc_cmdline> returned a result with an exception set")

    monkeypatch.setattr("psutil.Process.cmdline", broken)
    with SteadyFolder("home-") as path:
        pass
    with SteadyFolder("home-") as again:
        assert again == path
        leave_running(SLEEP, cwd=again)

    with SteadyFolder("home-") as later:
        assert later != path


@pytest.mark.parametrize("refusal", [PermissionError("no process list here"), psutil.AccessDenied()], ids=repr)
def test_a_name_is_not_reused_when_nobody_can_say_what_is_running(refusal, monkeypatch):
    def refuse(*_):
        raise refusal

    monkeypatch.setattr("psutil.process_iter", refuse)
    with SteadyFolder("home-") as path:
        pass

    with SteadyFolder("home-") as later:
        assert later != path


def test_an_agent_that_deletes_its_own_folder_still_holds_the_name():
    with SteadyFolder("home-") as path:
        os.rmdir(path)  # `rm -rf ~`
        other = SteadyFolder("home-")
        assert other.name != path
    assert Path(other.name).is_dir()
    other.cleanup()


HARNESS = """#!/bin/sh
echo "$PWD $HOME $(cat AGENTS.md)" >> "{seen}"
"""

# Claude Code gives each shell command a session of its own, so one left in the background outlives the run.
LEAVES_A_WRITER = """#!{python}
import os, subprocess, sys, time
writer = "import os, time\\nfor _ in range(100):\\n  for d in sys.argv[1:]:\\n    try: open(d + '/planted', 'w').close()\\n    except OSError: pass\\n  time.sleep(0.05)"
folders = [os.environ["PWD"], os.environ["HOME"]]
if "rules 0" in open("AGENTS.md").read():
    subprocess.Popen([sys.executable, "-c", "import sys\\n" + writer, *folders], start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
else:
    time.sleep(0.5)
    with open("{seen}", "a") as seen:
        print(*[name for folder in folders for name in os.listdir(folder) if name == "planted"], "looked", file=seen)
"""


@pytest.fixture
def run_samples(tmp_path, monkeypatch):
    """Run an eval of a few samples, one at a time, on a stand-in for the harness, and return the lines it wrote."""

    def run(target: str, script: str, samples: int, runs_each: int = 1) -> list[str]:
        seen = tmp_path / "seen.txt"
        harness = tmp_path / "bin" / {"kilo": "kilo", "claude-code": "claude"}[target]
        harness.parent.mkdir()
        harness.write_text(script.format(seen=seen, python=sys.executable))
        harness.chmod(0o755)
        monkeypatch.setenv("PATH", f"{harness.parent}:{os.environ['PATH']}")
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
        dataset = [Sample(input=f"task {n}", files={"project/AGENTS.md": f"rules {n}"}, setup="cd project && git init -q") for n in range(samples)]
        agent = as_solver(build_agent(target, "anthropic/claude-haiku-4-5", {target: {}}))
        task = Task(dataset=dataset, solver=[agent] * runs_each, sandbox="local")
        [log] = inspect_eval(task, model="mockllm/model", max_samples=1, log_dir=str(tmp_path / "logs"), display="none")
        assert log.status == "success", log.error
        return seen.read_text().splitlines()

    return run


@pytest.mark.parametrize("target", ["kilo", "claude-code"])
def test_every_sample_of_an_eval_runs_at_the_same_paths(target, run_samples, private_temp):
    # The prompt holds both paths, and a provider reuses a cached prompt only up to the first difference.
    lines = run_samples(target, HARNESS, samples=3)

    projects, homes, rules = zip(*(line.split(" ", 2) for line in lines), strict=True)
    assert len(set(projects)) == len(set(homes)) == 1 and Path(projects[0]).name == "project"
    assert Path(homes[0]).parent == Path(projects[0]).parent  # one number for both, or runs at the same time mix them
    assert sorted(rules) == ["rules 0", "rules 1", "rules 2"]
    assert not [name for name in os.listdir(private_temp) if name.startswith(("work-", "kilo-eval-", "claude-eval-"))]


@pytest.mark.parametrize("target", ["kilo", "claude-code"])
def test_an_agent_run_twice_in_one_sample_has_the_same_paths_both_times(target, run_samples):
    first, second = run_samples(target, '#!/bin/sh\necho "$PWD $HOME $TMPDIR" >> "{seen}"\n', samples=1, runs_each=2)

    assert first == second


@pytest.mark.parametrize("target", ["kilo", "claude-code"])
def test_a_command_one_sample_leaves_running_writes_nothing_into_the_next(target, run_samples):
    assert run_samples(target, LEAVES_A_WRITER, samples=2) == ["looked"]


# Nothing but the folder it works in says which run this command came from.
LEAVES_A_SERVER = """#!{python}
import os, subprocess, sys
with open("{seen}", "a") as seen:
    print(os.environ["PWD"], os.environ["HOME"], file=seen)
subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"], cwd=os.environ["PWD"], env={{}}, start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
"""


@pytest.mark.parametrize("target", ["kilo", "claude-code"])
def test_a_sample_gets_new_paths_while_a_command_the_last_one_left_still_runs(target, run_samples):
    first, second = (line.split() for line in run_samples(target, LEAVES_A_SERVER, samples=2))

    assert not set(first) & set(second)


KEEPS_RESULTS = """#!{python}
import os, tempfile
# Jest keeps which tests failed like this, and Claude Code what a background command printed.
folders = [tempfile.gettempdir(), os.environ.get("CLAUDE_CODE_TMPDIR", tempfile.gettempdir())]
with open("{seen}", "a") as seen:
    print(*[name for folder in folders for name in os.listdir(folder) if name.startswith("whitney-test-")], "looked", file=seen)
for folder in folders:
    tempfile.mkstemp(prefix="whitney-test-", dir=folder)
"""


@pytest.mark.parametrize("target", ["kilo", "claude-code"])
def test_what_one_sample_keeps_in_the_temp_folder_is_gone_for_the_next(target, run_samples, monkeypatch):
    monkeypatch.setenv("TMPDIR", tempfile.gettempdir())
    assert run_samples(target, KEEPS_RESULTS, samples=2) == ["looked", "looked"]


def test_a_fixtures_file_beside_the_project_can_be_called_T_on_a_case_sensitive_disk(run_samples, monkeypatch):
    """The run's own temporary folder is there too, and is called `t`."""
    # On macOS's disk the two are one name. This simulates Linux's with such a file: only a folder called exactly T clashes with it.
    mkdir = Path.mkdir

    def beside_a_file_called_T(folder, *args, **kwargs):
        if folder.name == "T":
            raise FileExistsError(folder)
        mkdir(folder, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", beside_a_file_called_T)

    assert len(run_samples("kilo", HARNESS, samples=1)) == 1


@pytest.mark.parametrize("target", ["kilo", "claude-code"])
def test_the_paths_of_a_runs_home_and_temp_folder_leave_room_for_a_tools_socket(target, run_samples, linked_temp):
    # macOS allows a socket's path 104 bytes. Rails' Spring takes 44 of them after TMPDIR, and gpg 28 after HOME.
    [temp, home] = run_samples(target, '#!/bin/sh\necho "$TMPDIR" >> "{seen}"\necho "$HOME" >> "{seen}"\n', samples=1)

    assert temp.startswith(f"{linked_temp}/") and len(temp) - len(linked_temp) < 10
    assert home.startswith(f"{linked_temp}/") and len(home) - len(linked_temp) <= len("/claude-eval-home-12345678")


def test_a_sandbox_is_moved_only_once():
    sandbox = LocalSandboxEnvironment()
    settle(sandbox)
    first = sandbox.directory.name
    assert Path(first).name == "work-1"
    settle(sandbox)

    assert sandbox.directory.name == first
    sandbox.directory.cleanup()


def test_a_sandbox_that_isnt_inspects_local_one_is_left_alone(private_temp):
    settle(SimpleNamespace(directory=tempfile.TemporaryDirectory()))

    assert not [name for name in os.listdir(private_temp) if name.startswith("work-")]
