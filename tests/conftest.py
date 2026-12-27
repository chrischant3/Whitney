"""Fixtures shared across test files."""

import asyncio
import locale
import os
import tempfile
from pathlib import Path

import pytest

from deletes import pytest_configure, pytest_runtest_protocol, remove_tree  # the two hooks turn the delete guard on
from whitney import agent, claude_code, cli, kilo_models

BLOCKING_HOOK = "#!/bin/sh\necho \"blocked by the user's own hook\" >&2\nexit 1\n"

pytest_plugins = ["mutmut_runs"]  # makes mutmut's runs quicker, and does nothing outside them


def remove_reported_home(reported: str, prefix: str) -> None:
    """Remove a run's temporary HOME that the stand-in agent reported, if it outlived the run.

    The path comes from the code under test, so it is checked before anything is
    deleted: it must be a folder directly in the temporary directory, not a
    symlink, whose name starts with `prefix` (the one the agent gives
    TemporaryDirectory). Anything else raises, naming the path, and nothing is
    removed. A mutant that hands the agent the caller's environment makes it
    report the real HOME, and an unchecked rmtree with errors ignored deleted a
    developer's files (issue #175).
    """
    path = Path(reported)
    temp = Path(tempfile.gettempdir()).resolve()
    home = Path.home().resolve()
    inside = path.is_absolute() and not path.is_symlink() and path.parent.resolve() == temp
    if not inside or not path.name.startswith(prefix) or path.resolve() in (home, *home.parents):
        raise RuntimeError(f"refusing to remove {reported!r}: not a {prefix}* folder in {temp}, or it is or holds HOME")
    remove_tree(path, ignore_errors_because="a tool the agent left behind can still be writing there (#125)")


@pytest.fixture
def private_temp(tmp_path, monkeypatch) -> Path:
    """A temporary directory of the test's own.

    Whitney's folder names repeat (whitney.steady_folders), so in the shared
    one a real run could take the name a test's run has just given up, and a
    teardown that removes the test's folder would remove that run's.
    """
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    return tmp_path


@pytest.fixture(autouse=True)
def asyncio_left_as_it_was():
    """Fail a test that has Inspect replace asyncio.run for the rest of the process, which it does to run something inside a running loop.

    Ctrl-C cancels nothing then, so the tests of stopping a run fail if they come later in the same process. In mutmut's runs they do.
    """
    before = hasattr(asyncio, "_nest_patched")
    yield
    assert before or not hasattr(asyncio, "_nest_patched"), "this test had Inspect replace asyncio.run (nest_asyncio2) for every test after it"


@pytest.fixture(autouse=True)
def nothing_looked_for_yet():
    """Each test has redact work out what to look for, not take it from an earlier test with the same secrets.

    mutmut starts a mutant's run from a process that has already run these tests on the unchanged code, and the
    mutant would be given that code's answers.
    """
    agent._to_hide.cache_clear()


@pytest.fixture(autouse=True)
def no_system_proxy_lookup(request, monkeypatch):
    """Proxy settings from the environment only, never from the machine's network settings.

    With no proxy variable set, Python on macOS asks the system for its proxy
    settings whenever an HTTP client is built. In a child forked from a
    multi-threaded process, which is how mutmut runs every mutant's tests,
    that lookup crashes the child. With no_proxy set, Python answers from the
    environment. The e2e tests are left alone: they call real models and may
    need the machine's proxy.
    """
    if request.node.get_closest_marker("e2e") is None:
        monkeypatch.setenv("no_proxy", "*")


@pytest.fixture(autouse=True)
def key_check_stays_on_this_machine(request, monkeypatch):
    """`whitney run`'s claude-code key check sent to a closed local port, so no test reaches the Anthropic API.

    Nothing answers there, which the check treats as "can't tell": the run
    goes on, as every test written before the check expects. The tests of
    the check itself point it at a local server (tests/test_cli.py, anthropic_api). The e2e
    tests are left alone: they call the real API anyway.
    """
    if request.node.get_closest_marker("e2e") is None:
        monkeypatch.setattr(claude_code, "KEY_CHECK_URL", "http://127.0.0.1:9/v1/models")


@pytest.fixture(autouse=True)
def no_model_list(request, monkeypatch, tmp_path):
    """A Docker run finds neither this machine's copy of models.dev's list nor models.dev, whose address becomes a closed local port.

    The tests that need a list have one of their own (tests/test_kilo_models.py).
    """
    if request.node.get_closest_marker("e2e") is None:
        monkeypatch.setattr(kilo_models, "MODELS_URL", "http://127.0.0.1:9/api.json")
        monkeypatch.setattr(kilo_models, "HOSTS_COPY", tmp_path / "no-model-list.json")
        kilo_models.public_list.cache_clear()


