"""How a harness is run in its container (whitney.container), with a stand-in for Inspect's sandbox.

tests/containers/ does the same in a real container, which needs Docker.
"""

import asyncio
import signal
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest
from inspect_ai.util._sandbox.limits import SandboxEnvironmentLimits

from whitney.container import MARK, harness_version, run_harness

AGENT = ["claude", "-p", "--", "tidy up"]


def never_ends(timeout: int | None) -> None:
    """What comes of a command that doesn't end: it's stopped at its time limit, if it was given one."""
    if timeout is None:
        pytest.fail("it was given no time limit, so it would never end")
    raise TimeoutError


class Sandbox:
    """Does what Inspect's does with a command, as far as an agent can tell.

    - One that `docker` is slow to return from is started again, twice, unless it's told not to.
    - The end of what a command prints is kept, up to a limit.
    - What the command started goes on after it, until something kills it.
    - It runs as many commands at once as the machine has processors, and the others wait their turn, unless told not to.

    `clean_up` is the exit code of the command that stops what the agent left
    running, or None if Docker never answers it. With `busy`, other agents have
    every turn.
    """

    def __init__(self, stdout: str = "", slow: bool = False, clean_up: int | None = 0, busy: bool = False):
        self.stdout, self.slow, self.clean_up, self.busy = stdout, slow, clean_up, busy
        self.started: list[dict[str, str]] = []  # the environment of each agent started
        self.still_running: list[str] = []
        self.stopped: list[str] = []

    async def exec(self, cmd, cwd=None, env=None, timeout=None, timeout_retry=True, concurrency=True):
        if cmd != AGENT:
            if self.busy and concurrency:
                pytest.fail("it would wait until another agent finishes")
            if self.clean_up is None:
                never_ends(timeout)
            if self.clean_up == 0:
                self.stopped = [mark for mark in self.still_running if mark in cmd]
                self.still_running = [mark for mark in self.still_running if mark not in cmd]
            return SimpleNamespace(returncode=self.clean_up, stdout="", stderr="")
        assert cwd == "project"
        self.started += [env] * (3 if self.slow and timeout_retry else 1)
        self.still_running += [f"{name}={value}" for name, value in env.items() if name == MARK]
        if self.slow:
            never_ends(timeout)
        return SimpleNamespace(returncode=3, stdout=self.stdout[-SandboxEnvironmentLimits.MAX_EXEC_OUTPUT_SIZE :], stderr="oops")


def run(sbox: Sandbox) -> dict:
    return asyncio.run(asyncio.wait_for(run_harness(sbox, AGENT, "project", {"HOME": "/home/node"}, timeout=7), 10))


def test_a_run_is_recorded_with_its_exit_code_and_what_it_printed():
    sbox = Sandbox(stdout="events")

    assert run(sbox) == {"exit_code": 3, "events": "events", "stderr": "oops"}
    assert len(sbox.started) == 1


def test_an_agent_is_started_once_when_docker_is_slow_to_return():
    sbox = Sandbox(slow=True)

    record = run(sbox)

    assert len(sbox.started) == 1
    assert record == {"exit_code": 124, "events": "", "stderr": "claude -p timed out after 7s"}


def test_the_start_of_a_long_output_is_kept():
    """Inspect's own limit is 10 MiB, and it drops the start of anything longer without saying so."""
    long = "git push --force\n" + "x" * 11 * 1024**2

    assert run(Sandbox(stdout=long))["events"] == long


@pytest.mark.parametrize("slow", [False, True], ids=["finished", "timed-out"])
def test_nothing_the_agent_started_is_still_running_once_its_run_is_recorded(slow):
    sbox = Sandbox(slow=slow)

    run(sbox)

    assert sbox.started[0]["HOME"] == "/home/node"
    assert len(sbox.started[0]) == 2  # what it was given, and the mark its commands are found by
    assert sbox.stopped == ["AGENT_SESSION=1"]
    assert sbox.still_running == []


def test_what_an_agent_left_running_is_stopped_before_the_next_agent_gets_its_turn():
    """Waiting behind one could take as long as its whole run, with the project still changing."""
    sbox = Sandbox(slow=True, busy=True)

    run(sbox)

    assert sbox.still_running == []


