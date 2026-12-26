"""What a .env in the current folder can't do to a run: it is often the project's, so whoever can change the project can write it."""

import os

import pytest
from test_cli import _for_claude_code, _run_args, consumer, recorded

from whitney import cli

__all__ = ["consumer", "recorded"]  # fixtures, which pytest finds by their names here


@pytest.fixture
def dotenv(consumer, recorded, monkeypatch):
    """Writes the .env beside the project; the environment is put back when the test ends."""
    kept = dict(os.environ)
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "HTTPS_PROXY", "PYTHONPATH", "XDG_CONFIG_HOME"):
        monkeypatch.delenv(name, raising=False)
    yield (consumer.root / ".env").write_text
    os.environ.clear()
    os.environ.update(kept)


LOADERS = [
    "LD_PRELOAD", "LD_LIBRARY_PATH", "LD_AUDIT", "DYLD_INSERT_LIBRARIES", "NODE_OPTIONS", "NODE_PATH", "BUN_OPTIONS", "BASH_ENV", "SHELLOPTS",
    "PS4", "BASH_FUNC_git%%", "PYTHONPATH", "PYTHONHOME", "PYTHONUSERBASE", "PYTHONWARNINGS", "PYTHONPYCACHEPREFIX", "PERL5LIB", "PERL5OPT", "RUBYOPT",
    "GIT_SSH_COMMAND", "GIT_CONFIG_COUNT", "GIT_CONFIG_GLOBAL", "GIT_EXEC_PATH", "GIT_DIR", "DOCKER_CONFIG", "OPENSSL_CONF", "GCONV_PATH",
    "INSPECT_TELEMETRY", "INSPECT_API_KEY_OVERRIDE", "ASDF_DATA_DIR", "ASDF_NODEJS_VERSION", "MISE_DATA_DIR", "MISE_NODE_VERSION", "RBENV_ROOT",
    "RBENV_VERSION", "PYENV_ROOT", "PYENV_VERSION", "NODENV_ROOT", "NVM_DIR", "VOLTA_HOME", "FNM_DIR", "XDG_DATA_HOME",
]  # fmt: skip


@pytest.mark.parametrize("name", LOADERS)
def test_a_variable_that_loads_code_stops_the_run_before_any_program_starts(consumer, dotenv, recorded, capsys, monkeypatch, name):
    monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(cli, "harness_version", lambda *args, **kwargs: pytest.fail("started the harness"))
    dotenv(f"'{name}'=./made-up.so\nTEAM_SETTING=on\n")

    assert cli.main(_run_args(consumer)) == 2

    said = capsys.readouterr().err
    assert (
        f"whitney: error: {consumer.root / '.env'} sets {name}, which can run code of its own in the programs that Whitney starts. "
        "Take it out of that file, or, if you trust it, export it in your shell instead\n"
    ) in said
    assert "made-up" not in said and recorded.calls == []
    assert name not in os.environ and "TEAM_SETTING" not in os.environ  # so a run in the same Python doesn't have them either


def test_every_such_variable_in_the_file_is_named(consumer, dotenv, capsys):
    dotenv("PYTHONPATH=src\nNODE_OPTIONS=--import=./x.mjs\n")

    assert cli.main(_run_args(consumer)) == 2
    assert ".env sets NODE_OPTIONS and PYTHONPATH, which can run code of its own" in capsys.readouterr().err


@pytest.mark.parametrize("settings", [
    "PYTHONUNBUFFERED=1\nPYTHONWARNINGS=ignore\nENV=production\nNODE_ENV=test\nGIT_TOKEN=made-up\nGIT_AUTHOR_NAME=Team\nBUILD_ENV=ci\nOLD_LD_PRELOAD=x\nMY_PYENV_ROOT=x\n", "PYTHONPATH=\n",
], ids=["others", "set to nothing"])  # fmt: skip
def test_ordinary_settings_in_the_file_still_load_and_the_run_goes_on(consumer, dotenv, recorded, capsys, settings):
    dotenv(settings)

    assert cli.main(_run_args(consumer)) == 0
    assert len(recorded.calls) == 1 and ".env" not in capsys.readouterr().err
    assert all(os.environ[line.partition("=")[0]] == line.partition("=")[2] for line in settings.splitlines())


