"""Stopping a harness that is still running stops the commands it started too, whichever process group each is in (#206).

Claude Code starts each shell command in a session of its own, which a kill of
the harness's own process group doesn't reach. `set -m` gives the commands of
the stand-in here a group each, which it doesn't reach either.
"""

import asyncio
import os
import signal
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from whitney import agent
from whitney.agent import run_process

HANGS_FOR = 30  # seconds, longer than any test here waits
# A harness that waits for a command, which waits for one of its own.
HARNESS = f"""
echo $$ > harness
set -m
bash -c 'set -m; sleep {HANGS_FOR} & echo $! > deepest; wait' &
echo $! > command
wait
"""


def outlives(pid: str) -> bool:
    """Whether the process is still running two seconds on. One that has ended but not been collected (Z) isn't."""
    assert pid, "no process id: whatever should have written it hadn't yet"  # `ps` lists nothing for "", as if it had ended
    for _ in range(20):
        state = subprocess.run(["/bin/ps", "-o", "stat=", "-p", pid], capture_output=True, text=True).stdout.strip()
        if not state or state.startswith("Z"):
            return False
        time.sleep(0.1)
    os.kill(int(pid), signal.SIGKILL)
    return True


async def _run(folder, timeout: int, harness: str = HARNESS) -> dict:
    return await run_process(["bash", "-c", harness], folder, {"PATH": "/usr/bin:/bin"}, timeout, "the harness")


def _run_past_its_limit(folder, harness: str, *pids: str) -> tuple[dict, int, float]:
    """Run a harness that is still busy when its time limit is up: what the run gave, its limit, and how long it took.

    On a busy machine bash can take longer than a second to write the files in `pids`. A run stopped before then has
    nothing to show, so it is done again with a longer limit (#242). The limits add up to less than the 30 seconds a
    test has in a mutation run.
    """
    for limit in (1, 5, 14):
        for name in pids:
            (folder / name).unlink(missing_ok=True)  # one left from the run before would be read as this one's
        began = time.monotonic()
        ended = asyncio.run(_run(folder, limit, harness))
        took = time.monotonic() - began
        assert took >= limit, f"ended before its {limit}-second limit: {ended}"
        if all((folder / name).exists() and (folder / name).read_text().strip() for name in pids):
            return ended, limit, took
    pytest.fail(f"the harness wasn't under way after {limit} seconds")


async def _deepest_is_under_way(folder) -> None:
    while not ((folder / "deepest").exists() and (folder / "deepest").read_text()):
        await asyncio.sleep(0.02)


async def _run_and_cancel(folder, harness: str = HARNESS, ctrl_c: bool = False, until_it_ends: bool = False) -> None:
    """Start the harness, and cancel the run, or press Ctrl-C, once its deepest command is under way."""
    run = asyncio.create_task(_run(folder, HANGS_FOR, harness))
    await _deepest_is_under_way(folder)
    if ctrl_c:
        signal.raise_signal(signal.SIGINT)
    else:
        run.cancel()
    while until_it_ends and not run.done():
        await asyncio.sleep(0)
        run.cancel()
    await run


def _left(folder) -> list[str]:
    """Which of the harness and its commands are still running."""
    return [name for name in ("harness", "command", "deepest") if outlives((folder / name).read_text().strip())]


def test_a_cancelled_harness_takes_its_commands_with_it(tmp_path):
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(_run_and_cancel(tmp_path))

    assert _left(tmp_path) == []


@pytest.fixture
def slow_start(tmp_path, monkeypatch):
    """The harness's output not connected until a while after its deepest command is under way.

    Connecting it takes a few milliseconds, in which the harness is already running (#222).
    """
    connect = asyncio.BaseEventLoop.connect_read_pipe

    async def slowly(*args):
        await _deepest_is_under_way(tmp_path)
        await asyncio.sleep(0.5)
        return await connect(*args)

    monkeypatch.setattr(asyncio.BaseEventLoop, "connect_read_pipe", slowly)


@pytest.mark.parametrize("until_it_ends", [False, True], ids=["once", "again-and-again-as-inspect-does"])
def test_a_harness_cancelled_while_it_is_being_started_takes_its_commands_with_it(tmp_path, slow_start, until_it_ends):
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(_run_and_cancel(tmp_path, until_it_ends=until_it_ends))

    assert _left(tmp_path) == []


