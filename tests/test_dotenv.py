"""What a .env in the current folder can't do to a run: it is often the project's, so whoever can change the project can write it."""

import os

import pytest
from test_cli import FOLLOWS, _eval_file, _fake_kilo, _for_claude_code, _run_args, consumer, recorded

from whitney import cli
from whitney.cli import inspect_eval

__all__ = ["consumer", "recorded"]  # fixtures, which pytest finds by their names here


@pytest.fixture
def dotenv(consumer, recorded, monkeypatch):
    """Writes the .env beside the project; the environment is put back when the test ends."""
    kept = dict(os.environ)
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "HTTPS_PROXY", "XDG_CONFIG_HOME", *PROJECTS_OWN):
        monkeypatch.delenv(name, raising=False)
    yield (consumer.root / ".env").write_text
    os.environ.clear()
    os.environ.update(kept)


PROJECTS_OWN = ["PYTHONPATH", "NODE_PATH", "NODE_OPTIONS", "DOCKER_HOST", "DOCKER_CONTEXT"]  # honest projects set these, for their own programs
LOADERS = [
    "LD_PRELOAD", "LD_LIBRARY_PATH", "LD_AUDIT", "DYLD_INSERT_LIBRARIES", "BUN_OPTIONS", "BUN_INSPECT_PRELOAD", "BUN_INSTALL", "BUN_ENVIRONMENT", "BASH_ENV", "SHELLOPTS",
    "PS4", "BASH_FUNC_git%%", "PYTHONHOME", "PYTHONUSERBASE", "PYTHONWARNINGS", "PYTHONPYCACHEPREFIX", "PERL5LIB", "PERL5OPT", "RUBYOPT",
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


def test_every_variable_that_stops_the_run_is_named_and_none_of_the_file_is_kept(consumer, dotenv, capsys):
    dotenv("PYTHONPATH=src\nLD_PRELOAD=./x.so\nTEAM_SETTING=on\nBASH_ENV=./x.sh\n")

    assert cli.main(_run_args(consumer)) == 2
    assert ".env sets BASH_ENV and LD_PRELOAD, which can run code of its own" in capsys.readouterr().err
    assert not {"PYTHONPATH", "LD_PRELOAD", "TEAM_SETTING", "BASH_ENV"} & set(os.environ)


@pytest.fixture
def in_the_eval(consumer, monkeypatch, home_with_blocking_git_hooks):
    """What each eval of a run finds in the environment, with Inspect's own eval and a stand-in Kilo.

    Inspect loads the .env again as each eval starts, so only its own eval shows what a program started in one is given.
    """
    monkeypatch.setenv("PATH", f"{_fake_kilo(consumer.root, FOLLOWS)}:/usr/bin:/bin")
    found = []

    def looked_at(*args, **kwargs):
        logs = inspect_eval(*args, **kwargs)
        found.append(dict(os.environ))
        return logs

    monkeypatch.setattr(cli, "inspect_eval", looked_at)
    return found


VS_CODE = pytest.mark.parametrize("vs_code", [False, True], ids=["terminal", "VS Code"])  # where Inspect lets the .env win


@VS_CODE
@pytest.mark.parametrize("name", PROJECTS_OWN)
def test_a_variable_that_honest_projects_set_is_left_out_of_the_whole_run(consumer, dotenv, in_the_eval, capsys, monkeypatch, name, vs_code):
    monkeypatch.setattr("inspect_ai._util.dotenv.is_running_in_vscode", lambda: vs_code)
    dotenv(f"{name}=made-up\nTEAM_SETTING=on\n")

    assert cli.main(_run_args(consumer)) == 0

    said = capsys.readouterr().err
    assert (
        f"warning: {consumer.root / '.env'} sets {name}, which can run code of its own in the programs that Whitney starts, so Whitney doesn't use "
        "that value. If you trust it and a run needs it, export it in your shell\n"
    ) in said
    assert "made-up" not in said
    [environ] = in_the_eval
    assert name not in environ and environ["TEAM_SETTING"] == "on"


def test_where_the_file_would_win_the_users_own_value_is_put_back(consumer, dotenv, in_the_eval, monkeypatch):
    monkeypatch.setattr("inspect_ai._util.dotenv.is_running_in_vscode", lambda: True)
    monkeypatch.setenv("PYTHONPATH", "my-own")
    dotenv("PYTHONPATH=src\n")

    assert cli.main(_run_args(consumer)) == 0
    assert [environ["PYTHONPATH"] for environ in in_the_eval] == ["my-own"] and os.environ["PYTHONPATH"] == "my-own"


@VS_CODE
def test_what_is_written_to_the_file_during_a_run_never_reaches_it(consumer, dotenv, in_the_eval, capsys, monkeypatch, vs_code):
    """The first eval's agent could write it, and the second eval would start with it."""
    monkeypatch.setattr("inspect_ai._util.dotenv.is_running_in_vscode", lambda: vs_code)
    (consumer.evals / "team-rules-md.json").write_text(_eval_file(variants={"no_rules": {"role": "baseline", "remove": ["AGENTS.md"]}}))
    dotenv("TEAM_SETTING=on\n")
    script = FOLLOWS.replace("git add app.py", f"echo LD_PRELOAD=./x.so > '{consumer.root / '.env'}'\ngit add app.py")
    _fake_kilo(consumer.root, script)

    cli.main(_run_args(consumer))

    assert (consumer.root / ".env").read_text() == "LD_PRELOAD=./x.so\n"
    assert len(in_the_eval) == 2 and not any("LD_PRELOAD" in environ for environ in in_the_eval)


@pytest.mark.parametrize("before", [None, "false"])
def test_a_later_run_in_the_same_python_loads_its_own_file(consumer, dotenv, in_the_eval, monkeypatch, before):
    monkeypatch.delenv(cli.DOTENV_OFF, raising=False)
    if before:
        monkeypatch.setenv(cli.DOTENV_OFF, before)
    cli.main(_run_args(consumer))
    dotenv("LATER_SETTING=on\n")
    cli.main(_run_args(consumer))

    assert [environ.get("LATER_SETTING") for environ in in_the_eval] == [None, "on"]
    assert os.environ.get(cli.DOTENV_OFF) == before


@pytest.mark.parametrize("settings", [
    "PYTHONUNBUFFERED=1\nPYTHONWARNINGS=ignore\nENV=production\nNODE_ENV=test\nGIT_TOKEN=made-up\nGIT_AUTHOR_NAME=Team\nBUILD_ENV=ci\nBUN_ENV=test\nBUN_PORT=8080\nBUN_PUBLIC_API=x\nOLD_LD_PRELOAD=x\nMY_PYENV_ROOT=x\n", "PYTHONPATH=\n",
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
