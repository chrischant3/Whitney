"""Stopping `whitney run`: nothing more starts, the harness is stopped, and the report says so (#206).

Each test runs the command in this process with a fake harness, one of whose
runs hangs, and sends this process the signal that a person, a CI system or a
closing terminal would. No model is called.
"""

import asyncio
import contextlib
import fcntl
import os
import pty
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import termios
import threading
import time
import tracemalloc
from pathlib import Path
from types import SimpleNamespace

import pytest
from inspect_ai._control import server as inspects_server
from inspect_ai.log import write_eval_log

import test_cli
from deletes import remove_tree
from test_cli import (
    FOLLOWS, LARGE, PRICED, VERSION_LINE, _eval_file, _fake_kilo, _for_claude_code, _passing_log, _report, _run_args,
    _save_a_large_log_of_another_model,
)  # fmt: skip
from test_stopping_a_harness import outlives
from whitney import cli, pace

consumer = test_cli.consumer  # the same project and evals as test_cli's runs

BASELINE = {"no_rules": {"role": "baseline", "remove": ["AGENTS.md"]}}  # runs before the template
SCENARIOS = [{"id": "a", "prompt": "Commit my work."}, {"id": "b", "prompt": "Commit my work."}]
HANGS_FOR = 20  # seconds, longer than any test here waits