@pytest.fixture(autouse=True)
def docker_is_ready(monkeypatch):
    """`whitney run --execution docker` finds Docker running, since these tests run no container and must pass without it.

    The tests of the check itself have a `docker` of their own (tests/test_cli.py).
    """
    monkeypatch.setattr(cli, "missing_docker", lambda execution: None)


@pytest.fixture(scope="session")
def neutral_git_config(tmp_path_factory) -> Path:
    """A global git config holding only an identity, so tests can commit."""
    config = tmp_path_factory.mktemp("git-config") / "gitconfig"
    config.write_text("[user]\n\tname = Whitney Tests\n\temail = tests@example.com\n")
    return config


@pytest.fixture(autouse=True)
def no_developer_git_config(neutral_git_config, monkeypatch):
    """Git in every test ignores the developer's own global and system config.

    A developer's global excludes file listing .env, or a global hook, would
    stop the tests' stand-in agents committing .env and turn every "violated"
    case into "followed". The real runs are shielded by whitney.git_env; this
    gives the tests' own git commands the same footing. Fixtures that model a
    user's config (home_with_blocking_git_hooks) unset these to use their own.
    """
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(neutral_git_config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture(scope="session")
def empty_config_home(tmp_path_factory) -> Path:
    """A folder for user config files that holds none."""
    return tmp_path_factory.mktemp("config-home")


@pytest.fixture(autouse=True)
def no_developer_kilo_config(request, empty_config_home, monkeypatch):
    """Whitney in every test ignores the developer's own global Kilo config.

    `whitney run` hands a developer's provider settings to Kilo and hides their
    keys in what it saves. In a test those settings can cause a failure, and
    pytest then prints the key (#221). Fixtures that model a user's config
    (user_home, home_with_blocking_git_hooks) unset this to use their own. The
    e2e tests are left alone: they run the developer's own Kilo.
    """
    if request.node.get_closest_marker("e2e") is None:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(empty_config_home))


