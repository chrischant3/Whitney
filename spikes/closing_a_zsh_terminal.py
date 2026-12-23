"""Spike, issue #206: close a real zsh terminal while `whitney run` runs in it, 12 times on each target.

zsh passes the closed terminal's signal on to what it runs, so Whitney gets it twice within a millisecond, and a
second one can hang Inspect. Once in 12 shows nothing, so this repeats it. No model is called and no key is needed.
It prints a line for each target in about a minute, for this checkout's Whitney or the one in the `src` folder it is
given, as stopping_a_run.py does:

    .venv/bin/python spikes/closing_a_zsh_terminal.py
"""

from __future__ import annotations

import os
import pty
import select
import shlex
import signal
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

from stopping_a_run import SLEEPS, SRC, WHITNEY, lines, project

TIMES, LONGEST = 12, 60  # LONGEST: the seconds Whitney has to end in


def close_during_a_run(target: str) -> str:
    """Start Whitney in zsh, close the terminal during the first agent run, and say how that ended."""
    folder = project(target)
    runs, pid_file = folder / "runs", folder / "pid"
    (folder / "whitney.py").write_text(f"import os; open('pid', 'w').write(str(os.getpid()))\n{WHITNEY}\n")
    command = [
        sys.executable, "-P", "whitney.py", "run", "--target", target, "--model", "anthropic/claude-haiku-4-5",
        "--api-key-env", "ANTHROPIC_API_KEY", "--project-path", "project", "--evals-path", "evals", "--epochs", "1",
        "--max-samples", "1",
    ]
    env = {
        "PATH": f"{folder / 'bin'}:/usr/bin:/bin", "HOME": str(folder / "home"), "TMPDIR": tempfile.gettempdir(),
        "PYTHONPATH": str(SRC), "ANTHROPIC_API_KEY": "sk-test-not-used", "TERM": "xterm-256color",
    }
    shell, screen = pty.fork()
    if shell == 0:
        os.closerange(3, 1024)  # the other terminals, which this shell would keep open
        signal.signal(signal.SIGINT, signal.default_int_handler)
        signal.signal(signal.SIGHUP, signal.SIG_DFL)
        os.chdir(folder)
        os.execvpe("zsh", ["zsh", "-f", "-i"], env)
    time.sleep(0.3)
    os.write(screen, f"{shlex.join(command)}\n".encode())
    while not lines(runs, "start"):
        if screen in select.select([screen], [], [], 0.05)[0]:
            os.read(screen, 4096)
    time.sleep(0.3)
    os.close(screen)
    closed, whitney = time.time(), int(pid_file.read_text())
    os.waitpid(shell, 0)
    while running(whitney):
        if time.time() - closed > LONGEST:
            os.kill(whitney, signal.SIGKILL)
            return "hung"
        time.sleep(0.05)
    time.sleep(SLEEPS + 1)  # so a harness that was left running gets to its end
    reports = list((folder / "results").glob("*.md"))
    if not reports:
        return "no report"
    if lines(runs, "end") or len(lines(runs, "start")) > 1:
        return "an agent ran on"
    return "stopped, with a report" if "interrupted" in reports[0].read_text() else "the report doesn't say so"


def running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


if __name__ == "__main__":
    for target in ("kilo", "claude-code"):
        with ThreadPoolExecutor(4) as pool:
            ends = list(pool.map(close_during_a_run, [target] * TIMES))
        print(f"{target}: " + ", ".join(f"{ends.count(end)} {end}" for end in sorted(set(ends))), flush=True)
