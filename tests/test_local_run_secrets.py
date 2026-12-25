"""What a local run's record is redacted of beyond the keys it is given by name: what the agent's shell can still print of them.

A fake `kilo` or `claude` on PATH prints the secret the way an agent's shell
could, and the tests read what the run stored for the eval log.
"""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from inspect_ai.agent import AgentState
from inspect_ai.model import ChatMessageUser

from conftest import clear_version_manager_env
from whitney import agent as agent_module
from whitney import claude_code as claude_module
from whitney import evidence
from whitney.agent import RUN_STORE_KEY, kilo, provider_secrets, redact
from whitney.claude_code import claude_code

KEY = "sk-made-up-key-0123456789"
CLAUDE = "anthropic/claude-haiku-4-5"


class Host:
    """A user's HOME, a project, and fake harnesses that run `script`; `stored` is what a run records."""

    def __init__(self, folder: Path, monkeypatch) -> None:
        self.home, self.project, self.bin = folder / "user-home", folder / "work" / "project", folder / "bin"
        self.config, self.login = self.home / ".config" / "kilo" / "kilo.json", self.home / ".local" / "share" / "kilo" / "auth.json"
        for path in (self.project, self.bin, self.config.parent, self.login.parent):
            path.mkdir(parents=True)
        self.monkeypatch, self.stored, self.written = monkeypatch, {}, []

    def harness(self, script: str) -> None:
        for name in ("kilo", "claude"):
            (self.bin / name).write_text(f"#!/bin/sh\n{script}\n")
            (self.bin / name).chmod(0o755)

    def providers(self, **settings) -> None:
        self.config.write_text(json.dumps({"provider": settings}))

    def run(self, agent) -> str:
        """Runs the agent once and returns its record as text."""
        asyncio.run(agent(AgentState(messages=[ChatMessageUser(content="go")])))
        return json.dumps(self.stored[RUN_STORE_KEY])


@pytest.fixture
def host(tmp_path, monkeypatch, private_temp):
    host = Host(tmp_path, monkeypatch)
    monkeypatch.setenv("HOME", str(host.home))
    monkeypatch.setenv("PATH", f"{host.bin}:/usr/bin:/bin")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "made-up-claude-key-0123456789")
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        monkeypatch.delenv(name, raising=False)
    clear_version_manager_env(monkeypatch)

    async def exec(command, **kwargs):
        return SimpleNamespace(stdout=f"{host.project}\n", returncode=0, stderr="")

    async def write_file(path, content):
        host.written.append((path, content))

    for module in (agent_module, claude_module):
        monkeypatch.setattr(module, "sandbox", lambda: SimpleNamespace(exec=exec, write_file=write_file))
        monkeypatch.setattr(module, "store", lambda: SimpleNamespace(set=host.stored.__setitem__))
    return host


# A key that the global Kilo config names as {file:...}, which Kilo reads itself


def test_a_key_kilo_reads_from_a_file_is_redacted_from_the_record(host):
    (host.home / "key").write_text(f"{KEY}\n")
    host.providers(company={"options": {"apiKey": f"{{file:{host.home}/key}}", "baseURL": "https://llm.example/v1"}})
    host.harness(f'cat "{host.home}/key"')  # what `kilo debug config` shows, with its references filled in

    assert KEY not in host.run(kilo("company/model-a"))
    assert KEY in evidence.run_secrets("kilo", "local", None)  # which the scorer redacts its own texts of


@pytest.mark.parametrize("named", ["{home}/keys/company", "~/keys/company", "../../keys/company", "{{env:KEYS}}/company"])
def test_a_key_file_is_read_wherever_the_config_says_it_is(host, named):
    (host.home / "keys").mkdir()
    (host.home / "keys" / "company").write_text(KEY)
    settings = {"provider": {"p": {"options": {"apiKey": f"{{file:{named.format(home=host.home)}}}"}}}}

    assert KEY in provider_secrets(settings, {"HOME": str(host.home), "KEYS": str(host.home / "keys")})


def test_a_key_file_is_read_from_the_folder_of_the_config_that_names_it(tmp_path):
    (tmp_path / "kilo").mkdir()
    (tmp_path / "kilo" / "key").write_text(KEY)

    assert KEY in provider_secrets({"provider": {"p": {"options": {"apiKey": "{file:key}"}}}}, {"XDG_CONFIG_HOME": str(tmp_path), "HOME": "/nowhere"})


def test_a_key_file_inside_a_longer_setting_hides_the_file_and_the_whole(tmp_path):
    (tmp_path / "end").write_text("made-up-end-0123\n")
    (tmp_path / "team").write_text("team-7\n")
    header = f"Key {{file:{tmp_path}/team}}:{{file:{tmp_path}/end}}"
    secrets = provider_secrets({"provider": {"p": {"options": {"headers": {"X-Any": header}}}}}, {"HOME": str(tmp_path)})

    assert redact("sent team-7:made-up-end-0123, or made-up-end-0123 for team-7", secrets) == "sent [redacted], or [redacted] for team-7"


def test_a_login_in_an_address_from_a_file_is_a_secret_and_an_address_or_plain_words_from_one_are_not(tmp_path):
    for name, text in {"login": "https://eve:pw@llm.example/v1", "address": "https://llm.example/v1", "team": "Data Platform"}.items():
        (tmp_path / name).write_text(text)

    def secrets(name: str) -> list[str]:
        return provider_secrets({"provider": {"p": {"options": {"baseURL": f"{{file:{tmp_path}/{name}}}"}}}}, {"HOME": str(tmp_path)})

    assert redact("at https://eve:pw@llm.example/v1", secrets("login")) == "at [redacted]"
    assert redact("Data Platform at https://llm.example/v1", secrets("address") + secrets("team")) == "Data Platform at https://llm.example/v1"


def test_a_key_file_that_cant_be_read_adds_nothing_and_a_long_one_is_read_in_part(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_module, "MAX_KEY_FILE_BYTES", 10)
    (tmp_path / "long").write_text("0123456789-the-rest")
    (tmp_path / "bytes").write_bytes(b"\xff\xfe-0123")

    def secrets(name: str) -> list[str]:
        settings = {"provider": {"p": {"options": {"custom": f"{{file:{tmp_path}/{name}}}"}}}}
        return provider_secrets(settings, {"HOME": str(tmp_path)})

    assert secrets("missing") == secrets("") == secrets("x\0y") == []  # "" is the folder itself
    assert set(secrets("long")) == {"0123456789"} and set(secrets("bytes")) == {"��-0123"}


def test_a_key_file_in_a_folder_the_user_cant_open_adds_nothing(tmp_path, monkeypatch):
    def is_file(path):  # as Python 3.11 and 3.12 do, even for root
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(Path, "is_file", is_file)
    assert provider_secrets({"provider": {"p": {"options": {"custom": "{file:/locked/key}"}}}}, {"HOME": str(tmp_path)}) == []
