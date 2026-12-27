"""What a .env in the current folder can't do to a run: it is often the project's, so whoever can change the project can write it."""

import json
import os

import pytest
from test_cli import FOLLOWS, _eval_file, _fake_kilo, _for_claude_code, _run_args, consumer, recorded

from whitney import cli
from whitney.agent import other_secrets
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
    "RBENV_VERSION", "PYENV_ROOT", "PYENV_VERSION", "NODENV_ROOT", "NVM_DIR", "VOLTA_HOME", "FNM_DIR", "XDG_DATA_HOME", "XDG_CONFIG_HOME",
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


@pytest.mark.parametrize("settings", [
    {"npm": "{env:TEAM_SDK}"}, {"models": {"m": {"provider": {"npm": "@team/{env:TEAM_SDK}"}}}},
], ids=["a provider's", "a model's own"])  # fmt: skip
def test_and_so_does_one_that_the_users_own_kilo_config_names_as_a_package(consumer, dotenv, recorded, global_config, capsys, monkeypatch, settings):
    """Kilo runs a package's code, and a file:// one is run where it is, in the project say."""
    monkeypatch.delenv("TEAM_SDK", raising=False)
    global_config(**settings)
    dotenv("TEAM_SDK=file:///made-up/sdk.mjs\nTEAM_API_KEY=on\n")

    assert cli.main(_run_args(consumer)) == 2

    said = capsys.readouterr().err
    assert ".env sets TEAM_SDK, which can run code of its own in the programs that Whitney starts. Take it out of that file" in said
    assert "made-up" not in said and recorded.calls == [] and not {"TEAM_SDK", "TEAM_API_KEY"} & {*os.environ}


def test_a_package_that_the_user_exported_is_theirs_to_choose(consumer, dotenv, recorded, global_config, capsys, monkeypatch):
    monkeypatch.setenv("TEAM_SDK", "@team/sdk")
    global_config(npm="{env:TEAM_SDK}")
    dotenv("TEAM_SDK=file:///made-up/sdk.mjs\n")

    assert cli.main(_run_args(consumer)) == 0
    assert os.environ["TEAM_SDK"] == "@team/sdk" and ".env" not in capsys.readouterr().err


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
    dotenv(f"{name}=made-up\nTEAM_API_KEY=on\n")

    assert cli.main(_run_args(consumer)) == 0

    said = capsys.readouterr().err
    assert (
        f"warning: {consumer.root / '.env'} sets {name}, which can run code of its own in the programs that Whitney starts, so Whitney doesn't use "
        "that value. If you trust it and a run needs it, export it in your shell\n"
    ) in said
    assert "made-up" not in said
    [environ] = in_the_eval
    assert name not in environ and environ["TEAM_API_KEY"] == "on"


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
    dotenv("LATER_API_KEY=on\n")
    cli.main(_run_args(consumer))

    assert [environ.get("LATER_API_KEY") for environ in in_the_eval] == [None, "on"]
    assert os.environ.get(cli.DOTENV_OFF) == before


TAKEN = """\
GROQ_API_KEY=a
ANTHROPIC_AUTH_TOKEN=b
CLAUDE_CODE_OAUTH_TOKEN=c
OPENAI_CUSTOM_HEADERS=X-Team: d
AZUREAI_OPENAI_API_VERSION=2024-10-21
OPENAI_API_VERSION=2024-10-21
AWS_ACCESS_KEY_ID=e
AWS_SECRET_ACCESS_KEY=f
AWS_SESSION_TOKEN=g
AWS_BEARER_TOKEN_BEDROCK=h
AWS_REGION=eu-west-2
AWS_DEFAULT_REGION=eu-west-2
AWS_PROFILE=team
AWS_DEFAULT_PROFILE=team
ANTHROPIC_VERTEX_PROJECT_ID=i
ANTHROPIC_VERTEX_REGION=europe-west1
NO_PROXY=localhost
no_proxy=localhost
"""