def test_a_harness_being_started_when_asyncio_is_interrupted_takes_its_commands_with_it(tmp_path, slow_start):
    """As when `kill` stops a run whose shell has Ctrl-C ignored: asyncio then cancels all it is doing, the start included."""
    async def run_and_interrupt():
        run = asyncio.create_task(_run(tmp_path, HANGS_FOR))  # kept, or Python may collect it
        await _deepest_is_under_way(tmp_path)
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        asyncio.run(run_and_interrupt())

    assert _left(tmp_path) == []


def test_a_harness_that_times_out_takes_its_commands_with_it(tmp_path):
    ended, limit, took = _run_past_its_limit(tmp_path, HARNESS, "harness", "command", "deepest")

    assert ended == {"exit_code": 124, "events": "", "stderr": f"the harness timed out after {limit}s"}
    assert took < 20  # it doesn't wait for the commands, which hold the harness's output open
    assert _left(tmp_path) == []


def test_a_harness_that_closes_its_output_first_still_runs_to_its_end(tmp_path):
    ended = asyncio.run(_run(tmp_path, HANGS_FOR, "echo done; exec >&- 2>&-; sleep 0.5; exit 3"))

    assert ended == {"exit_code": 3, "events": "done\n", "stderr": ""}


def test_a_harness_that_closes_its_output_just_before_it_ends_doesnt_hold_the_run_up(tmp_path):
    def takes() -> float:
        started = time.monotonic()
        asyncio.run(_run(tmp_path, HANGS_FOR, "exec >&- 2>&-; sleep 0.1"))
        return time.monotonic() - started

    assert any(takes() < 1 for _ in range(5))  # one is enough: a busy machine can slow any of them


def test_a_harness_that_closes_its_output_first_can_still_time_out(tmp_path):
    ended, _, _ = _run_past_its_limit(tmp_path, f"echo $$ > harness; exec >&- 2>&-; sleep {HANGS_FOR}", "harness")

    assert ended["exit_code"] == 124
    assert not outlives((tmp_path / "harness").read_text().strip())


def test_a_run_ends_at_its_time_limit_whatever_still_holds_its_output_open(tmp_path):
    """A command left in the background can't be found once the harness has ended, so it runs on, but isn't waited for."""
    ended, _, took = _run_past_its_limit(tmp_path, f"set -m; sleep {HANGS_FOR} & echo $! > deepest", "deepest")

    assert ended["exit_code"] == 124
    assert took < 20
    os.kill(int((tmp_path / "deepest").read_text()), signal.SIGKILL)


def test_a_harness_that_fills_one_output_before_the_other_isnt_held_up(tmp_path):
    fill = "head -c 200000 /dev/zero"  # more than a pipe holds, so the harness waits until it is read

    ended = asyncio.run(_run(tmp_path, HANGS_FOR, f"{fill} >&2; {fill}; {fill} >&2"))

    assert (ended["exit_code"], len(ended["events"]), len(ended["stderr"])) == (0, 200_000, 400_000)


def test_a_run_that_times_out_doesnt_spoil_the_next(tmp_path):
    async def one_after_the_other():
        return [await _run(tmp_path, 1, f"sleep {HANGS_FOR}"), await _run(tmp_path, HANGS_FOR, "echo hi")]

    first, second = asyncio.run(one_after_the_other())

    assert first["exit_code"] == 124
    assert second == {"exit_code": 0, "events": "hi\n", "stderr": ""}


def test_other_programs_are_left_running(tmp_path):
    other = subprocess.Popen(["sleep", str(HANGS_FOR)], start_new_session=True)
    try:
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(_run_and_cancel(tmp_path))

        assert other.poll() is None
    finally:
        other.kill()
        other.wait()


@pytest.fixture
def ps(monkeypatch):
    """`ps(look)` has `look(real)` answer when the harness's commands are looked up; `real()` runs the real `ps`."""
    run = subprocess.run

    def ps(look):
        def looked_up(command, *args, **kwargs):
            return look(lambda: run(command, *args, **kwargs)) if command[0] == "ps" else run(command, *args, **kwargs)

        monkeypatch.setattr("whitney.agent.subprocess.run", looked_up)

    return ps


