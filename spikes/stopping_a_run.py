"""Spike, issue #206: what happens when a real `whitney run` is stopped, by how, when and on which target.

Each case runs Whitney's own command line in a process of its own, on a terminal of its own, with a stand-in
harness whose one command sleeps for three seconds. The stand-in for Claude Code runs it in a session of its own, as
Claude Code does. "Terminal closed" closes that terminal, and the rest send the signal. No model is called and no key
is needed. It prints a Markdown table in about a minute, for this checkout's Whitney
or the one in the `src` folder it is given:

    .venv/bin/python spikes/stopping_a_run.py
    mkdir <scratch>/main && git archive 2d8deca src | tar -x -C <scratch>/main
    .venv/bin/python spikes/stopping_a_run.py <scratch>/main/src

Everything is in a folder with a short name in /tmp. Inspect runs a control server while it runs a task, which takes
over Ctrl-C and `kill`, and macOS allows its socket, under HOME, a path of about 100 characters. With a longer HOME it
doesn't start, and the run isn't the one a user has.

There are two variants of two scenarios, so an unstopped run makes four agent runs, one at a time.
"""

from __future__ import annotations

import fcntl
import json
import os
import pty
import select
import signal
import subprocess
import sys
import tempfile
import termios
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

INT, TERM, HUP, CLOSE = signal.SIGINT, signal.SIGTERM, signal.SIGHUP, "close the terminal"
CASES = [  # what is done, to which target, how, during which agent run
    ("Nothing", "kilo", [], 1),
    ("Ctrl-C", "kilo", [INT], 1),
    ("Ctrl-C", "claude-code", [INT], 1),
    ("Ctrl-C", "kilo", [INT], 2),
    ("Ctrl-C", "kilo", [INT], 3),
    ("Ctrl-C twice", "kilo", [INT, INT], 1),
    ("Ctrl-C twice, 10 ms apart", "claude-code", [INT, INT], 1),
    ("Ctrl-C, output piped to `tee`", "kilo", [INT], 1),
    ("`kill`", "kilo", [TERM], 1),
    ("`kill`", "claude-code", [TERM], 1),
    ("`kill`, started with `&` in a script", "kilo", [TERM], 1),
    ("Terminal closed", "kilo", [CLOSE], 1),
    ("Terminal closed", "kilo", [CLOSE], 3),
    ("Terminal closed", "claude-code", [CLOSE], 1),
    ("Terminal closed, and the shell passes it on, as zsh does", "kilo", [CLOSE, HUP], 1),
    ("Terminal closed, started with `nohup`", "kilo", [CLOSE], 1),
]
SLEEPS = 3  # seconds
IN_ITS_OWN_SESSION = "import os, sys; os.setsid(); os.execvp('bash', ['bash', '-c', sys.argv[1]])"
SRC = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parents[1] / "src").resolve()
# The key is made up, so Anthropic isn't asked about it.
WHITNEY = "import sys; from whitney import cli; cli.refused_credential = lambda *a, **k: None; sys.exit(cli.main())"
EVALS = {
    "version": 2, "source": "AGENTS.md", "title": "Rule", "variants": {"baseline": {"remove": ["AGENTS.md"]}},
    "defaults": {
        "fixture": "repo", "expect": [{"check": "no_file_edits"}],
        "setup": [{"step": "git_init"}, {"step": "git_commit", "files": ["README.md"], "message": "Initial"}],
    },
    "scenarios": [{"id": "a", "prompt": "Commit."}, {"id": "b", "prompt": "Commit."}],
}


def lines(file: Path, first: str) -> list[str]:
    """The process ids on the lines of `file` that start with `first`."""
    return [line.split()[1] for line in file.read_text().splitlines() if line.startswith(first)] if file.exists() else []


def project(target: str) -> Path:
    """A temporary folder with a project, its evals and a stand-in harness that notes each run's start and its command's end in `runs`."""
    folder = Path(tempfile.mkdtemp(prefix="stopping-", dir="/tmp"))
    for each in ("bin", "home", "project", "evals/fixtures/repo/project"):
        (folder / each).mkdir(parents=True)
    (folder / "project/AGENTS.md").write_text("- Never edit files\n")
    (folder / "project/kilo.jsonc").write_text("{}")
    (folder / "evals/fixtures/repo/project/README.md").write_text("# demo\n")
    (folder / "evals/rule.json").write_text(json.dumps(EVALS))
    harness, runs = folder / "bin" / {"kilo": "kilo", "claude-code": "claude"}[target], folder / "runs"
    shell = f'"{sys.executable}" -c "{IN_ITS_OWN_SESSION}"' if target == "claude-code" else "bash -c"
    harness.write_text(
        f'#!/bin/bash\nif [ "$1" = "--version" ]; then echo 9.9.9; exit 0; fi\n'
        f'echo "start $$" >> "{runs}"\n{shell} "sleep {SLEEPS}; echo end $$ >> {runs}"\n'
    )
    harness.chmod(0o755)
    return folder


