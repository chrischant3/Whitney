"""Running a harness in its Docker sandbox, which both agents do in the same way.

Inspect's `exec` is made for short commands, and three of its defaults are
wrong for an agent: it starts a command again when `docker` is slow to
return, it keeps only the last 10 MiB of output, and it stops only the
command itself at the time limit.
"""

import contextlib

from inspect_ai.util import SandboxEnvironment, override_sandbox_output_limit

# The record of a run whose harness has been started. The agent stores it first, so a run that breaks part
# way has a record without a cost, and a cost cap knows that it may have spent something (costs.CostCap).
STARTED = {"exit_code": None, "events": "", "stderr": ""}
OUTPUT_LIMIT = 200 * 1024**2  # bytes, each for stdout and stderr; past it Inspect drops the start and says nothing
VERSION_TIMEOUT = 30  # seconds; as cli.VERSION_TIMEOUT: `--version` answers at once
MAX_VERSION_LENGTH = 200  # as cli.MAX_VERSION_LENGTH: a long first line is something else

# In the harness's environment, so in that of every command it starts, whichever process group each is in.
# Inspect's own processes in the container, such as the bridge, don't have it.
# A plain name: an agent that prints its environment shouldn't read there that it's being tested.
MARK = "AGENT_SESSION"
# Kills every process with the variable it's given, looking again until it finds none, since one can start another meanwhile.
# The images have no `ps` or `pkill`. A process that has just gone, or is root's, can't be read.
KILL_MARKED = """
import contextlib, os, signal, sys
found = True
while found:
    found = False
    for pid in filter(str.isdigit, os.listdir("/proc")):
        with contextlib.suppress(OSError), open(f"/proc/{pid}/environ", "rb") as environ:
            if sys.argv[1].encode() in environ.read().split(bytes(1)):
                os.kill(int(pid), signal.SIGKILL)
                found = True
"""
KILL_TIMEOUT = 30  # seconds
MAY_BE_RUNNING = "whitney: something the agent started may still be running, and changing the project"


async def run_harness(sbox: SandboxEnvironment, command: list[str], cwd: str, env: dict[str, str], timeout: int) -> dict:
    """Run `command` in the container once, and return {exit_code, events (stdout), stderr}; 124 on timeout.

    Nothing it started is still running when this returns, so the project
    stays as it is while the run is scored. The exception is a process that was
    started with an environment of its own, as by `env -i`. If that can't be
    checked, because Docker is too slow, the run is recorded all the same and
    its stderr says so.
    """
    try:
        with override_sandbox_output_limit(OUTPUT_LIMIT, "exec"):
            done = await sbox.exec(command, cwd=cwd, env=env | {MARK: "1"}, timeout=timeout, timeout_retry=False)
        run = {"exit_code": done.returncode, "events": done.stdout, "stderr": done.stderr}
    except TimeoutError:  # a local run records the same (agent.run_process)
        run = {"exit_code": 124, "events": "", "stderr": f"{' '.join(command[:2])} timed out after {timeout}s"}
    stopped = False
    with contextlib.suppress(TimeoutError):
        # Inspect runs only as many `docker` commands at once as there are processors, and each agent is one for as long
        # as it runs. Queued, this could wait for another agent to finish, with the project still changing.
        clean_up = await sbox.exec(["python3", "-I", "-c", KILL_MARKED, f"{MARK}=1"], timeout=KILL_TIMEOUT, concurrency=False)
        stopped = clean_up.returncode == 0
    if not stopped:
        run["stderr"] += f"\n{MAY_BE_RUNNING}"
    return run


async def harness_version(sbox: SandboxEnvironment, program: str) -> str | None:
    """The first line the container's `<program> --version` prints, cut as cli.harness_version cuts the host's; None if it fails."""
    try:
        done = await sbox.exec([program, "--version"], timeout=VERSION_TIMEOUT)
    except TimeoutError:
        return None
    lines = done.stdout.strip().splitlines() if done.returncode == 0 else []
    return lines[0].strip()[:MAX_VERSION_LENGTH] or None if lines else None
