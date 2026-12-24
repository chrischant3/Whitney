"""Ctrl-C and `kill` while an agent is at work in its container (#230). tests/test_interrupts.py covers local runs."""

import os
import secrets
import signal
import subprocess
import time

import pytest
from scripted_model import ScriptedModel
from test_records import BEAT, BEATS
from whitney_run import BUILD_AND_RUN_TIMEOUT, said, whitney_run

pytestmark = pytest.mark.containers

SHELLS = {"kilo": "bash", "claude-code": "Bash"}
STOPS = {
    "ctrl-c": lambda pid: os.killpg(pid, signal.SIGINT),  # a terminal sends it to Whitney and every program it started
    "kill": lambda pid: os.kill(pid, signal.SIGTERM),
}
TIME_TO_STOP = 90  # seconds; Docker gives a container ten to end by itself


@pytest.mark.parametrize("target, stop", [("kilo", "ctrl-c"), ("kilo", "kill"), ("claude-code", "ctrl-c")])
def test_stopping_whitney_stops_the_agent_and_leaves_no_container(target, stop, tmp_path):
    name = f"stop{secrets.token_hex(3)}"  # Inspect names a container after its eval file, up to 12 characters
    with ScriptedModel([(SHELLS[target], {"command": BEAT, "description": "beat"})]) as model, (tmp_path / "output.txt").open("wb") as output:
        whitney = whitney_run(
            tmp_path, target, model, [said("never")], eval_name=name,
            start=subprocess.Popen, stdout=output, stderr=subprocess.STDOUT, start_new_session=True,
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),  # a script that starts pytest with & has Ctrl-C ignored
        )  # fmt: skip
        try:
            _wait_until_the_agents_command_runs(name, whitney)
            STOPS[stop](whitney.pid)
            exit_code = whitney.wait(TIME_TO_STOP)
        finally:
            whitney.kill()

    assert exit_code == 1
    [report] = (tmp_path / "results").glob("*.md")
    assert "stopped after 0 of 2 tasks: interrupted" in report.read_text(encoding="utf-8")
    assert _containers(name, "--all") == []


def _containers(name: str, *options: str) -> list[str]:
    """The ids of the containers of the eval file called `name`."""
    listed = subprocess.run(
        ["docker", "ps", "--quiet", "--filter", f"name=inspect-{name}", *options], capture_output=True, text=True, timeout=30, check=True
    )
    return listed.stdout.split()


def _wait_until_the_agents_command_runs(name: str, whitney: subprocess.Popen) -> None:
    deadline = time.monotonic() + BUILD_AND_RUN_TIMEOUT
    while time.monotonic() < deadline and whitney.poll() is None:
        for container in _containers(name):
            if subprocess.run(["docker", "exec", container, "test", "-s", BEATS], capture_output=True, timeout=30).returncode == 0:
                return
        time.sleep(0.5)
    pytest.fail("the agent's command never ran")
