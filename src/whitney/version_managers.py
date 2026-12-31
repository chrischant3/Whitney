"""What a local run needs of the user's version managers: their tools in a temporary HOME, and the harness's own program.

asdf, mise, rbenv, pyenv and nvm keep their installs under HOME, and a shim
on PATH (~/.asdf/shims/mix) finds them through it. In a run's empty HOME the
shim finds nothing and the tool won't run (issue #124). So a run is given
each manager's own root variable, pointing at the user's real folder, and a
copy of ~/.tool-versions, the global version list asdf and mise read from
HOME. HOME itself stays empty: no Claude or Kilo settings, credentials or
instruction files, and none of the managers' own config (~/.asdfrc, mise's
config.toml, which can set environment variables). A tool the agent installs
goes into the user's real install folder.

A shim also looks for a version file in the folder it's started in, which in a
run is the project, and some managers start a program that such a file names.
So Whitney never starts a harness by its name there: `program` first finds the
file that a name on PATH stands for, without looking in the project. Only the
harness is found that way. The agent's own commands go through the shims, and
get the versions that the project asks for. A harness starts some commands by
itself too, such as `git`, or `node` if a shell script of a package manager's
stands for the harness. So a file that names a program instead of a version
isn't staged at all: see `names_a_program`.
"""

import os
import re
import shutil
import subprocess
from collections.abc import Mapping
from pathlib import Path

ROOT_FOLDERS_IN_HOME = {
    "ASDF_DATA_DIR": ".asdf",
    "MISE_DATA_DIR": ".local/share/mise",
    "RBENV_ROOT": ".rbenv",
    "PYENV_ROOT": ".pyenv",
    "NVM_DIR": ".nvm",
}
VERSION_PIN_VARIABLES = re.compile(r"ASDF_\w+_VERSION|MISE_\w+_VERSION|RBENV_VERSION|PYENV_VERSION")
GLOBAL_VERSIONS = ".tool-versions"  # names tool versions and nothing else
RELATIVE_PATH = (
    "PATH has an entry that is empty or relative, which in a run would be a folder of the project under test, "
    "so Whitney leaves it out"
)

# A shim has the name of the program it stands for. asdf's, nodenv's, pyenv's and rbenv's are scripts that hand over to
# the manager; Volta's are links to one program beside the manager, and mise's to mise, which answers to mise-<anything>
# and mise.<anything> too. A release's file is called mise-v2026.12.18-linux-x64, and may itself be behind a link.
SHIM_SCRIPT = re.compile(rb'^exec "?((?:[^"\n]*/)?(?:asdf|nodenv|pyenv|rbenv))"? exec ', re.MULTILINE)
SHIM_LINK = re.compile(r"(mise(?:[-.].*)?)|(volta)-shim")
MAX_SHIM_BYTES = 256 * 1024  # asdf's has a line for each version installed; a harness can be hundreds of megabytes
# How the user sets the version that a manager starts in their home folder, by the manager's name.
SETS_A_VERSION = {
    "asdf": "`asdf set -u nodejs <version>` (`asdf global nodejs <version>` before asdf 0.16)",
    "mise": "`mise use --global node@<version>`",
    "nodenv": "`nodenv global <version>`",
    "pyenv": "`pyenv global <version>`",
    "rbenv": "`rbenv global <version>`",
    "volta": "`volta install <package>`",
}
WHICH_TIMEOUT = 30  # seconds; a manager answers in under 0.1
# A script that finds its interpreter on PATH: the interpreter, then any options `env -S` would give it.
ENV_SHEBANG = re.compile(rb"#! *\S*/env +(?:-S *)?(\S+)(.*)")

# The files a manager reads a version from, and what makes one name a program instead: asdf's and mise's `path:`, a
# version that climbs out of the manager's own folder, as old nodenv and pyenv allow, or a template, which mise runs.
VERSION_FILE = re.compile(r"\.(tool-versions|nvmrc|\w+-version)")
PROGRAM_IN_VERSION = re.compile(r"path:|\{[{%]|(?<![^\s/:])\.\.(?![^\s/])", re.IGNORECASE)
VOLTA_HOOKS = ".volta/hooks.json"  # commands for Volta to run in the project


def version_manager_env(environ: Mapping[str, str] = os.environ) -> dict[str, str]:
    """The version managers' root variables and version pins for a run whose HOME is temporary.

    A root the user set is kept; otherwise it names the manager's folder in
    the user's HOME, if there is one. Pins are kept as set. With no manager
    folders and nothing set, this is empty.
    """
    env = {name: value for name, value in environ.items() if VERSION_PIN_VARIABLES.fullmatch(name)}
    for name, folder in _default_folders(environ).items():
        if environ.get(name):
            env[name] = environ[name]
        elif folder.is_dir():
            env[name] = str(folder)
    return env


def copy_global_versions(home: Path, environ: Mapping[str, str] = os.environ) -> None:
    """Copy the user's ~/.tool-versions, if there is one, into the run's temporary `home`."""
    source = _user_home(environ) / GLOBAL_VERSIONS
    if source.is_file():
        shutil.copyfile(source, home / GLOBAL_VERSIONS)