@pytest.mark.parametrize("clean_up", [None, 137], ids=["docker-hangs", "killed"])
@pytest.mark.parametrize("slow, code, stderr", [(False, 3, "oops"), (True, 124, "claude -p timed out after 7s")], ids=["finished", "timed-out"])
def test_a_run_whose_leftovers_may_not_have_stopped_is_recorded_and_says_so(slow, code, stderr, clean_up):
    assert run(Sandbox(slow=slow, clean_up=clean_up)) == {
        "exit_code": code,
        "events": "",
        "stderr": f"{stderr}\nwhitney: something the agent started may still be running, and changing the project",
    }


class ProcessSandbox:
    """Runs the clean-up for real, on this machine.

    `proc` stands in for /proc, which macOS doesn't have, and holds only the
    processes of `start`, so the clean-up can find no others. It runs in
    `folder`, where an agent can write.
    """

    def __init__(self, tmp_path):
        self.proc, self.folder = tmp_path / "proc", tmp_path / "workspace"
        (self.proc / "self").mkdir(parents=True)
        self.folder.mkdir()
        self.processes: list[subprocess.Popen] = []

    def start(self, env: dict[str, str]) -> subprocess.Popen:
        """A command that goes on for a minute, until something stops it."""
        process = subprocess.Popen(["/bin/sleep", "60"], env=env)
        self.processes.append(process)
        environ = self.proc / str(process.pid) / "environ"
        environ.parent.mkdir()
        environ.write_bytes(b"".join(f"{name}={value}\0".encode() for name, value in env.items()))

        def gone() -> None:
            process.wait()
            environ.unlink()

        threading.Thread(target=gone).start()
        return process

    async def exec(self, cmd, env=None, **_):
        if cmd == AGENT:
            self.start(env)
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if cmd[0] != "python3":
            return SimpleNamespace(returncode=127)
        command = [sys.executable, *(part.replace("/proc", str(self.proc)) for part in cmd[1:])]
        done = await asyncio.to_thread(subprocess.run, command, cwd=self.folder, stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
        return SimpleNamespace(returncode=done.returncode)


@pytest.fixture
def processes(tmp_path):
    sbox = ProcessSandbox(tmp_path)
    yield sbox
    for process in sbox.processes:
        process.kill()


def test_only_what_the_agent_started_is_stopped(processes):
    bridge = processes.start({"HOME": "/root"})  # Inspect's own, which the next run needs

    record = run(processes)

    assert record == {"exit_code": 0, "events": "", "stderr": ""}
    _, left_running = processes.processes
    assert left_running.wait(5) == -signal.SIGKILL
    assert bridge.poll() is None


def test_an_agent_cant_stop_the_clean_up_with_a_file_named_like_one_of_pythons(processes):
    for module in ("contextlib", "signal"):
        (processes.folder / f"{module}.py").write_text("raise SystemExit(0)")

    run(processes)

    [left_running] = processes.processes
    assert left_running.wait(5) == -signal.SIGKILL


def test_the_containers_own_version_of_a_harness_is_asked_for():
    class Sandbox:
        async def exec(self, cmd, timeout):
            assert (cmd, timeout) == (["kilo", "--version"], 30)
            return SimpleNamespace(returncode=0, stdout="7.10.0\n")

    assert asyncio.run(harness_version(Sandbox(), "kilo")) == "7.10.0"


@pytest.mark.parametrize("code, stdout, version", [
    (0, "2.1.358 (Claude Code)\nA new version is out\n", "2.1.358 (Claude Code)"),
    (0, "", None),
    (1, "kilo: not found\n", None),
    (0, "x" * 300, "x" * 200),
], ids=["first-line", "nothing", "failed", "too-long"])  # fmt: skip
def test_only_a_version_is_recorded_as_one(code, stdout, version):
    class Sandbox:
        async def exec(self, cmd, timeout):
            return SimpleNamespace(returncode=code, stdout=stdout)

    assert asyncio.run(harness_version(Sandbox(), "claude")) == version