@pytest.fixture
def signals():
    """Every signal as it usually is, which how the tests were started may have changed, and put back afterwards."""
    before = {number: signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    signal.signal(signal.SIGINT, signal.default_int_handler)
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    signal.signal(signal.SIGHUP, signal.SIG_DFL)
    yield
    for number, handler in before.items():
        signal.signal(number, handler)


@pytest.fixture
def short_home(home_with_blocking_git_hooks, monkeypatch):
    """HOME by a name as short as a user's is.

    Inspect runs a control server while it runs a task, and that takes over
    Ctrl-C and `kill`. Its socket is under HOME, and macOS allows a socket's
    path about 100 characters, so a test's own HOME stops it starting.
    """
    folder = Path(tempfile.mkdtemp(prefix="whitney-", dir="/tmp"))
    link = folder / "home"
    link.symlink_to(home_with_blocking_git_hooks)
    monkeypatch.setenv("HOME", str(link))
    yield
    link.unlink()
    folder.rmdir()


@pytest.fixture
def stopping(consumer, monkeypatch, signals, short_home):
    """Two variants of two scenarios, run one at a time, and `whitney run` stopped part way: see `stop`."""
    (consumer.evals / "team-rules-md.json").write_text(_eval_file(variants=BASELINE, scenarios=SCENARIOS))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-used")
    monkeypatch.setattr(cli, "refused_credential", lambda *args, **kwargs: None)  # so that key isn't sent to Anthropic
    started, tool = consumer.root / "started", consumer.root / "tool"

    def stop(signum, *extra, during=1, and_after=False, target="kilo", main=cli.main):
        """Run `main`, send `signum` once run number `during` is under way, and say what happened.

        With `and_after`, every run from that one on hangs. Runs that start together can't tell which of them is which.

        Returns:
            code: what `main` returned, or "KeyboardInterrupt".
            started: how many agent runs were started in all.
            left: which of the interrupted harness and the tool it started outlived `main`.
        """
        started.unlink(missing_ok=True)
        tool.unlink(missing_ok=True)
        hang = (
            f'echo $$ >> "{started}"\nif [ "$(wc -l < "{started}")" {"-ge" if and_after else "-eq"} {during} ]; '
            f'then sleep {HANGS_FOR} & echo $! >> "{tool}"; wait; fi\n'
        )
        folder = _fake_kilo(consumer.root, PRICED.replace(VERSION_LINE, VERSION_LINE + hang))
        shutil.copy(folder / "kilo", folder / "claude")
        monkeypatch.setenv("PATH", f"{folder}:/usr/bin:/bin")
        args = _run_args(consumer, "--max-samples", "1", *extra)
        finished = threading.Event()

        def send():
            while not (tool.exists() and tool.read_text().strip()):
                if finished.wait(0.02):
                    return
            if signal.getsignal(signum) is signal.SIG_DFL:  # it would end the test run, so end the harness's instead
                os.killpg(int(started.read_text().split()[-1]), signal.SIGKILL)
            else:
                os.kill(os.getpid(), signum)

        sender = threading.Thread(target=send)
        sender.start()
        try:
            code = main(args if target == "kilo" else _for_claude_code(args))
        except KeyboardInterrupt:
            code = "KeyboardInterrupt"
        finally:
            finished.set()
            sender.join()
        pids = started.read_text().split()
        interrupted = {"harness": pids[during - 1], "tool": tool.read_text().split()[0]}
        return SimpleNamespace(code=code, started=len(pids), left=[name for name, pid in interrupted.items() if outlives(pid)])

    return stop


def _read_what_ended_inspects_server() -> None:
    """Read the KeyboardInterrupt that ended Inspect's control server, because Inspect doesn't.

    That server catches the `kill` and raises it again inside its own task, so
    what Whitney raises ends the task. asyncio logs an error nobody has read
    once Python collects its task. That happens during a later test, and
    Inspect prints the log to stdout, which fails a test that expects no output
    (#213). gc.collect() here wouldn't help: Inspect keeps its last server until
    it starts another.
    """
    inspects_server._app.state.server._serve_task.exception()


def _press_ctrl_c() -> None:
    """Ctrl-C while asyncio runs a task that ends as Inspect's do, as if nothing had happened."""

    async def carries_on():
        signal.raise_signal(signal.SIGINT)
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.sleep(HANGS_FOR)

    asyncio.run(carries_on())


@pytest.fixture
def pressing(consumer, monkeypatch, signals):
    """Two variants, and Inspect replaced: `pressing(logs)` has Ctrl-C pressed in the first, then does what `logs(task, **options)` does."""
    (consumer.evals / "team-rules-md.json").write_text(_eval_file(variants=BASELINE))
    monkeypatch.setattr(cli, "harness_version", lambda target, **kwargs: "1")
    ran = []

    def pressing(logs):
        def interrupted(task, **options):
            ran.append(task.name)
            if len(ran) > 1:
                return [_passing_log(task)]
            _press_ctrl_c()
            return logs(task, **options)

        monkeypatch.setattr(cli, "inspect_eval", interrupted)
        return ran

    return pressing


def _a_real_log(consumer, stopping):
    """The log of a run that was interrupted in its first agent run, which was saved in a folder of its own."""
    stopping(signal.SIGINT, "--log-dir", "elsewhere")
    remove_tree(consumer.root / "results")
    [info] = cli.list_eval_logs(str(consumer.root / "elsewhere"))
    return cli.read_eval_log(info.name)


def _save(consumer, log, name: str, tags: list[str]) -> None:
    """Save `log` where the run looks for its own, with these tags."""
    (consumer.root / "logs").mkdir(exist_ok=True)
    log.eval.tags = tags
    write_eval_log(log, str(consumer.root / "logs" / f"{name}.eval"))


def _problems(consumer) -> str:
    return _report(consumer).partition("\n## Problems\n\n")[2]


@pytest.mark.parametrize("target", ["kilo", "claude-code"])
@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP], ids=["ctrl-c", "kill", "terminal-closed"])
def test_stopping_the_first_variant_starts_nothing_else_and_fails_the_run(consumer, stopping, signum, target):
    stopped = stopping(signum, target=target)

    assert (stopped.code, stopped.started, stopped.left) == (1, 1, [])
    assert "- stopped after 0 of 2 tasks: interrupted\n" in _problems(consumer)


def test_stopping_the_last_variant_keeps_the_results_of_the_first(consumer, stopping):
    stopped = stopping(signal.SIGINT, during=3)

    assert (stopped.code, stopped.started, stopped.left) == (1, 3, [])
    assert "- stopped after 1 of 2 tasks: interrupted\n" in _problems(consumer)
    assert "| **overall** | 2/2 |" in _report(consumer)


def test_the_interrupted_variants_finished_runs_are_in_the_results(consumer, stopping):
    results = []

    def run_from_python(args):
        options = cli.parser().parse_args(args)
        results.append(cli.run(
            target=options.target, model=options.model, project_path=options.project_path, evals_path=options.evals_path,
            epochs=options.epochs, max_samples=options.max_samples,
        ))
        return results[-1].exit_code

    stopped = stopping(signal.SIGINT, during=2, main=run_from_python)

    assert (stopped.code, stopped.started, stopped.left) == (1, 2, [])
    [log] = results[0].logs
    assert (log.eval.task, log.status) == ("team_rules_md_no_rules", "cancelled")
    assert "a" in [sample.id for sample in log.samples if sample.scores]
    assert "- team_rules_md_no_rules: cancelled\n" in _problems(consumer)
    assert "scenario `b`, epoch 1: interrupted before it finished (log: " in _report(consumer)
    assert "These 2 agent runs cost at least $0.02," in _report(consumer)