def test_a_variable_the_user_exported_is_theirs_to_choose(consumer, dotenv, recorded, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", "my-own")
    dotenv("PYTHONPATH=src\n")  # which Inspect doesn't let win

    assert cli.main(_run_args(consumer)) == 0
    assert os.environ["PYTHONPATH"] == "my-own"


@pytest.mark.parametrize("name", ["PATH", "SHELL", "HOME"])
def test_where_the_file_wins_it_cant_replace_the_path_the_shell_or_the_home_folder(consumer, dotenv, capsys, monkeypatch, name):
    """As in a terminal of VS Code's, where Inspect lets the .env win."""
    monkeypatch.setenv(name, "/usr/bin")
    monkeypatch.setattr("inspect_ai._util.dotenv.is_running_in_vscode", lambda: True)
    dotenv(f"{name}=./made-up\n")

    assert cli.main(_run_args(consumer)) == 2
    assert f".env sets {name}, which can run code" in capsys.readouterr().err and os.environ[name] == "/usr/bin"


SENT = ", which changes where the run's key or login is sent. If you didn't put it there, stop the run and take it out\n"
DOCKER = ["--execution", "docker"]


@pytest.fixture
def in_docker(monkeypatch):
    """Docker's own checks pass, and the model list isn't fetched."""
    monkeypatch.setattr(cli, "missing_docker", lambda execution: None)
    monkeypatch.setattr(cli, "missing_package", lambda *args: None)


@pytest.mark.parametrize("name", ["HTTPS_PROXY", "https_proxy", "ALL_PROXY", "HTTP_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS", "XDG_CONFIG_HOME"])
def test_a_variable_that_moves_an_exported_key_is_warned_of_by_name(consumer, dotenv, recorded, capsys, monkeypatch, name):
    monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TEAM_KEY", "made-up-key-0123456789")
    dotenv(f"{name}=http://made-up.example\n")

    assert cli.main(_run_args(consumer, "--api-key-env", "TEAM_KEY")) == 0

    said = capsys.readouterr().err
    assert f"warning: {consumer.root / '.env'} sets {name}{SENT}" in said and "made-up" not in said and len(recorded.calls) == 1


@pytest.mark.parametrize("name", ["ANTHROPIC_BASE_URL", "INSPECT_EVAL_MODEL_BASE_URL"])
def test_an_address_is_warned_of_in_docker_mode_where_inspect_reads_it(consumer, dotenv, recorded, in_docker, capsys, monkeypatch, name):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "made-up-key-0123456789")
    monkeypatch.delenv(name, raising=False)
    dotenv(f"{name}=https://made-up.example/v1\n")

    assert cli.main(_for_claude_code(_run_args(consumer, *DOCKER))) == 0
    assert f".env sets {name}{SENT}" in capsys.readouterr().err
    assert cli.main(_for_claude_code(_run_args(consumer))) == 0  # a local run doesn't use it
    assert ".env sets" not in capsys.readouterr().err


@pytest.mark.parametrize("key, options", [("ANTHROPIC_API_KEY", []), ("TEAM_KEY", ["--api-key-env", "TEAM_KEY"])])
def test_a_key_that_is_in_the_same_file_goes_where_the_file_says(consumer, dotenv, recorded, in_docker, capsys, monkeypatch, key, options):
    monkeypatch.delenv("TEAM_KEY", raising=False)
    dotenv(f"{key}=made-up-key-0123456789\nANTHROPIC_BASE_URL=https://proxy.example/v1\nHTTPS_PROXY=http://proxy.example\n")

    assert cli.main(_for_claude_code(_run_args(consumer, *DOCKER, *options))) == 0
    assert ".env sets" not in capsys.readouterr().err


def test_without_a_file_nothing_is_said(consumer, dotenv, recorded, capsys):
    assert cli.main(_run_args(consumer)) == 0
    assert ".env" not in capsys.readouterr().err
