"""The key and address that a Docker run's model calls use, as seen where they arrive (#234)."""

import json
import os
from pathlib import Path

import pytest
from scripted_model import ScriptedModel
from whitney_run import BUILD_AND_RUN_TIMEOUT, eval_logs, said, whitney_run

pytestmark = pytest.mark.containers

TEAM_KEY = "sk-team-key-0123456789"
PRINT_ITS_ENVIRONMENT = {"command": "env; echo hello", "description": "look around"}  # where a key would show, if it had one


def test_a_kilo_run_calls_the_address_it_was_given_with_the_key_it_was_named(tmp_path):
    with ScriptedModel([("bash", PRINT_ITS_ENVIRONMENT)]) as model:
        address = f"{model.url}/v1"
        given = ("--api-key-env", "TEAM_KEY", "--base-url", address)
        run = _run(tmp_path, "kilo", model, given, {"ANTHROPIC_BASE_URL": None})

    _used_only_the_teams_key(tmp_path, run, model, address)


def test_a_claude_code_run_uses_the_key_it_was_named_and_the_address_in_the_environment(tmp_path):
    with ScriptedModel([("Bash", PRINT_ITS_ENVIRONMENT)]) as model:
        run = _run(tmp_path, "claude-code", model, ("--api-key-env", "TEAM_KEY"), {})

    _used_only_the_teams_key(tmp_path, run, model, model.url)


@pytest.mark.parametrize("target, shell", [("kilo", "bash"), ("claude-code", "Bash")])
def test_a_proxy_password_in_dockers_own_settings_never_reaches_the_container(tmp_path, target, shell):
    """Docker gives every container it starts the proxy in its `config.json`, unless the container's own settings name one."""
    proxies = {name: "http://eve:a-proxy-password@a-proxy-host:3128" for name in ("httpProxy", "httpsProxy", "ftpProxy", "allProxy")}
    settings = _dockers_settings(tmp_path / "docker", {"proxies": {"default": proxies | {"noProxy": "localhost,127.0.0.1,intranet.example.com"}}})

    with ScriptedModel([(shell, PRINT_ITS_ENVIRONMENT)]) as model:
        run = _run(tmp_path, target, model, ("--api-key-env", "TEAM_KEY"), {"DOCKER_CONFIG": str(settings)})

    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-3000:]
    logs = [log.model_dump_json() for log in eval_logs(tmp_path)]
    assert logs and "HTTP_PROXY=" in logs[0]
    assert not any("a-proxy-host" in text or "intranet" in text for text in logs)


def _dockers_settings(folder: Path, more: dict) -> Path:
    """A Docker settings folder like the developer's, with their choice of Docker and its plugins but none of their logins, and `more`."""
    own = Path(os.environ.get("DOCKER_CONFIG", Path.home() / ".docker"))
    folder.mkdir()
    for name in ("cli-plugins", "contexts"):
        if (own / name).exists():
            (folder / name).symlink_to(own / name)
    chosen = json.loads((own / "config.json").read_text()) if (own / "config.json").exists() else {}
    kept = {name: chosen[name] for name in ("currentContext", "cliPluginsExtraDirs") if name in chosen}
    (folder / "config.json").write_text(json.dumps(kept | more))
    return folder


def _run(folder, target, model, given, environ):
    environ |= {"TEAM_KEY": TEAM_KEY, "ANTHROPIC_API_KEY": None}
    how = {"capture_output": True, "encoding": "utf-8", "timeout": BUILD_AND_RUN_TIMEOUT}
    return whitney_run(folder, target, model, [said("hello")], more=given, environ=environ, **how)


def _used_only_the_teams_key(folder: Path, run, model: ScriptedModel, address: str) -> None:
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-3000:]
    assert model.keys == {TEAM_KEY}
    [report] = [path.read_text(encoding="utf-8") for path in (folder / "results").glob("*.md")]
    assert f"Inspect model (Docker bridge), key from `TEAM_KEY`, base URL `{address}`" in report
    logs = [log.model_dump_json() for log in eval_logs(folder)]
    assert logs and not any(TEAM_KEY in text for text in [run.stdout, run.stderr, report, *logs])