def test_kill_stops_a_run_whose_shell_ignores_ctrl_c(consumer, stopping):
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # as a shell script does for a command it starts with &

    stopped = stopping(signal.SIGTERM)
    _read_what_ended_inspects_server()

    assert (stopped.code, stopped.started, stopped.left) == (1, 1, [])
    assert "- stopped after 0 of 2 tasks: interrupted\n" in _problems(consumer)


@pytest.mark.parametrize("first, second", [(signal.SIGHUP, signal.SIGHUP), (signal.SIGTERM, signal.SIGHUP)], ids=["closed-twice", "kill-then-closed"])
def test_a_second_signal_doesnt_cut_the_stopping_short(consumer, monkeypatch, signals, first, second):
    """zsh passes on a closed terminal's signal as well, so two come within a millisecond. The second could leave Inspect waiting for ever."""
    stopped_properly = []

    async def runs():
        signal.raise_signal(first)
        try:
            await asyncio.sleep(HANGS_FOR)
        except asyncio.CancelledError:
            signal.raise_signal(second)
            stopped_properly.append(True)

    monkeypatch.setattr(cli, "harness_version", lambda target, **kwargs: "1")
    monkeypatch.setattr(cli, "inspect_eval", lambda task, **_: asyncio.run(runs()) or [])

    assert (cli.main(_run_args(consumer)), stopped_properly) == (1, [True])
    assert "- stopped after 0 of 1 tasks: interrupted\n" in _problems(consumer)


def test_a_signal_the_caller_ignores_doesnt_stop_the_run(consumer, stopping, monkeypatch):
    signal.signal(signal.SIGHUP, signal.SIG_IGN)  # as nohup does
    monkeypatch.setattr("test_stopping_a_run.HANGS_FOR", 1)

    stopped = stopping(signal.SIGHUP)

    assert (stopped.code, stopped.started) == (0, 4)
    assert "## Problems" not in _report(consumer)


def test_kill_and_a_closed_terminal_work_as_usual_after_a_run(consumer, stopping):
    stopping(signal.SIGTERM)

    assert (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGHUP)) == (signal.SIG_DFL, signal.SIG_DFL)


def test_a_run_from_python_leaves_the_callers_signals_alone(consumer, monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "harness_version", lambda target, **kwargs: "1")
    monkeypatch.setattr(cli, "inspect_eval", lambda task, **options: (seen.append(signal.getsignal(signal.SIGTERM)), [])[1])

    cli.run(target="kilo", model="test-provider/test-model", project_path=consumer.project, evals_path=consumer.evals)

    assert seen == [signal.SIG_DFL]


def test_a_second_ctrl_c_still_leaves_a_report(consumer, pressing):
    def pressed_again(task, **options):
        raise KeyboardInterrupt  # what Python does with the second one

    ran = pressing(pressed_again)

    assert (cli.main(_run_args(consumer)), len(ran)) == (1, 1)
    assert "- stopped after 0 of 2 tasks: interrupted\n" in _problems(consumer)


# Moments at which nothing Inspect returns or saves says that Ctrl-C was pressed


def test_ctrl_c_before_a_variant_has_a_log_starts_nothing_else(consumer, pressing):
    ran = pressing(lambda task, **_: [])

    assert (cli.main(_run_args(consumer)), len(ran)) == (1, 1)
    assert "- stopped after 0 of 2 tasks: interrupted\n" in _problems(consumer)


def test_ctrl_c_as_a_variant_finishes_keeps_it_and_starts_nothing_else(consumer, pressing):
    ran = pressing(lambda task, **_: [_passing_log(task)])

    assert (cli.main(_run_args(consumer)), len(ran)) == (1, 1)
    assert "- stopped after 1 of 2 tasks: interrupted\n" in _problems(consumer)
    assert "team_rules_md_no_rules: cancelled" not in _problems(consumer)
    assert "| **overall** | 1/1 |" in _report(consumer)


