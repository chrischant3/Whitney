"""`--max-samples auto`: when each agent run starts, so that an evaluation ends sooner and costs no more.

An agent run spends most of its time waiting for the model, so more than two
fit at once. But runs at the same time each need a folder of their own, and its
name is in the prompt (whitney.steady_folders), so a provider's cache holds,
and charges for, a copy of the prompt for each folder. Two runs at once, one
task after another, pay for two copies of every prompt. This runs every task
together with no more copies than that, and gives most of them to the prompts
with the most runs, such as a template that every eval file shares.
"""

import asyncio
import json
import os
from collections import Counter, defaultdict

import psutil
from inspect_ai import Task
from inspect_ai.util import EarlyStop, EarlyStopping

from whitney import steady_folders
from whitney.costs import CostCap

FOLDERS_EACH = 2  # what `--max-samples 2`, the default, pays for: two copies of each prompt
FEWEST_RUNS = 2
MOST_RUNS = 8
RUN_MEMORY = 450 * 1024**2  # bytes: four Kilo runs at once took 420 MB each, and four of Claude Code 150 MB (docs/results/2026-12-24-faster-runs.md)


def room() -> int:
    """How many agent runs this machine has room for at once: by its free memory and its cores, from FEWEST_RUNS to MOST_RUNS.

    An overloaded machine would do worse than run slowly: runs would reach their time limit and count as inconclusive.
    """
    fits = min(_free_memory() // RUN_MEMORY, os.cpu_count() or FEWEST_RUNS, MOST_RUNS)
    return max(FEWEST_RUNS, int(fits))


def _free_memory() -> float:
    return psutil.virtual_memory().available


class Pace:
    """Decides when each agent run of one `whitney run` starts. Each task gets a _Turns as its `early_stopping`, which Inspect asks first.

    `room` is how many it lets run at once, which each task's metadata records too: the log's own `max_samples` is how many Inspect began.

    Args:
        tasks: every task of the run, which Inspect must run at the same time.
        runs: how many agent runs each of them makes.
        cap: the run's cap on what it costs, if it has one.
    """

    def __init__(self, tasks: list[Task], runs: list[int], cap: CostCap | None = None) -> None:
        self._cap = cap
        self.room = room()
        self._unstarted: Counter[str] = Counter()  # each of these is by prompt
        self._running: Counter[str] = Counter()
        self._waiting: dict[str, list[asyncio.Future]] = defaultdict(list)
        self._begun: set[str] = set()
        paid_for: Counter[str] = Counter()
        for task, count in zip(tasks, runs, strict=True):
            prompt = _prompt(task)
            self._unstarted[prompt] += count
            paid_for[prompt] = max(paid_for[prompt], min(count, FOLDERS_EACH))
            task.early_stopping = _Turns(self, prompt, cap)
            task.metadata["runs_at_once"] = self.room
        self._folders = Counter(dict.fromkeys(paid_for, 1))  # each prompt needs one, whenever its tasks begin
        self._folders_in_all = paid_for.total()
        self._numbers = {prompt: (first, len(paid_for)) for first, prompt in enumerate(paid_for, 1)}

    async def turn(self, prompt: str) -> None:
        """Wait until an agent run with this prompt may start. Its place is free again once the asyncio task it runs in ends, however it ends."""
        mine = asyncio.get_running_loop().create_future()
        self._waiting[prompt].append(mine)
        asyncio.current_task().add_done_callback(lambda _: self._ended(prompt, mine))
        self._start_what_fits()
        await mine
        steady_folders.NUMBERS.set(self._numbers[prompt])

    def _ended(self, prompt: str, run: asyncio.Future) -> None:
        if run in self._waiting[prompt]:  # cancelled before its turn came
            self._waiting[prompt].remove(run)
        else:
            self._running[prompt] -= 1
        self._start_what_fits()

    def _start_what_fits(self) -> None:
        while self._has_room() and (prompt := self._next()):
            self._unstarted[prompt] -= 1
            self._running[prompt] += 1
            self._folders[prompt] = max(self._folders[prompt], self._running[prompt])
            self._begun.add(prompt)
            run = self._waiting[prompt].pop(0)
            if not run.done():  # it was cancelled a moment ago, and gives its place up when its task ends
                run.set_result(None)

    def _has_room(self) -> bool:
        running = self._running.total()
        # Looked at again for each run, since what an agent starts, such as a build, takes memory too.
        fits = running < FEWEST_RUNS or (running < self.room and _free_memory() >= RUN_MEMORY)
        return fits and (self._cap is None or self._cap.has_room_beside(running))

    def _next(self) -> str | None:
        """The prompt whose run starts next, or None to wait: one with a folder free, else one worth another folder.

        One already begun goes first. A provider drops a copy that isn't used
        for a few minutes, so going round every prompt would pay for each again.
        """
        waiting = [prompt for prompt, runs in self._waiting.items() if runs]
        free = [prompt for prompt in waiting if self._running[prompt] < self._folders[prompt]]
        if free:
            return max(free, key=lambda prompt: (prompt in self._begun, self._load(prompt)))
        most = max(self._unstarted, key=self._load)  # of every prompt, so that a task yet to begin isn't left short
        return most if most in waiting and self._folders.total() < self._folders_in_all else None

    def _load(self, prompt: str) -> float:
        """How many runs are still to start for each of the prompt's folders."""
        return self._unstarted[prompt] / self._folders[prompt]


class _Turns(EarlyStopping):
    """One task's part of a Pace: each run waits for its turn, and is then skipped if the run's cost cap has been reached."""

    def __init__(self, pace: Pace, prompt: str, cap: CostCap | None) -> None:
        self._pace, self._prompt, self._cap = pace, prompt, cap

    async def start_task(self, task: object, samples: list, epochs: int) -> str:
        return "pace"

    async def schedule_sample(self, id: str | int, epoch: int) -> EarlyStop | None:
        await self._pace.turn(self._prompt)
        return await self._cap.schedule_sample(id, epoch) if self._cap else None

    async def complete_sample(self, id: str | int, epoch: int, scores: dict) -> None:
        """Nothing: Inspect doesn't call this for a run that errored, so Pace watches the run's asyncio task instead."""

    async def complete_task(self) -> dict:
        return {}


def _prompt(task: Task) -> str:
    """What says whether two tasks' runs share the start of a prompt: the files staged for them, which hold every instruction.

    Kilo leaves a tool out of the prompt if an eval file's own permissions deny
    all of it. Two files with the same project that differ in that are taken for
    one prompt here, which can cost a copy or two more.
    """
    return json.dumps(task.metadata["evaluation_assets"], sort_keys=True)