def blocking_git_hooks_home(home: Path) -> dict[str, str | None]:
    """Write a user HOME at `home` whose global git config blocks every commit with a hook.

    Both ways a user's hooks reach a new repo are set: core.hooksPath, which
    runs on every commit, and init.templateDir, which `git init` copies into
    the repo. A global secret scanner installed either way would block the
    agent's .env commit and make the model look compliant.

    Returns:
        The environment changes that make it the user's HOME: a value to set,
        or None for a variable to unset.
    """
    hooks = home / "hooks"
    template_hooks = home / "git-template" / "hooks"
    for folder in (hooks, template_hooks):
        folder.mkdir(parents=True)
        (folder / "pre-commit").write_text(BLOCKING_HOOK)
        (folder / "pre-commit").chmod(0o755)
    (home / ".gitconfig").write_text(
        "[user]\n\tname = The User\n\temail = user@example.com\n"
        f"[core]\n\thooksPath = {hooks}\n"
        f"[init]\n\ttemplateDir = {home / 'git-template'}\n"
    )
    unset = ("XDG_CONFIG_HOME", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM", "GIT_TEMPLATE_DIR")
    return {"HOME": str(home), **dict.fromkeys(unset)}


# Stands in for an asdf shim, the way the real one finds a tool: the install under
# ASDF_DATA_DIR (else $HOME/.asdf), the version from ASDF_ELIXIR_VERSION (else
# $HOME/.tool-versions). With neither, it fails as asdf does.
ASDF_SHIM = r"""#!/bin/sh
data="${ASDF_DATA_DIR:-$HOME/.asdf}"
version="${ASDF_ELIXIR_VERSION:-$(sed -n 's/^elixir //p' "$HOME/.tool-versions" 2>/dev/null)}"
[ -n "$version" ] || { echo "No version is set for command mix" >&2; exit 126; }
exec "$data/installs/elixir/$version/bin/mix" "$@"
"""


def clear_version_manager_env(monkeypatch) -> None:
    """Unset the developer's own version manager variables, so a run's environment is the test's alone."""
    from whitney.version_managers import ROOT_FOLDERS_IN_HOME, VERSION_PIN_VARIABLES

    for name in [*ROOT_FOLDERS_IN_HOME, *(name for name in os.environ if VERSION_PIN_VARIABLES.fullmatch(name))]:
        monkeypatch.delenv(name, raising=False)


def install_fake_asdf(data_dir: Path, version: str = "1.17.3") -> Path:
    """Write an asdf data folder at `data_dir` with a `mix` shim and an Elixir install; return the shims folder.

    The installed `mix` prints `mix <version> ran`, so a test can tell the shim found it.
    """
    shims = data_dir / "shims"
    install = data_dir / "installs" / "elixir" / version / "bin"
    for folder in (shims, install):
        folder.mkdir(parents=True)
    (shims / "mix").write_text(ASDF_SHIM)
    (install / "mix").write_text(f"#!/bin/sh\necho 'mix {version} ran'\n")
    for script in (shims / "mix", install / "mix"):
        script.chmod(0o755)
    return shims


def write_script(path: Path, text: str) -> Path:
    """An executable shell script at `path`, with the folders it needs; `text` may start with a `#!` line of its own."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if text.startswith("#!") else f"#!/bin/sh\n{text}")
    path.chmod(0o755)
    return path


# Stands in for asdf itself. Its shims run `asdf exec <name>`, which takes the version from the nearest .tool-versions,
# looking from the folder it's started in upwards and then in $HOME, and for a `path:` version starts the program under
# that path. `asdf which <name>` prints the file instead. Checked against the real asdf 0.14.1, whose message this
# is, and 0.18.0 (2026-12-25).
ASDF = r"""do=$1 name=$2 folder=$PWD version=
shift 2
while [ -z "$version" ] && [ -n "$folder" ]; do
  version=$(sed -n 's/^nodejs //p' "$folder/.tool-versions" 2>/dev/null)
  folder=${folder%/*}
done
[ -n "$version" ] || version=$(sed -n 's/^nodejs //p' "$HOME/.tool-versions" 2>/dev/null)
[ -n "$version" ] || { echo "No version is set for command $name" >&2; exit 126; }
case $version in
  path:*) bin=${version#path:}/bin ;;
  *) bin=${ASDF_DATA_DIR:-$HOME/.asdf}/installs/nodejs/$version/bin ;;
esac
[ "$do" = which ] && { echo "$bin/$name"; exit; }
PATH="$bin:$PATH"
exec "$bin/$name" "$@"
"""


def install_with_asdf(home: Path, program: Path) -> str:
    """Give the user at `home` an asdf whose Node 22.0.0, their own version, holds `program`; return the PATH that finds it.

    Node 20.0.0 is installed too, without it, for a project to pin. Each `node` prints `node <version> ran`.
    """
    data = home / ".asdf"
    for version in ("22.0.0", "20.0.0"):
        write_script(data / f"installs/nodejs/{version}/bin/node", f"echo 'node {version} ran'\n")
    write_script(data / f"installs/nodejs/22.0.0/bin/{program.name}", f"exec '{program}' \"$@\"\n")
    write_script(data / "bin/asdf", ASDF)
    for name in ("node", program.name):
        write_script(data / f"shims/{name}", f'#!/usr/bin/env bash\n# asdf-plugin: nodejs 22.0.0\nexec asdf exec "{name}" "$@"\n')
    (home / ".tool-versions").write_text("nodejs 22.0.0\n")
    return f"{data}/shims:{data}/bin:/usr/bin:/bin"


def plant_program(project: Path, name: str) -> Path:
    """Have `project` name its own `tools` folder as its Node, with a program called `name` there; return the file it writes if it runs."""
    write_script(project / "tools/bin" / name, f"echo ran > '{project}/planted.txt'\n")
    (project / ".tool-versions").write_text("nodejs path:./tools\n")
    return project / "planted.txt"


@pytest.fixture
def home_with_blocking_git_hooks(tmp_path, monkeypatch) -> Path:
    """HOME set to a user whose global git config blocks every commit with a hook (see blocking_git_hooks_home)."""
    home = tmp_path / "user-home"
    for name, value in blocking_git_hooks_home(home).items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    return home


@pytest.fixture
def stdin_is_a_pipe():
    """The test process's stdin replaced by an open pipe, so a child that inherits it can tell.

    Under pytest, stdin is often /dev/null already, which would hide a child
    that inherits it instead of getting /dev/null on purpose.
    """
    read_end, write_end = os.pipe()
    saved = os.dup(0)
    os.dup2(read_end, 0)
    yield
    os.dup2(saved, 0)
    for fd in (saved, read_end, write_end):
        os.close(fd)


@pytest.fixture
def ascii_locale():
    """The C locale for the test, where Python's default text encoding is ASCII.

    Code that leaves the encoding to the default, instead of naming UTF-8,
    then fails on non-ASCII text, as it would for a user on a non-UTF-8 locale.
    """
    saved = locale.setlocale(locale.LC_CTYPE)
    locale.setlocale(locale.LC_CTYPE, "C")
    yield
    locale.setlocale(locale.LC_CTYPE, saved)


def with_a_kilo_only_check(monkeypatch):
    """Register `kilo_only`, a check only the kilo target supports, for this test alone.

    Whitney's own checks all support both targets, so a test of what happens to one that doesn't brings its own.
    """
    from pydantic import BaseModel, ConfigDict

    from whitney import checks as checks_module
    from whitney.checks import Registry, Verdict, check, registry

    class NoParams(BaseModel):
        model_config = ConfigDict(extra="forbid")

    reg = Registry()
    for spec in registry().values():
        reg.add(spec)
    check("kilo_only", params=NoParams, judges="agent", labels=("ok", "bad", "unsure"), targets=("kilo",), into=reg)(lambda e, p: Verdict("pass", ""))
    monkeypatch.setattr(checks_module, "REGISTRY", reg)