def test_ctrl_c_as_a_variant_finishes_counts_it_when_only_its_saved_log_says_so(consumer, stopping, pressing):
    log = _a_real_log(consumer, stopping)
    log.status = "success"

    def saved(task, **_):
        _save(consumer, log, "this-run", task.tags)
        return []

    pressing(saved)

    assert cli.main(_run_args(consumer)) == 1
    assert "- stopped after 1 of 2 tasks: interrupted\n" in _problems(consumer)


# Output nobody reads any more: the terminal was closed, or Ctrl-C ended what it was piped to


@pytest.mark.parametrize("error", [
    OSError(5, "Input/output error"),  # writing to a terminal that was closed
    SystemExit(1),  # what Inspect's display raises for a pipe whose reader has ended
    cli.CannotRun("no key"),  # would be exit code 2
], ids=lambda error: type(error).__name__)
def test_an_error_that_stopping_led_to_isnt_given_as_the_reason(consumer, stopping, pressing, error):
    log = _a_real_log(consumer, stopping)

    def fails(task, **_):
        _save(consumer, log, "this-run", task.tags)
        raise error

    ran = pressing(fails)

    assert (cli.main(_run_args(consumer)), len(ran)) == (1, 1)
    assert "- team_rules_md_no_rules: cancelled\n" in _problems(consumer)
    assert "- stopped after 0 of 2 tasks: interrupted\n" in _problems(consumer)


def test_a_run_whose_display_gives_up_still_has_a_report(consumer, monkeypatch):
    """As in `whitney run | head -1`, with nobody pressing Ctrl-C. It starts nothing else either."""
    (consumer.evals / "team-rules-md.json").write_text(_eval_file(variants=BASELINE))
    started = []

    def gives_up(task, **options):
        started.append(task.name)
        raise SystemExit(1)

    monkeypatch.setattr(cli, "harness_version", lambda target, **kwargs: "1")
    monkeypatch.setattr(cli, "inspect_eval", gives_up)

    assert (cli.main(_run_args(consumer)), started) == (1, ["team_rules_md_no_rules"])
    assert "- stopped after 0 of 2 tasks: SystemExit: 1\n" in _problems(consumer)


def test_a_report_nobody_can_read_on_screen_is_still_written_in_full(consumer, pressing, monkeypatch):
    def closed(text):
        raise OSError(5, "Input/output error")

    pressing(lambda task, **_: [])
    monkeypatch.setattr("sys.stdout", SimpleNamespace(write=closed, flush=lambda: None))
    monkeypatch.setattr("sys.stderr", SimpleNamespace(write=closed, flush=lambda: None))
    junit = consumer.root / "whitney.xml"

    assert cli.main(_run_args(consumer, "--junit", str(junit))) == 1
    assert "interrupted" in _problems(consumer) and "interrupted" in junit.read_text()


def test_closing_a_real_terminal_stops_the_run_and_leaves_a_report(consumer, stopping):
    """The whole command in a process of its own, on a terminal that is closed while the agent runs."""
    tool = consumer.root / "tool"
    folder = _fake_kilo(consumer.root, FOLLOWS.replace(VERSION_LINE, VERSION_LINE + f'sleep 300 & echo $! > "{tool}"; wait\n'))
    screen, terminal = pty.openpty()

    def on_that_terminal():
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)

    whitney = subprocess.Popen(
        [sys.executable, "-c", "import sys; from whitney import cli; sys.exit(cli.main())", *_run_args(consumer)],
        stdin=terminal, stdout=terminal, stderr=terminal, start_new_session=True, preexec_fn=on_that_terminal,
        env={"PATH": f"{folder}:/usr/bin:/bin", "HOME": os.environ["HOME"], "PYTHONPATH": str(Path(cli.__file__).parents[1])},
    )
    os.close(terminal)
    try:
        while whitney.poll() is None and not (tool.exists() and tool.read_text().strip()):
            if select.select([screen], [], [], 0.05)[0]:
                os.read(screen, 4096)
        os.close(screen)

        assert whitney.wait(120) == 1  # Python alone can take half a minute to exit when the machine is busy
    finally:
        whitney.kill()
        whitney.wait()
    assert "- stopped after 0 of 2 tasks: interrupted\n" in _problems(consumer)
    assert not outlives(tool.read_text().strip())


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP], ids=["ctrl-c", "kill", "terminal-closed"])
def test_a_run_stopped_before_it_has_a_report_says_so(consumer, monkeypatch, signals, capsys, signum):
    monkeypatch.setattr(cli, "harness_version", lambda target, **kwargs: signal.raise_signal(signum))

    assert cli.main(_run_args(consumer)) == 1
    assert capsys.readouterr().err.endswith(
        "whitney: interrupted, with no report. If an agent had run, `whitney report` makes one from its logs.\n"
    )
    assert not (consumer.root / "results").exists()


