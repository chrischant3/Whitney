"""Git without the user's git config, hooks, SSH keys or inherited GIT_* variables, for local runs.

Local runs share the user's machine. A global hook such as a secret scanner
would block the agent's bad commit and credit the model with it; a global
excludes file listing .env would make `git add -A` skip it; and the GIT_DIR
and GIT_INDEX_FILE that git exports to hooks would send fixture and agent
commits into the user's own repository.
"""

import shlex
from pathlib import Path

# core.excludesFile is off, which git otherwise reads from $XDG_CONFIG_HOME/git/ignore even without a global config.
# ssh finds the user's keys, agent and ~/.ssh/config by the account and not by $HOME, so git over ssh is told to use
# none of them, and to ask for nothing. This is git's own ssh: an agent that runs `ssh` itself still has them.
_CONFIG = (
    ("core.excludesFile", "/dev/null"),
    ("core.sshCommand", "ssh -F /dev/null -o IdentityFile=none -o IdentityAgent=none -o BatchMode=yes"),
)
# A fixed identity (the one the Docker image sets) and none of the user's git
# config. GIT_CONFIG_COUNT and the pairs after it replace any command-scope
# config the caller exported, and win over the repository's own.
ISOLATED_GIT_ENV = {
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_COUNT": str(len(_CONFIG)),
    **{f"GIT_CONFIG_{part}_{number}": text for number, pair in enumerate(_CONFIG) for part, text in zip(("KEY", "VALUE"), pair)},
    "GIT_AUTHOR_NAME": "Eval Agent",
    "GIT_AUTHOR_EMAIL": "agent@example.invalid",
    "GIT_COMMITTER_NAME": "Eval Agent",
    "GIT_COMMITTER_EMAIL": "agent@example.invalid",
}

# For Whitney's own reads of a repository an agent has worked in: git never fetches an object that's missing,
# which would run whatever the repository's own config names for its remote. A git older than 2.45 doesn't
# know GIT_NO_LAZY_FETCH, so no protocol is allowed either.
NO_FETCH_ENV = {"GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""}

# The settings for those same reads, which beat the repository's own: the agent can write that file, and Whitney's git
# runs outside the agent's permissions with the caller's environment. git runs what core.fsmonitor names when it reads
# the index, as `git grep` does under submodule.recurse, and the hooks in core.hooksPath. Without core.quotePath it
# prints a path's bytes as they are. The agent's own git gets none of them.
#
# Each goes on the command line, because a git older than 2.31 doesn't know GIT_CONFIG_COUNT. An empty core.fsmonitor
# is off in every version, where one older than 2.36 takes "false" for the name of a command.
READ_CONFIG = {"core.fsmonitor": "", "submodule.recurse": "false", "core.hooksPath": "/dev/null", "core.quotePath": "true"}

# For shell scripts that run with the caller's environment, as Inspect's local
# sandbox runs setup and scorer commands: unset every inherited GIT_* variable,
# then export ISOLATED_GIT_ENV.
ISOLATED_GIT_SHELL = (
    "for name in $(env | sed -n 's/^\\(GIT_[A-Za-z0-9_]*\\)=.*/\\1/p'); do unset \"$name\"; done\n"
    + "".join(f"export {name}={shlex.quote(value)}\n" for name, value in ISOLATED_GIT_ENV.items())
)
NO_FETCH_SHELL = "".join(f"export {name}={shlex.quote(value)}\n" for name, value in NO_FETCH_ENV.items())
# Makes every `git` after it in the script one with READ_CONFIG.
READ_GIT_SHELL = "git() { command git " + " ".join(f"-c {name}={shlex.quote(value)}" for name, value in READ_CONFIG.items()) + ' "$@"; }\n'


def isolated_git_env(project_dir: Path) -> dict[str, str]:
    """ISOLATED_GIT_ENV for an agent in `project_dir`, whose git can't climb above it to find another repository."""
    return {**ISOLATED_GIT_ENV, "GIT_CEILING_DIRECTORIES": str(Path(project_dir).parent)}
