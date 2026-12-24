"""Each way of stopping Whitney while an agent is at work in its container (#230). tests/test_stopping_a_run.py covers local runs."""

import fcntl
import os
import pty
import secrets
import select
import signal
import subprocess
import termios
import threading
import time

import pytest
from scripted_model import ScriptedModel
from test_records import BEAT, BEATS
from whitney_run import BUILD_AND_RUN_TIMEOUT, said, whitney_run

pytestmark = pytest.mark.containers

SHELLS = {"kilo": "bash", "claude-code": "Bash"}
TIME_TO_STOP = 90  # seconds; Docker gives a container ten to end by itself


class Terminal:
    """A terminal window. Whitney runs in it, so it's sent what a real one sends, and can't print once it's closed."""

    def __init__(self):
        self.window, self.inside = pty.openpty()
        self._closed = False
        self._reader = threading.Thread(target=self._read)  # or the window fills up, and Whitney waits to print
        self._reader.start()

    def _read(self) -> None:
        while not self._closed:
            if select.select([self.window], [], [], 0.05)[0]:
                try:
                    os.read(self.window, 65536)
                except OSError:  # on Linux, once nothing runs in it
                    return

    def press_ctrl_c(self) -> None:
        os.write(self.window, b"\x03")

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._reader.join()
            os.close(self.window)


def _enter_the_terminal() -> None:
    """In Whitney's process, before it starts: its output is its terminal, and it's told of Ctrl-C and of the window closing."""
    fcntl.ioctl(1, termios.TIOCSCTTY, 0)
    for signum in (signal.SIGINT, signal.SIGHUP):  # ignored in what a script starts with & or nohup, and this may be one
        signal.signal(signum, signal.SIG_DFL)


STOPS = {
    "ctrl-c": lambda terminal, pid: terminal.press_ctrl_c(),
    "closed terminal": lambda terminal, pid: terminal.close(),
    "kill": lambda terminal, pid: os.kill(pid, signal.SIGTERM),
}


@pytest.mark.parametrize("stop", STOPS)
@pytest.mark.parametrize("target", SHELLS)
def test_stopping_whitney_stops_the_agent_and_leaves_no_container(target, stop, tmp_path):
    name = f"stop{secrets.token_hex(3)}"  # Inspect names a container after its eval file, up to 12 characters
    terminal = Terminal()
    with ScriptedModel([(SHELLS[target], {"command": BEAT, "description": "beat"})]) as model:
        whitney = whitney_run(
            tmp_path, target, model, [said("never")], eval_name=name, start=subprocess.Popen, start_new_session=True,
            stdin=terminal.inside, stdout=terminal.inside, stderr=terminal.inside, preexec_fn=_enter_the_terminal,
        )  # fmt: skip
        os.close(terminal.inside)
        try:
            _wait_until_the_agents_command_runs(name, whitney)
            stopped = time.monotonic()
            STOPS[stop](terminal, whitney.pid)
            exit_code = whitney.wait(TIME_TO_STOP)
            print(f"{target}, {stop}: Whitney took {time.monotonic() - stopped:.1f} seconds")  # pytest -rP shows it
        finally:
            whitney.kill()
            terminal.close()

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
