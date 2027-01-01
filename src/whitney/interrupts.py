"""Stopping a run: `kill` and a closed terminal work as Ctrl-C does, and no Ctrl-C is missed.

Each harness runs in a session of its own, so only a cancelled run stops it
(agent.run_process), and Ctrl-C is what cancels one: asyncio turns it into a
cancellation while a task runs.
"""

import contextlib
import os
import signal
import socket
import threading
from collections.abc import Iterator


@contextlib.contextmanager
def stopped_as_by_ctrl_c() -> Iterator[None]:
    """Have `kill` and a closing terminal stop what runs meanwhile as Ctrl-C does.

    Left alone, either would end this process at once, and leave the harness
    calling the model. A signal the caller ignores, as nohup does, or handles
    itself is left alone.
    """

    def stop(*_) -> None:
        for each in ours:  # zsh passes a closed terminal's signal on, so two come at once, and a second can hang Inspect
            signal.signal(each, signal.SIG_IGN)
        if signal.getsignal(signal.SIGINT) is signal.SIG_IGN:  # as a shell script has it for a command it starts with &
            raise KeyboardInterrupt
        signal.raise_signal(signal.SIGINT)

    both = {signal.SIGTERM, getattr(signal, "SIGHUP", signal.SIGTERM)}  # Windows has no SIGHUP
    ours = [each for each in both if _in_main_thread() and signal.getsignal(each) is signal.SIG_DFL]
    for each in ours:
        signal.signal(each, stop)
    try:
        yield
    finally:
        for each in ours:
            signal.signal(each, signal.SIG_DFL)


@contextlib.contextmanager
def ctrl_c_held() -> Iterator[None]:
    """Have Ctrl-C, `kill` or a closing terminal in the block take effect once it has ended, so that none cuts it short.

    Only the main thread is ever interrupted, and only by a handler written in
    Python. A signal with no such handler is left as it is, and off the main
    thread nothing changes. `kill` is held itself, and not only by way of Ctrl-C,
    because a run that ignores Ctrl-C still answers it (stopped_as_by_ctrl_c).
    """
    arrived: list[int] = []  # not an Event: a second signal, landing while it is set, would wait on its lock for ever
    held = {}
    try:
        if _in_main_thread():
            for number in dict.fromkeys((signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGHUP", signal.SIGTERM))):
                if callable(theirs := signal.getsignal(number)):
                    held[number] = theirs
                    signal.signal(number, lambda number, _: arrived.append(number))
        yield
    finally:
        for number, theirs in reversed(held.items()):  # Ctrl-C last, as the others are passed on as it
            signal.signal(number, theirs)
        for number in dict.fromkeys(arrived):
            signal.raise_signal(number)


@contextlib.contextmanager
def ctrl_c_noticed() -> Iterator[threading.Event]:
    """Yield an event that is set, once the block has ended, if Ctrl-C was pressed in it. A KeyboardInterrupt goes no further.

    Inspect doesn't say. Its eval ends an interrupted task without raising,
    and returns no log for it, or a finished one when Ctrl-C came just after
    the last sample. So this has Python write the number of each signal that
    arrives to a socket, whoever handles it. A caller with a Ctrl-C handler of
    its own decides for itself what stops, so its signals aren't read.
    """
    pressed = threading.Event()
    reading = _in_main_thread() and signal.getsignal(signal.SIGINT) is signal.default_int_handler
    arrived, arriving = socket.socketpair()
    with arrived, arriving:
        arriving.setblocking(False)  # set_wakeup_fd requires it
        before = signal.set_wakeup_fd(arriving.fileno(), warn_on_full_buffer=False) if reading else -1
        try:
            yield pressed
        except KeyboardInterrupt:  # a second Ctrl-C, or one that came before Inspect was ready for it
            pressed.set()
        finally:
            if reading:
                signal.set_wakeup_fd(before)
        arriving.shutdown(socket.SHUT_WR)  # not close(): the read below would wait for a process forked meanwhile, which has a copy
        numbers = arrived.makefile("rb").read()
        if signal.SIGINT in numbers:
            pressed.set()
        if before != -1:  # the caller's, such as asyncio's for a signal it was asked to handle
            with contextlib.suppress(OSError):
                os.write(before, numbers)


def _in_main_thread() -> bool:
    """Whether this is the main thread, the only one Python lets handle signals."""
    return threading.current_thread() is threading.main_thread()