def test_a_run_stopped_before_it_has_a_report_fails_when_nobody_can_read_that(consumer, monkeypatch, signals):
    class Closed:
        def write(self, text):
            raise OSError(5, "Input/output error")

    def closed(target, **kwargs):
        monkeypatch.setattr(sys, "stderr", Closed())
        signal.raise_signal(signal.SIGHUP)

    monkeypatch.setattr(cli, "harness_version", closed)

    assert cli.main(_run_args(consumer)) == 1


# Who handles signals, when it isn't Whitney


def test_a_callers_own_ctrl_c_handler_decides_what_stops(consumer, pressing, monkeypatch):
    monkeypatch.setattr("test_stopping_a_run.HANGS_FOR", 0.1)  # nothing cuts it short here
    pressed = []
    signal.signal(signal.SIGINT, lambda *_: pressed.append(True))
    ran = pressing(lambda task, **_: [_passing_log(task)])

    assert (cli.main(_run_args(consumer)), len(ran), pressed) == (0, 2, [True])
    assert "## Problems" not in _report(consumer)


def test_another_signal_a_caller_handles_doesnt_stop_the_run(consumer, monkeypatch, signals):
    was = signal.signal(signal.SIGUSR1, lambda *_: None)
    monkeypatch.setattr(cli, "harness_version", lambda target, **kwargs: "1")
    monkeypatch.setattr(cli, "inspect_eval", lambda task, **_: (signal.raise_signal(signal.SIGUSR1), [_passing_log(task)])[1])
    try:
        assert cli.main(_run_args(consumer)) == 0
    finally:
        signal.signal(signal.SIGUSR1, was)
    assert "## Problems" not in _report(consumer)


def test_a_callers_own_kill_handler_in_asyncio_still_hears_a_kill_during_a_run(consumer, monkeypatch, signals):
    """asyncio learns of such a signal from the socket it has Python write to."""
    monkeypatch.setattr(cli, "harness_version", lambda target, **kwargs: "1")
    monkeypatch.setattr(cli, "inspect_eval", lambda task, **_: (signal.raise_signal(signal.SIGTERM), [_passing_log(task)])[1])
    heard = []
    loop = asyncio.new_event_loop()
    loop.add_signal_handler(signal.SIGTERM, heard.append, True)
    try:
        assert cli.main(_run_args(consumer)) == 0
        loop.run_until_complete(asyncio.sleep(0.05))
        assert heard == [True]

        signal.raise_signal(signal.SIGTERM)  # and one that comes after the run
        loop.run_until_complete(asyncio.sleep(0.05))
        assert heard == [True, True]
    finally:
        loop.close()


def test_a_process_the_caller_forked_during_a_run_doesnt_hold_it_up(consumer, monkeypatch, signals):
    """Such a process has a copy of every file the run has open, the socket that hears signals included."""
    copies = []

    def forks(task, **_):
        hears = signal.set_wakeup_fd(-1)
        signal.set_wakeup_fd(hears)
        copies.append(os.dup(hears))
        threading.Timer(5, os.close, copies).start()
        return [_passing_log(task)]

    monkeypatch.setattr(cli, "harness_version", lambda target, **kwargs: "1")
    monkeypatch.setattr(cli, "inspect_eval", forks)
    started = time.monotonic()

    assert cli.main(_run_args(consumer)) == 0
    assert time.monotonic() - started < 4


def test_a_run_outside_the_main_thread_works(consumer, monkeypatch):
    """Python lets only the main thread handle signals."""
    monkeypatch.setenv("PATH", f"{_fake_kilo(consumer.root, FOLLOWS)}:/usr/bin:/bin")
    codes = []
    thread = threading.Thread(target=lambda: codes.append(cli.main(_run_args(consumer))))
    thread.start()
    thread.join()

    assert codes == [0]


# Which log in the folder is the interrupted run's


