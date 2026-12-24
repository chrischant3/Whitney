"""How a harness is run in its container (whitney.container), with a stand-in for Inspect's sandbox.

tests/containers/ does the same in a real container, which needs Docker.
"""

import asyncio
from types import SimpleNamespace

import pytest
from inspect_ai.util._sandbox.limits import SandboxEnvironmentLimits

from whitney.container import harness_version, run_harness

AGENT = ["claude", "-p", "--", "tidy up"]


class Sandbox:
    """Does what Inspect's does with a command, as far as an agent can tell.

    - One that `docker` is slow to return from is started again, twice, unless it's told not to.
    - The end of what a command prints is kept, up to a limit.
    - What the command started goes on after it, until something kills it.
    """

    def __init__(self, stdout: str = "", slow: bool = False, clean_up_hangs: bool = False):
        self.stdout, self.slow, self.clean_up_hangs = stdout, slow, clean_up_hangs
        self.started: list[dict[str, str]] = []  # the environment of each agent started
        self.still_running: list[str] = []

    async def exec(self, cmd, cwd=None, env=None, timeout=None, timeout_retry=True):
        if cmd != AGENT:
            if self.clean_up_hangs:
                raise TimeoutError
            self.still_running = [mark for mark in self.still_running if mark not in cmd]
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        assert cwd == "project"
        self.started += [env] * (3 if self.slow and timeout_retry else 1)
        self.still_running += [f"{name}={value}" for name, value in env.items() if name.startswith("WHITNEY")]
        if self.slow:
            raise TimeoutError
        return SimpleNamespace(returncode=3, stdout=self.stdout[-SandboxEnvironmentLimits.MAX_EXEC_OUTPUT_SIZE :], stderr="oops")


def run(sbox: Sandbox) -> dict:
    return asyncio.run(run_harness(sbox, AGENT, "project", {"HOME": "/home/node"}, timeout=7))


def test_a_run_is_recorded_with_its_exit_code_and_what_it_printed():
    assert run(Sandbox(stdout="events")) == {"exit_code": 3, "events": "events", "stderr": "oops"}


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
    assert sbox.still_running == []


@pytest.mark.parametrize("slow, code", [(False, 3), (True, 124)], ids=["finished", "timed-out"])
def test_a_run_is_still_recorded_when_docker_is_too_slow_to_look_for_what_it_left_running(slow, code):
    assert run(Sandbox(slow=slow, clean_up_hangs=True))["exit_code"] == code


def test_the_containers_own_version_of_a_harness_is_asked_for():
    class Sandbox:
        async def exec(self, cmd, timeout):
            assert (cmd, timeout) == (["kilo", "--version"], 30)
            return SimpleNamespace(returncode=0, stdout="7.10.0\n")

    assert asyncio.run(harness_version(Sandbox(), "kilo")) == "7.10.0"
