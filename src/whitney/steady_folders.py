"""Temporary folders whose names repeat from run to run, so the runs of an evaluation share the model's prompt cache.

Kilo and Claude Code write the paths of HOME and of the project near the
start of the prompt. A provider reuses a cached prompt only up to its first
changed character, so a random folder name makes every run pay the full
price for tens of thousands of tokens the run before has just paid for.
"""

import contextlib
import itertools
import os
import re
import tempfile
import time
import weakref
from contextvars import ContextVar
from pathlib import Path

import psutil
from inspect_ai.util._sandbox.local import LocalSandboxEnvironment

# A look at a process fails if it's another user's or is ending, for which macOS has given a bare SystemError.
CANT_LOOK = (psutil.Error, OSError, SystemError)

# The numbers the folder of the run about to start may have: the first, and the step to the next. whitney.pace gives each prompt its own.
NUMBERS: ContextVar[tuple[int, int]] = ContextVar("NUMBERS", default=(1, 1))


class SteadyFolder(tempfile.TemporaryDirectory):
    """A temporary folder with the lowest of its NUMBERS nobody is using after `prefix`, removed as TemporaryDirectory does.

    Runs at the same time get a number each. A command the agent left running
    could write into whatever run had the name next, so a folder one still
    uses is removed but its number isn't given out again.

    Args:
        inside: the run's own folder, to make this one in, so that one
            number goes for both and neither is reused before the other.
    """

    def __init__(self, prefix: str, inside: Path | None = None) -> None:
        parent = _short(inside) if inside else tempfile.gettempdir()
        super().__init__(dir=parent, ignore_cleanup_errors=True)
        steady_name = _claim(os.path.join(parent, prefix), *((1, 1) if inside else NUMBERS.get()))
        os.rename(self.name, steady_name)  # onto the empty folder just claimed
        self.name = steady_name
        self._unclean = weakref.finalize(self, self._rmtree, steady_name, ignore_errors=True)

    def cleanup(self) -> None:
        """Remove the folder, once: a second call could remove the run that has the name now."""
        if self._unclean.detach():
            try:
                still_used = _still_used(self.name)
            finally:  # a second Ctrl-C, while it looks, must not leave the login in the folder behind
                super().cleanup()
            if not still_used:
                _claim_file(self.name).unlink(missing_ok=True)


def _claim(prefix: str, first: int, step: int) -> str:
    """Make and return the first free folder <prefix><number>, where `prefix` is a path, counting from `first` by `step`.

    The claim is a file beside the folder, so an agent that deletes its own
    HOME still holds the name. Making either one fails if anything is there
    already: two processes can't both have a name, and a link somebody left
    at it in a shared /tmp is never followed.
    """
    for number in itertools.count(first, step):
        path = f"{prefix}{number}"
        with contextlib.suppress(FileExistsError):
            _claim_file(path).touch(exist_ok=False)
            os.mkdir(path)
            return path


def _claim_file(folder: str) -> Path:
    return Path(f"{folder}.claim")


def _still_used(folder: str) -> bool:
    """Whether a process works in `folder`, or was started with it in its arguments or environment.

    A process Whitney has just killed can take a moment to go, so it looks
    again for half a second. True if nobody can say what is running.
    macOS doesn't show the environment of its own programs, such as /bin/sh.
    """
    named = re.compile(f"({re.escape(folder)}|{re.escape(os.path.realpath(folder))})(?![0-9])")  # work-1 isn't work-10
    with contextlib.suppress(psutil.Error, OSError):
        for wait in (0, 0.05, 0.15, 0.3):
            time.sleep(wait)
            if not any(map(named.search, _places_in_use())):
                return False
    return True


def _places_in_use() -> list[str]:
    """The working folder, arguments and environment's values of every process, as far as the user may see them."""
    places: list[str] = []
    for process in psutil.process_iter():
        with contextlib.suppress(*CANT_LOOK):
            places.append(process.cwd())
        with contextlib.suppress(*CANT_LOOK):
            places += process.cmdline()
        with contextlib.suppress(*CANT_LOOK):
            places += process.environ().values()
    return places


def own_temp(project_dir: Path) -> str:
    """Make a temporary folder for one run, beside its project, and return its path: it goes when the project does.

    Tools such as Jest keep results in the shared one under the project's
    path, which now repeats, so a run could see what failed in an earlier one.
    """
    folder = project_dir.parent / "t"
    folder.mkdir(exist_ok=True)  # only the user can open the folder it's in
    return _short(folder)


def _short(folder: Path) -> str:
    """The path of a run's folder by the system's own name for the temporary directory, not by its real path.

    macOS allows 104 bytes for the path of a socket, and tools make theirs in
    HOME (gpg) and TMPDIR (Rails' Spring). The real path has /private in front.
    """
    shared = tempfile.gettempdir()
    return os.path.join(shared, os.path.relpath(os.path.realpath(folder), os.path.realpath(shared)))


def local_sandbox(sandbox: object) -> LocalSandboxEnvironment | None:
    """The sandbox if it's Inspect's local one, a folder on this machine and not a container; None if not."""
    unwrapped = getattr(sandbox, "_sandbox", sandbox)  # Inspect hands out a proxy that records each call
    return unwrapped if isinstance(unwrapped, LocalSandboxEnvironment) else None


def settle(sandbox: object) -> None:
    """Move a local sandbox's folder, already filled and set up, to a SteadyFolder. Call it before the agent starts.

    Any other sandbox is left alone: a container's paths repeat already.
    """
    local = local_sandbox(sandbox)
    if local and not isinstance(local.directory, SteadyFolder):
        folder = SteadyFolder("work-")
        os.rename(local.directory.name, folder.name)
        local.directory.cleanup()
        local.directory = folder