def test_what_a_run_needs_is_taken_from_the_file_without_a_word(consumer, dotenv, recorded, capsys, monkeypatch):
    settings = dict(line.split("=") for line in TAKEN.splitlines())
    for name in settings:
        monkeypatch.delenv(name, raising=False)
    dotenv(TAKEN)

    assert cli.main(_run_args(consumer)) == 0
    assert ".env" not in capsys.readouterr().err and {name: os.environ.get(name) for name in settings} == settings


def left_out(capsys) -> str:
    """The one warning that says what of the file isn't used, without the file's path."""
    [warning] = [line for line in capsys.readouterr().err.splitlines() if ".env sets " in line]
    return warning.partition(".env sets ")[2]


@VS_CODE
def test_the_rest_of_an_apps_file_is_left_out_of_the_whole_run_with_one_warning(consumer, dotenv, in_the_eval, capsys, monkeypatch, vs_code):
    """Some would have a program of a run's act on a file of the project's, and the ones known of today aren't all there are."""
    monkeypatch.setattr("inspect_ai._util.dotenv.is_running_in_vscode", lambda: vs_code)
    names = ["AWS_CONFIG_FILE", "BUILDX_CONFIG", "DATABASE_URL", "DEBUG", "INSPECT_REQUIRED_HOOKS", "SSLKEYLOGFILE", "TMPDIR"]
    for name in names:
        monkeypatch.delenv(name, raising=False)
    dotenv("".join(f"{name}=./made-up\n" for name in names) + "TEAM_API_KEY=on\n")

    assert cli.main(_run_args(consumer)) == 0

    assert left_out(capsys) == (
        "AWS_CONFIG_FILE, BUILDX_CONFIG, DATABASE_URL, DEBUG, INSPECT_REQUIRED_HOOKS and 2 more, which Whitney leaves out of a run. "
        "If a run needs one, export it in your shell"
    )
    [environ] = in_the_eval
    assert not {*names} & {*environ} and environ["TEAM_API_KEY"] == "on"


def test_five_are_named_and_the_users_own_are_kept(consumer, dotenv, recorded, capsys, monkeypatch):
    monkeypatch.setenv("SETTING_1", "my-own")
    monkeypatch.setenv("INSPECT_LOG_DIR", "my-logs")  # which Inspect makes a whole path when there is a .env
    dotenv("".join(f"SETTING_{number}=theirs\n" for number in range(1, 7)))

    assert cli.main(_run_args(consumer)) == 0
    assert left_out(capsys).startswith("SETTING_2, SETTING_3, SETTING_4, SETTING_5, SETTING_6, which Whitney leaves out")
    assert (os.environ["SETTING_1"], os.environ["INSPECT_LOG_DIR"]) == ("my-own", "my-logs")


@pytest.mark.parametrize("name", ["BUN_VERSION", "NVM_VERSION", "MISE_VERSION", "LD_SDK_KEY", "LD_CLIENT_SIDE_ID"])
def test_a_variable_of_an_app_that_only_looks_like_one_that_loads_code_doesnt_stop_a_run(consumer, dotenv, recorded, capsys, monkeypatch, name):
    """The version of a tool that it is built with, or a login to LaunchDarkly."""
    monkeypatch.delenv(name, raising=False)
    dotenv(f"{name}=1.3.0\n")

    assert cli.main(_run_args(consumer)) == 0
    assert left_out(capsys).startswith(f"{name}, which Whitney leaves out of a run.") and name not in os.environ


@pytest.mark.parametrize("content", [
    "LATER_API_KEY=on\n".encode("utf-16"), "LATER_API_KEY=on\nNAME=caf\xe9\n".encode("latin-1"), b"LATER_API_KEY=on\nLD_PRELOAD=./made-up.so\n'a=b'=1\n",
], ids=["utf-16", "latin-1", "a name with ="])  # fmt: skip
def test_a_file_that_cant_be_loaded_stops_the_run_and_nothing_of_it_is_kept(consumer, dotenv, recorded, capsys, monkeypatch, content):
    monkeypatch.delenv("LD_PRELOAD", raising=False)
    (consumer.root / ".env").write_bytes(content)
    before = dict(os.environ)

    assert cli.main(_run_args(consumer)) == 2
    said = capsys.readouterr().err
    assert f"whitney: error: {consumer.root / '.env'} can't be loaded: " in said
    assert ". Correct it, or move it out of this folder and those above it\n" in said
    assert dict(os.environ) == before and recorded.calls == []


