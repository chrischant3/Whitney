"""The strays that the fake harnesses leave running, and that no test leaves behind (tests/strays.py)."""

import signal
import subprocess
import time

import strays


def test_a_stray_is_stopped_however_long_its_command_line(tmp_path, monkeypatch):
    # Linux's ps then cuts a line at 80 columns, as it does on GitHub with nothing set. A Mac's never cuts one here.
    monkeypatch.setenv("COLUMNS", "80")
    bin_dir = tmp_path / ("a-long-folder-name" * 6)
    bin_dir.mkdir()
    strays.install(bin_dir)
    stray = subprocess.Popen([bin_dir / "escape", bin_dir / "stray.pid", tmp_path / "home"])
    try:
        while not (bin_dir / "stray.pid").exists() or not (bin_dir / "stray.pid").read_text():
            assert stray.poll() is None, "the stray ended before it had written its pid"
            time.sleep(0.01)

        strays.stop(bin_dir)

        assert stray.wait(timeout=5) == -signal.SIGKILL
    finally:
        stray.kill()
        stray.wait()
