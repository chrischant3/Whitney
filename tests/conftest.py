"""Fixtures shared across test files."""

import locale
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from whitney import claude_code

BLOCKING_HOOK = "#!/bin/sh\necho \"blocked by the user's own hook\" >&2\nexit 1\n"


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
    the check itself point it at a local server (anthropic_api). The e2e
    tests are left alone: they call the real API anyway.
    """
    if request.node.get_closest_marker("e2e") is None:
        monkeypatch.setattr(claude_code, "KEY_CHECK_URL", "http://127.0.0.1:9/v1/models")


@pytest.fixture
def anthropic_api(monkeypatch):
    """A local stand-in for the Anthropic API's model list, with the key check pointed at it.

    It answers 200 to `good_key`, 400 to a request without the
    anthropic-version header the real API requires, and `status` (401 unless a test changes it)
    to any other key, and keeps each request's path and key in `seen`.
    """
    api = SimpleNamespace(good_key="sk-ant-accepted-0123", status=401, seen=[])

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            key = self.headers.get("x-api-key")
            api.seen.append((self.path, key))
            status = 400 if self.headers.get("anthropic-version") != "2023-06-01" else 200 if key == api.good_key else api.status
            self.send_response(status)
            self.end_headers()
            self.wfile.write(b'{"data": []}')

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(claude_code, "KEY_CHECK_URL", f"http://127.0.0.1:{server.server_port}/v1/models")
    yield api
    server.shutdown()
    server.server_close()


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