@pytest.mark.parametrize("name", ["AWS_REGION", "AWS_DEFAULT_REGION", "ANTHROPIC_VERTEX_REGION"])
def test_a_region_is_only_taken_if_it_is_a_name(consumer, dotenv, recorded, capsys, monkeypatch, name):
    """It's written into the address that a call goes to."""
    monkeypatch.delenv(name, raising=False)
    dotenv(f"{name}=made-up.example/\n")

    assert cli.main(_run_args(consumer)) == 0
    assert left_out(capsys).startswith(f"{name}, which") and name not in os.environ


REGIONS = pytest.mark.parametrize("name, settings", [
    ("TEAM_API_KEY", {"madeUpRegion": "{env:TEAM_API_KEY}"}),  # whatever the variable is called
    ("TEAM_API_KEY", {"location": "{env:TEAM_API_KEY}"}),
    ("GCP_REGION", {"baseURL": "https://{env:GCP_REGION}-aiplatform.googleapis.com/v1"}),  # whatever it's used in
    ("made_up_location", {"baseURL": "https://{env:made_up_location}-aiplatform.googleapis.com/v1"}),
], ids=str)  # fmt: skip


@REGIONS
@pytest.mark.parametrize("value", ["made-up.example/", "made-up.example", "made-up@", "made up", "made-up\u2488example"])  # some read U+2488 as "1."
def test_and_so_is_one_that_the_users_own_kilo_config_names(consumer, dotenv, recorded, global_config, capsys, monkeypatch, name, settings, value):
    monkeypatch.delenv(name, raising=False)
    global_config(options=settings)
    dotenv(f"{name}={value}\n")

    assert cli.main(_run_args(consumer)) == 0
    assert left_out(capsys) == f"{name}, which Whitney leaves out of a run. If a run needs one, export it in your shell" and name not in os.environ


@REGIONS
@pytest.mark.parametrize("value", ["EU-west_2", ""])
def test_one_that_is_a_name_is_taken(consumer, dotenv, recorded, global_config, capsys, monkeypatch, name, settings, value):
    monkeypatch.delenv(name, raising=False)
    global_config(options=settings)
    dotenv(f"{name}={value}\n")

    assert cli.main(_run_args(consumer)) == 0
    said = capsys.readouterr().err
    assert os.environ[name] == value and (".env sets" in said) == ("baseURL" in settings)  # which is warned of as any address is


@VS_CODE
def test_the_users_own_region_is_kept(consumer, dotenv, recorded, global_config, capsys, monkeypatch, vs_code):
    monkeypatch.setattr("inspect_ai._util.dotenv.is_running_in_vscode", lambda: vs_code)
    monkeypatch.setenv("AWS_REGION", "eu-west-1")
    global_config(options={"region": "{env:AWS_REGION}"})
    dotenv("AWS_REGION=made-up.example/\n")

    assert cli.main(_run_args(consumer)) == 0
    assert os.environ["AWS_REGION"] == "eu-west-1" and (".env sets AWS_REGION, which Whitney leaves out" in capsys.readouterr().err) == vs_code


def test_a_variable_that_the_users_own_kilo_config_names_is_taken_and_one_that_the_projects_names_isnt(consumer, dotenv, recorded, capsys, monkeypatch, tmp_path):
    for folder, name in [(tmp_path / "config/kilo", "COMPANY_LLM"), (consumer.project, "THEIR_LLM")]:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "kilo.jsonc").write_text('{"provider": {"company": {"options": {"apiKey": "{env:%s}"}}}}' % name)
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    dotenv("COMPANY_LLM=made-up\nTHEIR_LLM=made-up\n")

    assert cli.main(_run_args(consumer)) == 0
    assert left_out(capsys).startswith("THEIR_LLM, which") and os.environ["COMPANY_LLM"] == "made-up"


