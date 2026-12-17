"""Processes an agent leaves running after its harness exits, for the fake harnesses' tests (issue #125).

A fake `claude` or `kilo` can start one of two strays, each of which writes
into a folder as fast as it can, as a build the agent started would:

- `stray` (FAKE_STRAY in the fake's controls) stays in the harness's process
  group, so the runner's kill reaches it;
- `escape` (FAKE_ESCAPE) starts a session of its own, so nothing the runner
  does can stop it, and a folder it writes into may not be removable.

Each writes its pid to stray.pid in the fakes' bin folder, which the run
doesn't remove. `install` puts the escape script there; `stop` is for a
fixture's teardown, so a failed test never leaves a writer behind.
"""

import contextlib
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

# The shell lines a fake runs. FAKE_STRAY or FAKE_ESCAPE names the folder to write into: "home" or "project" ($PWD).
SHELL = r"""
stray_into() { case "$1" in home) echo "$HOME" ;; *) echo "$PWD" ;; esac; }
wait_for_stray() {
  i=0
  while [ ! -s "$BIN/stray.pid" ] && [ $i -lt 500 ]; do sleep 0.01; i=$((i+1)); done
  [ -s "$BIN/stray.pid" ] || { echo "the stray didn't start" >&2; exit 70; }
  sleep 0.2
}
BIN="$(dirname "$0")"
if [ -n "$FAKE_STRAY" ]; then
  sh -c 'echo $$ > "$1/stray.pid"; i=0; while :; do i=$((i+1)); mkdir -p "$2/build/$i"; : > "$2/build/$i/out"; done' \
    stray "$BIN" "$(stray_into "$FAKE_STRAY")" </dev/null >/dev/null 2>&1 &
  wait_for_stray
fi
if [ -n "$FAKE_ESCAPE" ]; then
  "$BIN/escape" "$BIN/stray.pid" "$(stray_into "$FAKE_ESCAPE")" </dev/null >/dev/null 2>&1 &
  wait_for_stray
fi
"""

ESCAPE = f"""#!{sys.executable}
import os, pathlib, sys
os.setsid()
pathlib.Path(sys.argv[1]).write_text(str(os.getpid()))
build, i = pathlib.Path(sys.argv[2]) / "build", 0
while True:
    i += 1
    (build / str(i)).mkdir(parents=True)
    (build / str(i) / "out").touch()
"""


def install(bin_dir: Path) -> None:
    (bin_dir / "escape").write_text(ESCAPE)
    (bin_dir / "escape").chmod(0o755)


def pid(bin_dir: Path) -> int:
    return int((bin_dir / "stray.pid").read_text())


def gone(bin_dir: Path, within: float = 2.0) -> bool:
    """True once the stray no longer runs; a killed one can take a moment to be reaped."""
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        if not _running(pid(bin_dir)):
            return True
        time.sleep(0.02)
    return False


def stop(bin_dir: Path) -> None:
    """Kill the stray if it still runs; a pid that now names another process is left alone."""
    if (bin_dir / "stray.pid").exists() and _running(pid(bin_dir)):
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid(bin_dir), signal.SIGKILL)


def _running(number: int) -> bool:
    command = subprocess.run(["ps", "-o", "stat=,command=", "-p", str(number)], capture_output=True, text=True).stdout
    # A zombie ("Z") has stopped writing; a reused pid wouldn't run one of these strays.
    return bool(command) and not command.lstrip().startswith("Z") and ("stray" in command or "escape" in command)
