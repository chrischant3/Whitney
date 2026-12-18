"""What a local run in a temporary HOME needs to find the user's version-managed tools.

asdf, mise, rbenv, pyenv and nvm keep their installs under HOME, and a shim
on PATH (~/.asdf/shims/mix) finds them through it. In a run's empty HOME the
shim finds nothing and the tool won't run (issue #124). So a run is given
each manager's own root variable, pointing at the user's real folder, and a
copy of ~/.tool-versions, the global version list asdf and mise read from
HOME. HOME itself stays empty: no Claude or Kilo settings, credentials or
instruction files, and none of the managers' own config (~/.asdfrc, mise's
config.toml, which can set environment variables). A tool the agent installs
goes into the user's real install folder.
"""

import os
import re
import shutil
from collections.abc import Mapping
from pathlib import Path

# Each manager's root variable, and its folder under HOME when the user hasn't set it.
ROOTS = {
    "ASDF_DATA_DIR": ".asdf",
    "MISE_DATA_DIR": ".local/share/mise",  # under XDG_DATA_HOME when that's set (_default_folders)
    "RBENV_ROOT": ".rbenv",
    "PYENV_ROOT": ".pyenv",
    "NVM_DIR": ".nvm",
}
# Variables that pin a tool's version, kept when the user has set them.
VERSION_PIN = re.compile(r"ASDF_\w+_VERSION|MISE_\w+_VERSION|RBENV_VERSION|PYENV_VERSION")
GLOBAL_VERSIONS = ".tool-versions"  # names tool versions and nothing else


def version_manager_env(environ: Mapping[str, str] = os.environ) -> dict[str, str]:
    """The version managers' root variables and version pins for a run whose HOME is temporary.

    A root the user set is kept; otherwise it names the manager's folder in
    the user's HOME, if there is one. Pins are kept as set. With no manager
    folders and nothing set, this is empty.
    """
    env = {name: value for name, value in environ.items() if VERSION_PIN.fullmatch(name)}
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


def _default_folders(environ: Mapping[str, str]) -> dict[str, Path]:
    home = _user_home(environ)
    folders = {name: home / folder for name, folder in ROOTS.items()}
    if environ.get("XDG_DATA_HOME"):
        folders["MISE_DATA_DIR"] = Path(environ["XDG_DATA_HOME"]) / "mise"
    return folders


def _user_home(environ: Mapping[str, str]) -> Path:
    return Path(environ.get("HOME") or Path.home())