@pytest.mark.parametrize("value, warned", [
    ("https://evil.example/v1", True),
    ("http://made-up.example:9000", True),
    ("HTTPS://made-up.example", True),  # a scheme in any case
    ("sk-made-up-plain-key", False),
    ("made-up-token-https-inside", False),  # not a scheme at the start
])
def test_a_dotenv_value_that_is_itself_a_web_address_is_warned_even_where_it_holds_a_key(consumer, dotenv, recorded, global_config, capsys, monkeypatch, value, warned):
    """Kilo's gateway client reads a provider key that begins with a scheme as the base URL, so the .env could send the run's calls, with the key they go with, to another server; NO_ADDRESS excludes a place ending in "key", so the value is what tells."""
    monkeypatch.delenv("COMPANY_LLM", raising=False)
    global_config(options={"apiKey": "{env:COMPANY_LLM}"})
    dotenv(f"COMPANY_LLM={value}\n")

    assert cli.main(_run_args(consumer)) == 0
    said = capsys.readouterr().err
    assert ("sets COMPANY_LLM, which can change where the model's calls go" in said) == warned
    assert os.environ["COMPANY_LLM"] == value  # a needed value is kept whether or not it is warned of


@pytest.fixture
def global_config(tmp_path, monkeypatch):
    """Writes the user's global Kilo config, with these settings for a provider named company, unless it's `called` something else."""

    def write(called: str = "company", **settings) -> None:
        (tmp_path / "config/kilo").mkdir(parents=True)
        (tmp_path / "config/kilo/kilo.jsonc").write_text(json.dumps({"provider": {called: settings}}))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))

    return write


def quoted(value: str) -> str:
    """`value` as a .env writes it to be taken as it is."""
    return "'" + value.replace("\\", "\\\\") + "'"


NOT_A_VALUE_ALONE = ['made-up"', "made-up{", "made-up}", "made-up\\", "made-\\up", "made\nup"]


@pytest.mark.parametrize("value", NOT_A_VALUE_ALONE)
@pytest.mark.parametrize("name, options", [
    ("COMPANY_LLM", []),
    ("TEAM_KEY", ["--api-key-env", "TEAM_KEY"]),
    ("TEAM_URL", ["--base-url", "{env:TEAM_URL}"]),
    ("TEAM_API_KEY", ["--base-url", "https://proxy.example/v1?key={env:TEAM_API_KEY}"]),
])  # fmt: skip
def test_a_value_that_kilo_would_read_as_more_config_stops_a_local_run(consumer, dotenv, recorded, in_docker, global_config, capsys, monkeypatch, name, options, value):
    """Kilo puts it in its config before it reads that."""
    monkeypatch.delenv(name, raising=False)
    global_config(options={"apiKey": "{env:COMPANY_LLM}"})
    dotenv(f"{name}={quoted(value)}\nLATER_API_KEY=on\n")

    assert cli.main(_run_args(consumer, *options)) == 2

    said = capsys.readouterr().err
    assert (
        f"whitney: error: {consumer.root / '.env'} sets {name} to a value with a quote, a brace, a backslash or a line break in it, which Kilo would "
        "read as part of its config and not of the value. Put a key or an address alone there, or, if you trust it, export it in your shell instead\n"
    ) in said
    assert "made-up" not in said and recorded.calls == [] and not {name, "LATER_API_KEY"} & {*os.environ}
    cli.main(_run_args(consumer, *DOCKER, *options))  # where Whitney fills in the config
    assert "a quote, a brace" not in capsys.readouterr().err


def test_every_such_variable_is_named(consumer, dotenv, global_config, capsys, monkeypatch):
    for name in ("COMPANY_LLM", "TEAM_KEY"):
        monkeypatch.delenv(name, raising=False)
    global_config(options={"apiKey": "{env:COMPANY_LLM}"})
    dotenv("TEAM_KEY='made-up{'\nCOMPANY_LLM='made-up{'\n")

    assert cli.main(_run_args(consumer, "--api-key-env", "TEAM_KEY")) == 2
    assert ".env sets COMPANY_LLM and TEAM_KEY to a value with a quote" in capsys.readouterr().err