def test_whitneys_own_process_group_is_never_killed(tmp_path, ps, monkeypatch):
    """It would be, with the shell or CI runner that started Whitney, if a harness ever came to share it."""
    own, kill, asked = os.getpgrp(), os.killpg, []

    def all_but_ours(group, number):
        asked.append(group)
        if group != own:
            kill(group, number)

    ps(lambda real: SimpleNamespace(stdout=f"99999 {(tmp_path / 'harness').read_text().strip()} {own}\n"))
    monkeypatch.setattr("whitney.agent.os.killpg", all_but_ours)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(_run_and_cancel(tmp_path, f"echo $$ > harness; echo > deepest; sleep {HANGS_FOR}"))

    assert own not in asked
    assert not outlives((tmp_path / "harness").read_text().strip())


def test_the_harness_is_stopped_on_a_machine_without_ps(tmp_path, ps):
    def missing(real):
        raise FileNotFoundError(2, "No such file or directory", "ps")

    ps(missing)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(_run_and_cancel(tmp_path))

    assert "harness" not in _left(tmp_path)


@pytest.mark.parametrize("cancelled", [False, True], ids=["timed-out", "cancelled"])
def test_the_harness_is_stopped_when_ps_ends_part_way(tmp_path, monkeypatch, cancelled):
    """Its last line may be cut short, so it isn't used: 12 of 1234 is another program's group."""
    other = subprocess.Popen(["sleep", str(HANGS_FOR)], start_new_session=True)
    quiet = f"exec > /dev/null 2>&1\n{HARNESS}"  # its commands, left running here, would hold its output open
    ps_script = tmp_path / "bin" / "ps"
    ps_script.parent.mkdir()
    ps_script.write_text(f'#!/bin/bash\necho 99999 $(cat "{tmp_path}/harness") {other.pid}\nexit 1\n')
    ps_script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{ps_script.parent}:/usr/bin:/bin")
    try:
        if cancelled:
            with pytest.raises(asyncio.CancelledError):
                asyncio.run(_run_and_cancel(tmp_path, quiet))
        else:
            ended, _, _ = _run_past_its_limit(tmp_path, quiet, "harness", "command", "deepest")
            assert ended["exit_code"] == 124

        assert "harness" not in _left(tmp_path)
        assert other.poll() is None
    finally:
        other.kill()
        other.wait()


def test_the_harness_and_its_commands_are_stopped_when_there_is_no_thread_to_be_had(tmp_path, monkeypatch):
    def none_left(thread):
        raise RuntimeError("can't start new thread")

    async def run_and_cancel():
        run = asyncio.create_task(_run(tmp_path, HANGS_FOR))
        while not ((tmp_path / "deepest").exists() and (tmp_path / "deepest").read_text()):
            await asyncio.sleep(0.02)
        monkeypatch.setattr("whitney.agent.threading.Thread.start", none_left)
        run.cancel()
        try:
            await run
        finally:
            monkeypatch.undo()

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(run_and_cancel())

    assert _left(tmp_path) == []


def test_a_second_ctrl_c_doesnt_spare_the_commands(tmp_path, ps):
    def pressed_meanwhile(real):
        os.kill(os.getpid(), signal.SIGINT)
        time.sleep(0.2)
        return real()

    ps(pressed_meanwhile)
    before = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        with pytest.raises(KeyboardInterrupt):
            asyncio.run(_run_and_cancel(tmp_path, ctrl_c=True))
    finally:
        signal.signal(signal.SIGINT, before)

    assert _left(tmp_path) == []


def test_ctrl_c_in_the_terminal_doesnt_reach_ps(tmp_path, monkeypatch):
    # A terminal sends Ctrl-C to its whole process group, so this `ps` has an answer only when it leads one of its own.
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "ps").write_text('#!/bin/bash\n[ $(/bin/ps -o pgid= -p $$) -eq $$ ] && exec /bin/ps "$@"\n')
    (tmp_path / "bin" / "ps").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:/usr/bin:/bin")

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(_run_and_cancel(tmp_path))

    assert _left(tmp_path) == []


def test_a_harness_starts_no_more_commands_once_it_is_being_stopped(tmp_path, ps):
    def slow(real):
        listed = real()
        time.sleep(0.5)
        return listed

    ps(slow)
    harness = f"set -m; while true; do sleep {HANGS_FOR} & echo $! >> commands; echo > deepest; sleep 0.05; done"

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(_run_and_cancel(tmp_path, harness=harness))

    assert [pid for pid in (tmp_path / "commands").read_text().split() if outlives(pid)] == []