def names_a_program(relative: str, text: str) -> bool:
    """True if the project file `relative` names a program for a version manager to run, and not only versions.

    A comment counts too, since some managers read it.
    """
    path = f"/{relative.casefold()}"  # as a Mac's disk reads it
    if path.endswith(f"/{VOLTA_HOOKS}"):
        return True
    return VERSION_FILE.fullmatch(path.rpartition("/")[2]) is not None and PROGRAM_IN_VERSION.search(text) is not None


def absolute_path(environ: Mapping[str, str] = os.environ) -> str:
    """PATH without its relative and empty entries, each of which means a folder of whatever project a command is started in."""
    folders = [folder for folder in environ.get("PATH", os.defpath).split(os.pathsep) if os.path.isabs(folder)]
    return os.pathsep.join(folders) or os.defpath  # never empty: that means the project's folder too


def leave_out_relative_path() -> bool:
    """Give this process absolute_path for its PATH; True if that changed it. Whitney's git and Inspect's commands start in the project too."""
    path = absolute_path()
    changed = path != os.environ.get("PATH")
    os.environ["PATH"] = path
    return changed


def neutral_folder(environ: Mapping[str, str] = os.environ) -> Path:
    """Where to start a program whose answer no project may decide: the user's home, whose version files are their own."""
    home = _user_home(environ)
    return home if home.is_dir() else Path("/")


def program(name: str, environ: Mapping[str, str] = os.environ) -> list[str]:
    """The command that starts `name`, such as a harness, and is the same whatever project it's then started in.

    It is the file that `name` stands for: the first of that name in
    PATH's absolute folders or, when that is a version manager's shim, the
    one the manager starts in the user's home. A script that finds its
    interpreter on PATH, as `#!/usr/bin/env node` does, comes after that
    interpreter, found in the same way.

    Args:
        name: a program's name, or a path to it, which may be relative to the folder Whitney is run in.
        environ: the user's own environment, since a run's HOME is empty.

    Returns:
        The command, without arguments; only `name` if there is no such program.

    Raises:
        OSError: it's a shim, and its manager names no program in the user's home.
    """
    path = absolute_path(environ)
    name = os.path.abspath(name) if os.sep in name else name
    file = shutil.which(name, path=path)
    if file is None:
        return [name]
    manager = _shims_manager(file)
    if manager:
        file = _behind_the_shim(file, manager, {**environ, "PATH": path})
        path = os.pathsep.join([os.path.dirname(file), path])  # as the manager does, so a script gets its own version's node
    shebang = ENV_SHEBANG.match(_start_of(file))
    if shebang is None:
        return [file]
    interpreter = program(os.fsdecode(shebang[1]), {**environ, "PATH": path})
    return [*interpreter, *os.fsdecode(shebang[2]).split(), file] if os.path.isabs(interpreter[0]) else [file]


def _shims_manager(file: str) -> str | None:
    """The manager's own program, if `file` is a version manager's shim, or None."""
    path, manager = Path(file), None
    if SHIM_LINK.fullmatch(path.name):
        return None  # the manager itself
    while path.is_symlink():
        path = path.parent / os.readlink(path)
        if found := SHIM_LINK.fullmatch(path.name):
            manager = path.with_name(found[1] or found[2])
    if manager:
        return str(manager)
    found = SHIM_SCRIPT.search(_start_of(file))
    return os.fsdecode(found[1]) if found else None


def _start_of(file: str) -> bytes:
    """The first of `file`, or nothing for one the user may start but not read, which can't be a script."""
    try:
        with open(file, "rb") as opened:
            return opened.read(MAX_SHIM_BYTES)
    except PermissionError:
        return b""


def _behind_the_shim(shim: str, manager: str, environ: Mapping[str, str]) -> str:
    """The file `manager` starts for `shim` in the user's home. program says what it raises."""
    home = neutral_folder(environ)
    ask = [manager, "which", os.path.basename(shim)]
    try:
        done = subprocess.run(ask, cwd=home, env=environ, stdin=subprocess.DEVNULL, capture_output=True, timeout=WHICH_TIMEOUT)
        file = os.fsdecode(done.stdout.strip())
        if os.path.isabs(file) and os.access(file, os.X_OK) and not _shims_manager(file):
            return file
        said = os.fsdecode(done.stderr.strip()) or file or "it said nothing"
    except (OSError, subprocess.TimeoutExpired) as e:
        said = str(e)
    how = SETS_A_VERSION[re.split("[-.]", os.path.basename(manager))[0]]
    raise OSError(
        f"{shim} is a version manager's shim, and `{' '.join(ask)}` named no program in {home}: {said}. "
        "Set a version there: a project's own version file doesn't decide which one Whitney starts. "
        f"To set it, run {how}, giving the one that has `{ask[-1]}`"
    )


def _default_folders(environ: Mapping[str, str]) -> dict[str, Path]:
    home = _user_home(environ)
    folders = {name: home / folder for name, folder in ROOT_FOLDERS_IN_HOME.items()}
    if environ.get("XDG_DATA_HOME"):
        folders["MISE_DATA_DIR"] = Path(environ["XDG_DATA_HOME"]) / "mise"
    return folders


def _user_home(environ: Mapping[str, str]) -> Path:
    return Path(environ.get("HOME") or Path.home())
