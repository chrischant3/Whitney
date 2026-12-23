"""Spike, issue #206: what Inspect's `eval` returns and saves when Ctrl-C comes at each point of a run.

`whitney.interrupts.ctrl_c_noticed` exists because of the answer, so run this again when the inspect-ai pin moves:

    .venv/bin/python spikes/interrupting_inspect.py

Each point is a process of its own, which runs two samples on Inspect's own mock model and sends itself one SIGINT
just before or just after the named function of Inspect's. It prints a Markdown table and calls no real model.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

import anyio
import inspect_ai._eval.run
import inspect_ai._eval.task.log
from inspect_ai import Task
from inspect_ai import eval as inspect_eval
from inspect_ai.dataset import Sample
from inspect_ai.log import list_eval_logs, read_eval_log
from inspect_ai.solver import solver

from whitney.interrupts import ctrl_c_noticed

LOGGER = inspect_ai._eval.task.log.TaskLogger
FUNCTIONS = {  # in the order they are called
    "TaskLogger.init": (LOGGER, "init"),
    "task_run": (inspect_ai._eval.run, "task_run"),
    "TaskLogger.log_start": (LOGGER, "log_start"),
    "TaskLogger.complete_sample": (LOGGER, "complete_sample"),
    "TaskLogger.log_finish": (LOGGER, "log_finish"),
}
POINTS = [  # in the order they come
    "nowhere", "before TaskLogger.init", "after TaskLogger.init", "before task_run", "before TaskLogger.log_start",
    "after TaskLogger.log_start", "in a sample", "before TaskLogger.complete_sample", "after TaskLogger.complete_sample",
    "before TaskLogger.log_finish", "after TaskLogger.log_finish, at once", "after TaskLogger.log_finish", "after task_run",
]


def press_at(point: str) -> str:
    """Run Inspect with Ctrl-C pressed at `point`, and give the table's row for it."""
    pressed = []

    def press() -> None:
        if not pressed:
            pressed.append(True)
            os.kill(os.getpid(), signal.SIGINT)

    when, _, rest = point.partition(" ")
    name, _, at_once = rest.partition(", ")
    if name in FUNCTIONS:
        owner, attribute = FUNCTIONS[name]
        real = getattr(owner, attribute)

        async def pressing(*args, **kwargs):
            if when == "before":
                press()
                await anyio.sleep(0)  # where a cancelled task ends
            result = await real(*args, **kwargs)
            if when == "after":
                press()
                if not at_once:
                    await anyio.sleep(0)
            return result

        setattr(owner, attribute, pressing)

    @solver
    def waits():
        async def solve(state, generate):
            if point == "in a sample":
                press()
            await anyio.sleep(0.1)
            return state

        return solve

    signal.signal(signal.SIGINT, signal.default_int_handler)
    log_dir, returned = tempfile.mkdtemp(prefix="interrupting-inspect-"), "raised `KeyboardInterrupt`"
    with ctrl_c_noticed() as ctrl_c:
        logs = inspect_eval(
            Task(dataset=[Sample(input="x", id="a"), Sample(input="x", id="b")], solver=waits(), name="t"),
            model="mockllm/model", display="none", log_dir=log_dir, max_samples=1,
        )
        returned = f"returned {[log.status for log in logs]}"
    saved = [read_eval_log(info.name, header_only=True).status for info in list_eval_logs(log_dir)]
    return f"| {point} | {returned} | {', '.join(saved) or 'none'} | {'yes' if ctrl_c.is_set() else 'no'} |"


if __name__ == "__main__":
    if len(sys.argv) > 1:
        print(press_at(sys.argv[1]))
    else:
        print("| Ctrl-C pressed | `eval` | Log saved | Noticed |\n|---|---|---|---|")
        env = {**os.environ, "HOME": tempfile.mkdtemp(prefix="inspect-", dir="/tmp")}
        with ThreadPoolExecutor(4) as pool:
            for out in pool.map(lambda point: subprocess.run([sys.executable, __file__, point], capture_output=True, text=True, check=True, env=env), POINTS):
                print(next(line for line in out.stdout.splitlines() if line.startswith("| ")), flush=True)