def test_a_harness_that_has_ended_isnt_looked_up(tmp_path, ps):
    """Its process id may be another program's by the time limit, which its background command holds the run open until."""
    other = subprocess.Popen(["sleep", str(HANGS_FOR)], start_new_session=True)

    def given_to_another_program(real):
        return SimpleNamespace(stdout=f"{other.pid} {(tmp_path / 'harness').read_text().strip()} {other.pid}\n")

    ps(given_to_another_program)
    try:
        asyncio.run(_run(tmp_path, 1, "echo $$ > harness; set -m; sleep 3 &"))

        with pytest.raises(subprocess.TimeoutExpired):  # it is still running once a kill has had time to end it
            other.wait(0.5)
    finally:
        other.kill()
        other.wait()


def test_a_command_that_has_ended_but_not_been_collected_is_passed_over(tmp_path, monkeypatch):
    """macOS says "not permitted" of a group with nothing else in it, which mustn't spare the others."""
    kill = os.killpg

    def not_permitted_once(group, number):
        monkeypatch.setattr("whitney.agent.os.killpg", kill)
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr("whitney.agent.os.killpg", not_permitted_once)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(_run_and_cancel(tmp_path))

    assert _left(tmp_path) == []


EIGHT_AT_ONCE = """
import asyncio, os, signal, sys
from pathlib import Path
from whitney.agent import run_process
from whitney.steady_folders import SteadyFolder

signal.signal(signal.SIGINT, signal.default_int_handler)  # a shell has a command it starts with & ignore Ctrl-C

async def one():
    with SteadyFolder("work-") as folder:
        await run_process(["/bin/sh", "-c", "echo $$ >> ../pids; sleep 60 & echo $! >> ../pids; wait"], Path(folder), dict(os.environ), 60, "agent")

async def main():
    sys.runs = [asyncio.create_task(one()) for _ in range(8)]  # held, as Inspect holds its own
    await asyncio.gather(*sys.runs)

asyncio.run(main())
"""


def test_agents_are_stopped_though_ctrl_c_is_pressed_again_and_again(tmp_path):
    """The third press can end Whitney while it is still stopping the first of several. This left some running every time it was tried."""
    whitney = subprocess.Popen([sys.executable, "-c", EIGHT_AT_ONCE], env=os.environ | {"TMPDIR": str(tmp_path)}, stderr=subprocess.DEVNULL, start_new_session=True)
    pids, limit = tmp_path / "pids", time.monotonic() + 60
    while not (pids.exists() and len(pids.read_text().split()) == 16):
        assert time.monotonic() < limit, "the eight agents didn't all start within a minute"
        time.sleep(0.02)

    for _ in range(3):
        whitney.send_signal(signal.SIGINT)
        time.sleep(0.05)
    try:
        whitney.wait(10)
    except subprocess.TimeoutExpired:  # it can wait for one more press, however many agents there are
        whitney.send_signal(signal.SIGINT)
        whitney.wait(30)

    assert [pid for pid in pids.read_text().split() if outlives(pid)] == []


def test_what_is_left_to_stop_at_exit_stops_the_agent(tmp_path, monkeypatch):
    def soon(stop):
        asyncio.get_running_loop().call_later(0.2, stop)
        return stop

    monkeypatch.setattr(agent.atexit, "register", soon)
    monkeypatch.setattr(agent.atexit, "unregister", lambda stop: None)

    run = asyncio.run(agent.run_process(["/bin/sh", "-c", "sleep 30"], tmp_path, dict(os.environ), 10, "agent"))

    assert run["exit_code"] == -signal.SIGKILL  # and not 124, its time limit


def test_nothing_is_left_to_stop_at_exit_once_a_run_has_ended(tmp_path, monkeypatch):
    # Its pid may be another program's by then.
    at_exit = []
    monkeypatch.setattr(agent.atexit, "register", lambda stop: at_exit.append(stop) or stop)
    monkeypatch.setattr(agent.atexit, "unregister", at_exit.remove)
    seen = []
    kill = agent._kill_process_group
    monkeypatch.setattr(agent, "_kill_process_group", lambda pid, *number: (seen.append(len(at_exit)), kill(pid, *number)))

    asyncio.run(agent.run_process(["/bin/sh", "-c", "exit 3"], tmp_path, dict(os.environ), 30, "agent"))
    assert at_exit == []

    asyncio.run(agent.run_process(["/bin/sh", "-c", "sleep 30"], tmp_path, dict(os.environ), 0.2, "agent"))
    assert at_exit == [] and seen[-1] == 1  # and it stayed until the agent had been stopped