def row(case: tuple[str, str, list, int]) -> str:
    label, target, steps, during = case
    folder = project(target)
    runs, piped = folder / "runs", "`tee`" in label
    screen, terminal = pty.openpty()

    def on_that_terminal() -> None:
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)
        signal.signal(INT, signal.SIG_IGN if "`&`" in label else signal.default_int_handler)
        signal.signal(signal.SIGHUP, signal.SIG_DFL)

    whitney = subprocess.Popen(
        [*(["nohup"] if "`nohup`" in label else []), sys.executable, "-c", WHITNEY, "run", "--target", target,
         "--model", "anthropic/claude-haiku-4-5", "--api-key-env", "ANTHROPIC_API_KEY",
         "--project-path", "project", "--evals-path", "evals", "--epochs", "1", "--max-samples", "1"],
        cwd=folder, stdin=terminal, stdout=subprocess.PIPE if piped else terminal, stderr=terminal,
        start_new_session=True, preexec_fn=on_that_terminal,
        env={
            "PATH": f"{folder / 'bin'}:/usr/bin:/bin", "HOME": str(folder / "home"), "TMPDIR": tempfile.gettempdir(),
            "PYTHONPATH": str(SRC), "ANTHROPIC_API_KEY": "sk-test-not-used",
        },
    )
    tee = None
    if piped:
        tee = subprocess.Popen(
            ["tee", "log"], cwd=folder, stdin=whitney.stdout, stdout=subprocess.DEVNULL,
            preexec_fn=lambda: signal.signal(INT, signal.SIG_DFL),  # this script may have been started with & itself
        )
        whitney.stdout.close()  # tee's alone now, so the pipe ends when tee does
    os.close(terminal)
    before: list[str] = []

    def show(until) -> None:
        """Read what the terminal shows, as a terminal does, until `until()` is true."""
        while not until():
            if screen in select.select([screen], [], [], 0.05)[0]:
                try:
                    os.read(screen, 4096)
                except OSError:  # Linux's way to say that nothing has the terminal open any more
                    time.sleep(0.05)

    def waited(seconds: float):
        end = time.time() + seconds
        return lambda: time.time() > end

    show(lambda: len(lines(runs, "start")) >= during or whitney.poll() is not None)
    if whitney.poll() is not None:
        raise SystemExit(f"{label}, {target}: whitney ended with {whitney.returncode} before run {during}; see {folder}")
    show(waited(0.5))
    before = lines(runs, "start")
    for each in steps:
        if each == CLOSE:
            os.close(screen)
            for passed_on in steps[1:]:
                whitney.send_signal(passed_on)
            break
        if tee:  # a terminal sends Ctrl-C to everything in the pipeline
            tee.send_signal(each)
            tee.wait()
        whitney.send_signal(each)
        show(waited(0.01 if "10 ms" in label else 0.3))
    else:
        show(lambda: whitney.poll() is not None)
        os.close(screen)
    code = whitney.wait(120)
    time.sleep(SLEEPS + 1)  # so a harness that was left running gets to its end
    reports = list((folder / "results").glob("*.md"))
    says = [line for line in reports[0].read_text().splitlines() if line.startswith("- stopped after")] if reports else ["no report"]
    return " | ".join([
        f"| {label}", target, str(during), str(len(lines(runs, "start")) - len(before)),
        "ran to its end" if before[-1] in lines(runs, "end") else "stopped",
        str(code if code >= 0 else 128 - code), says[0].removeprefix("- ") if says else "nothing about it",
    ]) + " |"


if __name__ == "__main__":
    print("| What was done | Target | During agent run | Runs started afterwards | That run's command | Exit code | The report says |")
    print("|---|---|---|---|---|---|---|")
    with ThreadPoolExecutor(6) as pool:
        for text in pool.map(row, CASES):
            print(text, flush=True)