def test_an_earlier_interrupted_run_isnt_counted_again(consumer, stopping):
    stopping(signal.SIGINT, during=2)
    remove_tree(consumer.root / "results")
    stopping(signal.SIGINT, during=2)

    assert _problems(consumer).count("team_rules_md_no_rules: cancelled") == 1


def test_a_log_another_run_wrote_meanwhile_isnt_counted(consumer, stopping, pressing):
    """Two runs of the same evals and model, on two projects say, may share a log folder."""
    log = _a_real_log(consumer, stopping)

    def another_run_saves(task, **_):
        _save(consumer, log, "another-run", log.eval.tags)
        return []

    pressing(another_run_saves)

    assert cli.main(_run_args(consumer)) == 1
    assert "cancelled" not in _problems(consumer)
    assert "- stopped after 0 of 2 tasks: interrupted\n" in _problems(consumer)


def test_a_large_log_another_run_wrote_meanwhile_is_never_held_whole_in_memory(consumer, pressing):
    """The header of each log says whose it is."""

    def another_run_saves(task, **_):
        _save_a_large_log_of_another_model(consumer)
        tracemalloc.start()
        return []

    pressing(another_run_saves)
    try:
        assert cli.main(_run_args(consumer)) == 1
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert "- stopped after 0 of 2 tasks: interrupted\n" in _problems(consumer)
    assert 0 < peak < LARGE / 2


def test_a_log_that_cannot_be_read_doesnt_hide_the_interrupted_runs(consumer, stopping, pressing):
    log = _a_real_log(consumer, stopping)

    def beside_one_cut_off(task, **_):
        _save(consumer, log, "this-run", task.tags)
        (consumer.root / "logs" / "cut-off.eval").write_text("cut off")  # the newer, so it is read first
        return []

    pressing(beside_one_cut_off)

    assert cli.main(_run_args(consumer)) == 1
    assert "- team_rules_md_no_rules: cancelled\n" in _problems(consumer)


def test_an_interrupted_run_is_reported_when_its_log_folder_cannot_be_listed(consumer, pressing, monkeypatch):
    """As when the logs go to a CI system's upload bucket. Each kind of storage raises an error of its own."""
    def not_allowed(log_dir):
        raise Exception(f"AccessDenied: {log_dir}")

    pressing(lambda task, **_: [])
    monkeypatch.setattr(cli, "list_eval_logs", not_allowed)

    assert cli.main(_run_args(consumer)) == 1
    assert "- stopped after 0 of 2 tasks: interrupted\n" in _problems(consumer)


def test_a_run_works_where_there_is_no_terminal_closed_signal(consumer, monkeypatch):
    monkeypatch.setenv("PATH", f"{_fake_kilo(consumer.root, FOLLOWS)}:/usr/bin:/bin")
    monkeypatch.delattr(signal, "SIGHUP")  # as on Windows

    assert cli.main(_run_args(consumer)) == 0


def test_whitney_loads_where_there_are_no_such_signals_at_all():
    windows = "import signal, sys; del signal.SIGKILL, signal.SIGSTOP, signal.SIGHUP; from whitney import cli; sys.exit(cli.main(['checks']))"

    done = subprocess.run([sys.executable, "-c", windows], capture_output=True, text=True)

    assert (done.returncode, done.stderr) == (0, "")


def test_ctrl_c_stops_every_run_of_a_run_that_has_all_its_tasks_going_and_reports_them(stopping, consumer, monkeypatch):
    monkeypatch.setattr(pace, "room", lambda: 4)  # so when the sixth starts, two have finished

    done = stopping(signal.SIGINT, "--max-samples", "auto", "--epochs", "4", "--log-dir", "all", during=6, and_after=True)

    assert (done.code, done.left) == (1, [])
    assert done.started < 16  # two variants of two scenarios, four times each
    pids = [pid for name in ("started", "tool") for pid in (consumer.root / name).read_text().split()]
    assert [pid for pid in pids if outlives(pid)] == []  # nor any beside it
    report = _report(consumer)
    assert "of 2 tasks: interrupted" in report
    logs = [cli.read_eval_log(info.name) for info in cli.list_eval_logs(str(consumer.root / "all"))]
    assert {log.eval.metadata["variant"] for log in logs} == {"no_rules", "template"}
    made = sum(len(log.samples or []) for log in logs)
    assert made >= 6  # some had finished, and at least one was in progress
    assert f"These {made} agent runs cost" in report  # all of them, whichever task they were in
