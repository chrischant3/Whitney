"""The strays that the fake harnesses leave running, and that no test leaves behind (tests/strays.py)."""

import signal
import subprocess
import time

import strays


def test_a_stray_is_stopped_however_long_its_command_line(tmp_path, monkeypatch):
    monkeypatch.setenv("COLUMNS", "80")  # where ps cuts a line on GitHub's Linux, with no variable set
    bin_dir = tmp_path / ("a-long-folder-name" * 6)
    bin_dir.mkdir()
    strays.install(bin_dir)
    stray = subprocess.Popen([bin_dir / "escape", bin_dir / "stray.pid", tmp_path / "home"])
    try:
        while not (bin_dir / "stray.pid").exists() or not (bin_dir / "stray.pid").read_text():
            time.sleep(0.01)

        strays.stop(bin_dir)

        assert stray.wait(timeout=5) == -signal.SIGKILL
    finally:
        stray.kill()
        stray.wait()
