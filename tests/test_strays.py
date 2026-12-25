"""The strays that the fake harnesses leave running, and that no test leaves behind (tests/strays.py)."""

import contextlib
import os
import signal
import subprocess
import time

import deletes
import pytest
import strays


@pytest.fixture
def leave(tmp_path):
    """Leaves a stray writing into tmp_path/home, as a fake harness does, and gives the fakes' bin folder."""
    # Long enough that a line cut at 80 columns ends before the folder's name does.
    bin_dir = tmp_path / ("a-long-folder-name" * 6)

    def start(kind):
        bin_dir.mkdir()
        strays.install(bin_dir)
        (bin_dir / "fake").write_text("#!/bin/sh\n" + strays.SHELL)
        (bin_dir / "fake").chmod(0o755)
        subprocess.run([bin_dir / "fake"], env={**os.environ, kind: "home", "HOME": str(tmp_path / "home")}, check=True)
        return bin_dir

    yield start
    with contextlib.suppress(ProcessLookupError):
        os.kill(strays.pid(bin_dir), signal.SIGKILL)


def _runs(number):
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(number)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


@pytest.mark.parametrize("kind", ["FAKE_STRAY", "FAKE_ESCAPE"])
def test_one_is_stopped_however_long_its_command_line(leave, kind, monkeypatch):
    # Linux's ps then cuts a line at 80 columns, as it does on GitHub with nothing set. A Mac's never cuts one here.
    monkeypatch.setenv("COLUMNS", "80")
    bin_dir = leave(kind)

    strays.stop(bin_dir)

    deadline = time.monotonic() + 5  # it would stop by itself after 30 s
    while _runs(strays.pid(bin_dir)):
        assert time.monotonic() < deadline, "still running 5 s after it was stopped"
        time.sleep(0.02)


def test_the_one_that_escapes_goes_on_writing_while_its_folder_is_deleted(leave, tmp_path):
    bin_dir = leave("FAKE_ESCAPE")

    for _ in range(5):
        deletes.remove_tree(tmp_path / "home", ignore_errors_because="the stray is still writing into it")

    assert _runs(strays.pid(bin_dir))