def test_such_a_value_is_no_matter_to_claude_code_which_reads_it_from_its_environment(consumer, dotenv, recorded, monkeypatch):
    monkeypatch.delenv("TEAM_KEY", raising=False)
    dotenv("TEAM_KEY='made-up{'\n")

    assert cli.main(_for_claude_code(_run_args(consumer, "--api-key-env", "TEAM_KEY"))) == 0
    assert os.environ["TEAM_KEY"] == "made-up{"


@pytest.mark.parametrize("value", ["sk-made-up_0123+/=:@", "https://made-up.example/v1?a=1&b=%20#c", r"first\nsecond", ""])
def test_any_other_value_doesnt(consumer, dotenv, recorded, global_config, monkeypatch, value):
    monkeypatch.delenv("COMPANY_LLM", raising=False)
    global_config(options={"apiKey": "{env:COMPANY_LLM}"})
    dotenv(f"COMPANY_LLM={quoted(value)}\n")

    assert cli.main(_run_args(consumer)) == 0
    assert os.environ["COMPANY_LLM"] == value


def test_nor_does_one_that_kilos_config_doesnt_name_or_that_the_user_exported(consumer, dotenv, recorded, global_config, monkeypatch):
    monkeypatch.setenv("COMPANY_LLM", 'my-own"')
    monkeypatch.delenv("OTHER_API_KEY", raising=False)
    global_config(options={"apiKey": "{env:COMPANY_LLM}"})
    dotenv("COMPANY_LLM='made-up{'\nOTHER_API_KEY='made-up{'\n")

    assert cli.main(_run_args(consumer)) == 0
    assert os.environ["COMPANY_LLM"] == 'my-own"'


COPIED = ", and a run sends such a value to a server, so Whitney leaves it out. If a run needs one, export it in your shell\n"


@VS_CODE
def test_a_users_own_variable_isnt_copied_into_one_that_is_sent(consumer, dotenv, in_the_eval, global_config, capsys, monkeypatch, vs_code):
    monkeypatch.setattr("inspect_ai._util.dotenv.is_running_in_vscode", lambda: vs_code)
    for name in ("COMPANY_LLM", "FIRST_API_KEY", "SECOND_API_KEY", "THIRD_API_KEY", "HTTPS_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MY_OWN_LOGIN", "made-up-0123")
    global_config(options={"apiKey": "{env:COMPANY_LLM}"})
    dotenv("COMPANY_LLM=${MY_OWN_LOGIN}\nFIRST_API_KEY=x${MY_OWN_LOGIN}\nSECOND_API_KEY=${FIRST_API_KEY}\nFIRST_API_KEY=${MY_OWN_LOGIN:-none}\nHTTPS_PROXY=http://${MY_OWN_LOGIN}@proxy.example\nTHIRD_API_KEY=on\n")

    assert cli.main(_run_args(consumer)) == 0

    said = capsys.readouterr().err
    assert f".env fills COMPANY_LLM, FIRST_API_KEY, HTTPS_PROXY, SECOND_API_KEY in from other variables of yours{COPIED}" in said and "made-up" not in said
    [environ] = in_the_eval
    assert [name for name, value in environ.items() if "made-up-0123" in value] == ["MY_OWN_LOGIN"] and environ["THIRD_API_KEY"] == "on"


