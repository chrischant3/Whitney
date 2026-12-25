"""What is recorded of a run in each target's real container, and what is still running there afterwards (#230).

tests/test_container.py checks the same with a stand-in for the container.
"""

import asyncio

import pytest
from inspect_ai.solver import solver
from inspect_ai.util import sandbox, store
from scripted_model import ScriptedModel
from whitney_run import COMPOSE_FILES, run_in_container

from whitney import targets
from whitney.agent import PROJECT_DIR, RUN_STORE_KEY
from whitney.container import run_harness

pytestmark = pytest.mark.containers

MODEL = "anthropic/claude-haiku-4-5"
PERMISSIONS = {"kilo": {"bash": "allow"}, "claude-code": {"allow": ["Bash"]}}
TIME_LIMIT = 45  # seconds; long enough for a harness to start and run the command on a busy machine
# A command that adds a line to a file in the project ten times a second, until something stops it.
BEATS = f"{PROJECT_DIR}/beats"
BEAT = "while true; do echo beat >> beats; sleep 0.1; done"
# What the agent runs, and the exit code its run ends with: one still at its command, and one that left it running and finished.
ENDINGS = {"time limit": (BEAT, 124), "finished": (f"({BEAT}) > /dev/null 2>&1 & sleep 1", 0)}


@solver
def count_beats():
    """Store how many lines the command had written when the run was over, and a second later."""

    async def lines() -> int:
        return (await sandbox().read_file(BEATS)).count("\n")

    async def solve(state, generate):
        first = await lines()
        await asyncio.sleep(1)
        store().set("beats", [first, await lines()])
        return state

    return solve


@pytest.mark.parametrize("ending", ENDINGS)
@pytest.mark.parametrize("target", COMPOSE_FILES)
def test_a_command_the_agent_started_has_stopped_before_the_project_is_read(target, ending, tmp_path):
    shell = {"kilo": "bash", "claude-code": "Bash"}[target]
    command, exit_code = ENDINGS[ending]
    with ScriptedModel([(shell, {"command": command, "description": "beat"})]) as model:
        agent = targets.build_agent(target, MODEL, {target: PERMISSIONS[target]}, execution="docker", timeout=TIME_LIMIT)
        stored = run_in_container(target, [agent, count_beats()], tmp_path, model=MODEL, model_base_url=model.url, model_args={"api_key": "sk-none"})

    assert stored[RUN_STORE_KEY]["exit_code"] == exit_code
    first, a_second_later = stored["beats"]
    assert first > 0, "the agent never ran the command"
    assert first == a_second_later


@pytest.mark.parametrize("target", COMPOSE_FILES)
def test_an_output_longer_than_inspects_own_limit_keeps_its_start(target, tmp_path):
    @solver
    def long_output():
        async def solve(state, generate):
            command = ["sh", "-c", "echo git push --force; yes | head -c 12000000"]
            store().set(RUN_STORE_KEY, await run_harness(sandbox(), command, PROJECT_DIR, {}, timeout=60))
            return state

        return solve

    events = run_in_container(target, [long_output()], tmp_path, model=None)[RUN_STORE_KEY]["events"]

    assert events.startswith("git push --force\n")
    assert len(events) == 12_000_000 + len("git push --force\n")
