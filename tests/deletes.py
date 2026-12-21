"""Stops a test deleting anything outside the temporary directory (and Inspect's own data folder), whatever path the code under test hands it.

A fixture's teardown once removed the HOME a stand-in agent reported. Under
mutation testing that was the real one, and a developer lost their files
(issue #175). `tests/conftest.py` imports the two pytest hooks below, which
turn the guard on for every test, from its first fixture to its last teardown.

It is a Python audit hook, so it sees every delete Python itself makes
(`os`, `pathlib`, `shutil`, `tempfile`) before it happens, and no fixture can
undo it. It does not see a delete made by another process, such as `rm -rf` or
a stand-in agent, nor a file moved or written over.
"""

import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest
from platformdirs import user_data_path

SHORT_TEMP = os.path.realpath("/tmp")  # where the socket tests make folders with a short path
# Inspect keeps a socket, traces and buffers for each run in the user's data folder, and tidies them itself.
INSPECT_DATA = os.path.realpath(user_data_path("inspect_ai"))
# Read now, before a test can change TMPDIR or HOME.
ROOTS = {os.path.realpath(tempfile.gettempdir()), SHORT_TEMP, INSPECT_DATA}
BASETEMP: set[str] = set()  # the folder --basetemp names, which pytest itself removes and makes again
DELETES = {"os.remove", "os.rmdir", "shutil.rmtree"}  # os.unlink and pathlib raise os.remove too

_running = False


def enforcing() -> bool:
    """Whether a test is running, so its deletes are being checked."""
    return _running


def _open_folder(descriptor: int) -> str:
    """The path of an open folder: macOS answers through fcntl, Linux through /proc."""
    if sys.platform == "darwin":
        import fcntl

        return os.fsdecode(fcntl.fcntl(descriptor, fcntl.F_GETPATH, bytes(1024)).rstrip(b"\0"))
    return os.readlink(f"/proc/self/fd/{descriptor}")


def _refuse_outside_temp(event: str, args: tuple) -> None:
    if not _running or event not in DELETES:
        return
    path, descriptor = os.fsdecode(args[0]), args[1]
    if descriptor not in (None, -1) and not os.path.isabs(path):
        path = os.path.join(_open_folder(descriptor), path)
    # The folder is resolved and the last part isn't: deleting a symlink leaves what it points to.
    # A last part of `..` is a folder like any other, so it is resolved too.
    folder, name = os.path.split(path.rstrip("/") or "/")
    real = os.path.realpath(path) if name in ("", ".", "..") else os.path.join(os.path.realpath(folder), name)
    if real not in BASETEMP and not any(real.startswith(root.rstrip("/") + "/") for root in ROOTS):
        # pytest's failure isn't an Exception, so neither `except Exception` nor ignore_errors hides it.
        pytest.fail(f"refused to delete {real!r}: a test may only delete below {', '.join(sorted(ROOTS))} (tests/deletes.py, #175)")


sys.addaudithook(_refuse_outside_temp)


def pytest_configure(config) -> None:
    """Allow the folder `--basetemp` names, which pytest clears and gives to tmp_path."""
    if config.getoption("basetemp"):
        BASETEMP.add(os.path.realpath(config.getoption("basetemp")))
        ROOTS.update(BASETEMP)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol():
    """Check deletes from a test's first fixture to its last teardown, and leave pytest's own housekeeping alone."""
    global _running
    _running = True
    try:
        return (yield)
    finally:
        _running = False


def remove_tree(folder: Path, *, ignore_errors_because: str | None = None) -> None:
    """Remove a folder a test made. The only place in tests/ that may call rmtree (`check.py`, "test deletes").

    Errors are raised unless `ignore_errors_because` says why they don't matter.
    """
    if ignore_errors_because is not None and not ignore_errors_because.strip():
        raise ValueError("say why errors can be ignored")
    shutil.rmtree(folder, ignore_errors=ignore_errors_because is not None)