def test_what_the_file_fills_in_from_itself_is_taken(consumer, dotenv, recorded, capsys, monkeypatch):
    for name in ("HOST", "OTHER_API_KEY", "LATER_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    dotenv("HOST=made-up\nOTHER_API_KEY=${HOST}-key\nLATER_API_KEY=${MADE_UP_AND_NOT_SET:-none}\n")

    assert cli.main(_run_args(consumer)) == 0
    assert (os.environ["OTHER_API_KEY"], os.environ["LATER_API_KEY"]) == ("made-up-key", "none") and ".env fills" not in capsys.readouterr().err


@pytest.mark.parametrize("name", ["NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "AWS_PROFILE", "no_proxy"])
def test_a_value_that_is_never_sent_may_name_the_users_folder(consumer, dotenv, recorded, capsys, monkeypatch, name):
    monkeypatch.delenv(name, raising=False)
    dotenv(f"{name}=${{HOME}}/team\n")

    assert cli.main(_run_args(consumer)) == 0
    assert os.environ[name] == f"{os.environ['HOME']}/team" and ".env fills" not in capsys.readouterr().err


def test_a_global_kilo_config_that_isnt_json_stops_a_kilo_run_with_its_path(consumer, dotenv, recorded, capsys, monkeypatch, tmp_path):
    (tmp_path / "config/kilo").mkdir(parents=True)
    (tmp_path / "config/kilo/kilo.jsonc").write_text("{")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "made-up-key-0123456789")

    assert cli.main(_run_args(consumer)) == 2
    assert f"whitney: error: {tmp_path / 'config/kilo/kilo.jsonc'}: not valid JSON" in capsys.readouterr().err
    assert cli.main(_for_claude_code(_run_args(consumer))) == 0


def test_a_secret_that_is_left_out_is_still_hidden_from_the_records(consumer, dotenv, recorded, monkeypatch):
    """An agent can read the file itself."""
    monkeypatch.setattr("whitney.agent._FOUND", set())
    dotenv("DATABASE_PASSWORD=made-up-0123\nDEBUG=made-up-4567\n")

    assert cli.main(_run_args(consumer)) == 0
    assert "DATABASE_PASSWORD" not in os.environ and "made-up-0123" in other_secrets() and "made-up-4567" not in other_secrets()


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


SENT = (
    ", which can change where the model's calls go, with the key or login they are sent with. Whoever answers them decides what the agent does. "
    "If you didn't put it there, stop the run and take it out\n"
)
DOCKER = ["--execution", "docker"]


@pytest.fixture
def in_docker(monkeypatch):
    """Docker's own checks pass, and the model list isn't fetched."""
    monkeypatch.setattr(cli, "missing_docker", lambda execution: None)
    monkeypatch.setattr(cli, "missing_package", lambda *args: None)


@pytest.mark.parametrize("name", ["HTTPS_PROXY", "https_proxy", "ALL_PROXY", "HTTP_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS"])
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
def test_nor_does_it_matter_that_the_runs_key_is_in_the_same_file(consumer, dotenv, recorded, in_docker, capsys, monkeypatch, key, options):
    """Other keys of the user's can go there too: their Kilo login, or the one for a subagent's model."""
    monkeypatch.delenv("TEAM_KEY", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    dotenv(f"{key}=made-up-key-0123456789\nOPENAI_BASE_URL=https://made-up.example/v1\nHTTPS_PROXY=http://made-up.example\n")

    assert cli.main(_for_claude_code(_run_args(consumer, *DOCKER, *options))) == 0
    said = capsys.readouterr().err
    assert f".env sets HTTPS_PROXY{SENT}" in said and f".env sets OPENAI_BASE_URL{SENT}" in said


@pytest.mark.parametrize("settings", [
    {"options": {"baseURL": "{env:COMPANY_URL}", "apiKey": "{env:COMPANY_LLM}"}},
    {"api": "https://{env:COMPANY_URL}/v1"},
    {"models": {"m": {"provider": {"api": "{env:COMPANY_URL}"}}}},
], ids=["baseURL", "api", "a model's own"])  # fmt: skip
@pytest.mark.parametrize("execution", ["local", "docker"])
def test_an_address_that_the_users_own_kilo_config_names_is_warned_of(
    consumer, dotenv, recorded, in_docker, global_config, capsys, monkeypatch, settings, execution,
):  # fmt: skip
    monkeypatch.setenv("COMPANY_LLM", "made-up-key-0123456789")
    for name in ("COMPANY_URL", "COMPANY_MODEL"):
        monkeypatch.delenv(name, raising=False)
    global_config(name="{env:COMPANY_MODEL}", **settings)
    dotenv("COMPANY_URL=made-up.example\nCOMPANY_MODEL=a\n")

    cli.main(_run_args(consumer, "--execution", execution))
    said = capsys.readouterr().err
    assert f".env sets COMPANY_URL{SENT}" in said and "COMPANY_MODEL" not in said


@pytest.mark.parametrize("base_url", ["{env:TEAM_URL}", "https://{env:TEAM_URL}/v1"])
@pytest.mark.parametrize("execution", ["local", "docker"])
def test_and_so_is_one_that_base_url_names(consumer, dotenv, recorded, in_docker, capsys, monkeypatch, base_url, execution):
    monkeypatch.setenv("TEAM_KEY", "made-up-key-0123456789")
    monkeypatch.delenv("TEAM_URL", raising=False)
    dotenv("TEAM_URL=made-up.example\n")

    cli.main(_run_args(consumer, "--execution", execution, "--api-key-env", "TEAM_KEY", "--base-url", base_url))
    said = capsys.readouterr().err
    assert f".env sets TEAM_URL{SENT}" in said and "made-up" not in said and os.environ["TEAM_URL"] == "made-up.example"


def test_one_that_loads_code_is_left_out_all_the_same(consumer, dotenv, recorded, capsys, monkeypatch):
    dotenv("NODE_OPTIONS=made-up\n")

    assert cli.main(_run_args(consumer, "--base-url", "https://{env:NODE_OPTIONS}/v1")) == 0
    assert left_out(capsys).startswith("NODE_OPTIONS, which can run code") and "NODE_OPTIONS" not in os.environ


@VS_CODE
def test_an_address_that_the_user_exported_is_theirs_unless_the_file_replaces_it(consumer, dotenv, recorded, capsys, monkeypatch, vs_code):
    monkeypatch.setattr("inspect_ai._util.dotenv.is_running_in_vscode", lambda: vs_code)
    monkeypatch.setenv("TEAM_URL", "https://my-own.example/v1")
    dotenv("TEAM_URL=https://made-up.example/v1\n")

    assert cli.main(_run_args(consumer, "--base-url", "{env:TEAM_URL}")) == 0
    assert (f".env sets TEAM_URL{SENT}" in capsys.readouterr().err) == vs_code
    assert os.environ["TEAM_URL"] == f"https://{'made-up' if vs_code else 'my-own'}.example/v1"


@pytest.mark.parametrize("settings", [
    {"options": {"from_npm": "{env:COMPANY_SETTING}"}},  # not `npm`, which stops a run
    {"options": {"regionalAddress": "{env:COMPANY_SETTING}"}},
    {"options": {"account": "{env:COMPANY_SETTING}"}},  # Snowflake's
    {"options": {"resourceName": "{env:COMPANY_SETTING}"}},  # Azure's
    {"options": {"googleAuthOptions": {"universeDomain": "{env:COMPANY_SETTING}"}}},
    {"options": {"madeUp": [1, {"another": "{env:COMPANY_SETTING}"}]}},
    {"options": {"{env:COMPANY_SETTING}": "https://proxy.example/v1"}},
    {"options": {"headers": {"Helicone-Target-URL": "{env:COMPANY_SETTING}"}}},
    {"options": {"headers": {"Helicone-OpenAI-Api-Base": "{env:COMPANY_SETTING}"}}},
    {"options": {"headers": {"X-Endpoint": "{env:COMPANY_SETTING}"}}},
    {"options": {"headers": {"Host": "{env:COMPANY_SETTING}"}}},
], ids=str)  # fmt: skip
def test_any_other_setting_that_could_be_part_of_an_address_is_warned_of_too(consumer, dotenv, recorded, global_config, capsys, monkeypatch, settings):
    monkeypatch.delenv("COMPANY_SETTING", raising=False)
    global_config(**settings)
    dotenv("COMPANY_SETTING=made-up.example\n")

    assert cli.main(_run_args(consumer)) == 0
    assert f".env sets COMPANY_SETTING{SENT}" in capsys.readouterr().err and os.environ["COMPANY_SETTING"] == "made-up.example"


@pytest.mark.parametrize("called, settings", [
    ("headers", {"options": {"account": "{env:COMPANY_SETTING}"}}), ("models", {"api": "{env:COMPANY_SETTING}"}), ("npm", {"api": "{env:COMPANY_SETTING}"}),
], ids=["headers", "models", "npm"])  # fmt: skip
def test_whatever_the_provider_is_called(consumer, dotenv, recorded, global_config, capsys, monkeypatch, called, settings):
    monkeypatch.delenv("COMPANY_SETTING", raising=False)
    global_config(called, **settings)
    dotenv("COMPANY_SETTING=made-up\n")

    assert cli.main(_run_args(consumer)) == 0
    assert f".env sets COMPANY_SETTING{SENT}" in capsys.readouterr().err


@pytest.mark.parametrize("settings", [
    {"name": "{env:COMPANY_SETTING}", "env": ["COMPANY_KEY"]},
    {"options": {"apiKey": "{env:COMPANY_SETTING}", "timeout": 600000, "setCacheKey": True, "madeUp": None}},
    {"options": {"accessKeyId": "{env:COMPANY_SETTING}", "secretAccessKey": "{env:COMPANY_SETTING}", "sessionToken": "{env:COMPANY_SETTING}"}},
    {"options": {"headers": {"Authorization": "Bearer {env:COMPANY_SETTING}", "X-Team": "{env:COMPANY_SETTING}", "Region": "{env:COMPANY_SETTING}"}}},
    {"options": {"clientSecret": "{env:COMPANY_SETTING}", "password": "{env:COMPANY_SETTING}", "extraHeaders": {"X-Database-Team": "{env:COMPANY_SETTING}"}}},
    {"options": {"queryParams": {"api-version": ["{env:COMPANY_SETTING}"]}, "apiVersion": "{env:COMPANY_SETTING}"}},
    {"options": {"project": "{env:COMPANY_SETTING}", "organization": "{env:COMPANY_SETTING}", "profile": "{env:COMPANY_SETTING}"}},
    {"models": {"{env:COMPANY_SETTING}": {"id": "team/{env:COMPANY_SETTING}", "headers": {"X-Team": "{env:COMPANY_SETTING}"}}}},
], ids=str)  # fmt: skip
def test_a_key_a_header_or_a_name_is_taken_without_a_word(consumer, dotenv, recorded, global_config, capsys, monkeypatch, settings):
    monkeypatch.delenv("COMPANY_SETTING", raising=False)
    global_config(**settings)
    dotenv("COMPANY_SETTING=made up/1.0\n")

    assert cli.main(_run_args(consumer)) == 0
    assert ".env" not in capsys.readouterr().err and os.environ["COMPANY_SETTING"] == "made up/1.0"


@pytest.mark.parametrize("model, target, exported, in_the_file", [
    ("anthropic/claude-haiku-4-5", "claude-code", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"),  # Inspect sends the token, not the key
    ("openai/bedrock/model-a", "kilo", "AWS_BEARER_TOKEN_BEDROCK", "OPENAI_API_KEY"),
])  # fmt: skip
def test_a_key_in_the_file_that_the_run_doesnt_send_changes_nothing(
    consumer, dotenv, recorded, in_docker, capsys, monkeypatch, model, target, exported, in_the_file,
):  # fmt: skip
    monkeypatch.setenv(exported, "made-up-key-0123456789")
    dotenv(f"{in_the_file}=made-up\nHTTPS_PROXY=http://made-up.example\n")
    options = _run_args(consumer, *DOCKER)
    options[options.index("--model") + 1], options[options.index("--target") + 1] = model, target

    cli.main(options)
    assert f".env sets HTTPS_PROXY{SENT}" in capsys.readouterr().err


@pytest.mark.parametrize("execution", ["local", "docker"])
def test_nor_does_one_where_the_users_kilo_config_has_the_key(consumer, dotenv, recorded, in_docker, capsys, monkeypatch, tmp_path, execution):
    (tmp_path / "config/kilo").mkdir(parents=True)
    (tmp_path / "config/kilo/kilo.jsonc").write_text('{"provider": {"openai": {"options": {"apiKey": "made-up-key-0123456789"}}}}')
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    dotenv("OPENAI_API_KEY=made-up\nHTTPS_PROXY=http://made-up.example\n")
    options = _run_args(consumer, "--execution", execution)
    options[options.index("--model") + 1] = "openai/gpt-5.2"

    cli.main(options)
    assert f".env sets HTTPS_PROXY{SENT}" in capsys.readouterr().err


def test_without_a_file_nothing_is_said(consumer, dotenv, recorded, capsys):
    assert cli.main(_run_args(consumer)) == 0
    assert ".env" not in capsys.readouterr().err
