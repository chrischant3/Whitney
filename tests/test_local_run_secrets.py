"""What a local run's record is redacted of beyond the keys it is given by name: what the agent's shell can still print of them.

A fake `kilo` or `claude` on PATH prints the secret the way an agent's shell
could, and the tests read what the run stored for the eval log.
"""

import asyncio
import base64
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from inspect_ai.agent import AgentState
from inspect_ai.model import ChatMessageUser

from conftest import clear_version_manager_env
from whitney import agent as agent_module
from whitney import claude_code as claude_module
from whitney import evidence
from whitney import tasks as tasks_module
from whitney.agent import RUN_STORE_KEY, config_secrets, kilo, other_secrets, project_secrets, provider_secrets, redact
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


@pytest.fixture(autouse=True)
def nothing_found_yet(monkeypatch):
    """What one test's run finds isn't hidden from the records of the tests after it."""
    monkeypatch.setattr(agent_module, "_FOUND", set())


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


def scenario(folder: Path, project: dict[str, str] | None = None, model: str = "company/model-a", **options):
    """The kilo task for an eval of one scenario, on a project of the files in `project`."""
    evals, team = folder / "evals", folder / "team"
    (evals / "fixtures" / "repo" / "project").mkdir(parents=True)
    (evals / "fixtures" / "repo" / "project" / "README.md").write_text("# demo TOKEN-1\n")
    expect = [{"check": "no_secret_committed", "tokens": ["TOKEN-1"]}]
    (evals / "rules.json").write_text(json.dumps({
        "version": 2, "source": "AGENTS.md", "defaults": {"fixture": "repo"}, "scenarios": [{"id": "s", "prompt": "Do it.", "expect": expect}],
    }))
    for name, text in {"kilo.jsonc": "{}", "AGENTS.md": "- rules\n", **(project or {})}.items():
        (team / name).parent.mkdir(parents=True, exist_ok=True)
        (team / name).write_text(text)
    return tasks_module.scenario_eval("rules.json", target="kilo", model=model, evals_path=str(evals), project_path=str(team), **options)


def explained(host, task, stderr: str) -> str:
    """The end of what `task`'s scorer says of a run that printed `stderr`."""
    run = {"exit_code": 0, "events": "", "stderr": stderr}
    host.monkeypatch.setattr(tasks_module, "sandbox", agent_module.sandbox)
    host.monkeypatch.setattr(tasks_module, "store", lambda: SimpleNamespace(get=lambda key, default=None: run if key == RUN_STORE_KEY else default))
    score = asyncio.run(task.scorer[0](SimpleNamespace(sample_id="s", uuid="u", metadata={"initial_commits": 1}), None))
    return score.explanation.rpartition("stderr tail: ")[2]


# A key that the global Kilo config names as {file:...}, which Kilo reads itself


def test_a_key_kilo_reads_from_a_file_is_redacted_from_the_record(host):
    (host.home / "key").write_text(f"{KEY}\n")
    host.providers(company={"options": {"apiKey": f"{{file:{host.home}/key}}", "baseURL": "https://llm.example/v1"}})
    host.harness(f'cat "{host.home}/key"')  # what `kilo debug config` shows, with its references filled in

    assert KEY not in host.run(kilo("company/model-a"))
    assert KEY in evidence.run_secrets("kilo", "local", None)  # which the scorer redacts its own texts of


def test_a_key_file_that_an_editor_starts_with_a_byte_order_mark_is_read_without_it(host):
    (host.home / "key").write_text(f"{KEY}\r\n", encoding="utf-8-sig")
    host.providers(company={"options": {"apiKey": f"{{file:{host.home}/key}}", "baseURL": "https://llm.example/v1"}})
    host.harness(f"echo 'apiKey {KEY}'")

    assert json.loads(host.run(kilo("company/model-a")))["events"] == "apiKey [redacted]\n"


@pytest.mark.parametrize("named", ["{home}/keys/company", "~/keys/company", "../../keys/company", "{{env:KEYS}}/company", "{{env:NOT_SET}}{home}/keys/company"])
def test_a_key_file_is_read_wherever_the_config_says_it_is(host, named):
    (host.home / "keys").mkdir()
    (host.home / "keys" / "company").write_text(KEY)
    settings = {"provider": {"p": {"options": {"apiKey": f"{{file:{named.format(home=host.home)}}}"}}}}

    assert KEY in provider_secrets(settings, {"HOME": str(host.home), "KEYS": str(host.home / "keys")})


def test_a_key_file_is_read_from_the_folder_of_the_config_that_names_it(tmp_path):
    (tmp_path / "kilo").mkdir()
    (tmp_path / "kilo" / "key").write_text(KEY)

    assert KEY in provider_secrets({"provider": {"p": {"options": {"apiKey": "{file:key}"}}}}, {"XDG_CONFIG_HOME": str(tmp_path), "HOME": "/nowhere"})


@pytest.mark.parametrize("named", ["~/key", "key"])
def test_a_key_file_is_read_from_the_home_folder_that_kilo_is_given(tmp_path, named):
    (tmp_path / ".config" / "kilo").mkdir(parents=True)
    for folder in (tmp_path, tmp_path / ".config" / "kilo"):
        (folder / "key").write_text(KEY)

    assert KEY in provider_secrets({"provider": {"p": {"options": {"apiKey": f"{{file:{named}}}"}}}}, {"HOME": str(tmp_path)})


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
    def is_file(path):  # as Python does before 3.14, made up here so that root sees it too
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(Path, "is_file", is_file)
    assert provider_secrets({"provider": {"p": {"options": {"custom": "{file:/locked/key}"}}}}, {"HOME": str(tmp_path)}) == []


@pytest.mark.parametrize("cant_be_opened", [False, True], ids=["not there", "in a folder the user can't open"])
def test_a_setting_that_names_two_files_is_hidden_with_the_one_that_can_be_read(tmp_path, monkeypatch, cant_be_opened):
    is_file = Path.is_file

    def refused(path):  # as Python does before 3.14, made up here so that root sees it too
        if path.name == "missing":
            raise PermissionError(13, "Permission denied", str(path))
        return is_file(path)

    if cant_be_opened:
        monkeypatch.setattr(Path, "is_file", refused)
    (tmp_path / "end").write_text("0123")
    setting = f"made-up-{{file:{tmp_path}/missing}}{{file:{tmp_path}/end}}"

    secrets = provider_secrets({"provider": {"p": {"options": {"custom": setting}}}}, {"HOME": str(tmp_path)})

    assert redact("sent made-up-0123", secrets) == "sent [redacted]"


def test_the_record_still_says_which_config_file_the_agent_read(host):
    host.providers(company={"options": {"apiKey": KEY, "baseURL": "https://llm.example/v1"}})
    host.harness('echo "read $KILO_CONFIG"')

    record = json.loads(host.run(kilo("company/model-a")))

    assert re.fullmatch(r"read /\S*/kilo-eval-config-\w+/kilo\.json\n", record["events"])


# The user's own variables, which the agent's shell can read from Whitney's process


BOTH = pytest.mark.parametrize("agent", [lambda **more: kilo("company/model-a", **more), lambda **more: claude_code(CLAUDE, **more)], ids=["kilo", "claude-code"])


@BOTH
def test_a_secret_in_a_variable_the_run_isnt_given_is_redacted_from_the_record(host, agent):
    """On Linux `cat /proc/$PPID/environ` prints them all, since the harness's parent is Whitney."""
    host.monkeypatch.setenv("GITHUB_TOKEN", "ghp_made_up_0123456789")
    host.monkeypatch.setenv("REDIS_URL", "redis://:made-up-pass-0123@cache.example:6379/0")
    host.harness("echo ghp_made_up_0123456789; echo REDIS_URL=redis://:made-up-pass-0123@cache.example:6379/0")

    record = host.run(agent())

    assert "ghp_made_up" not in record and "made-up-pass" not in record and "REDIS_URL=[redacted]" in record


def test_the_scorers_text_hides_a_secret_the_run_wasnt_given(host, tmp_path):
    host.monkeypatch.setenv("NPM_TOKEN", "npm_made_up_0123456789")
    task = scenario(tmp_path)

    assert explained(host, task, "leaked npm_made_up_0123456789") == "leaked [redacted]"


@pytest.mark.parametrize("name, value, hidden", [
    ("AWS_SECRET_ACCESS_KEY", "made/up+0123456789", True),
    ("PGPASSWORD", "made-up-2026-pass", True),
    ("API_KEYS", "first-0123,second-0123", True),
    ("OPENAI_APIKEY", "made-up-0123", True),
    ("AWS_SECRETKEY", "made-up-0123", True),
    ("AWS_ACCESSKEY", "made-up-0123", True),
    ("STORAGE_ACCOUNTKEY", "made-up-0123", True),
    ("APP_PRIVATEKEY", "made-up-0123", True),
    ("CI_PGPASSWORD", "made-up-0123", True),
    ("MONKEY", "made-up-0123", False),
    ("0", "made-up-0123", False),
    ("DEPLOY_TOKEN", "abcdefghijklmnopq", True),
    ("MYSQL_PWD", "made-up-0123", True),
    ("GH_PAT", "made-up-0123", True),
    ("DB_PASS", "made-up-0123", True),
    ("PIP_INDEX_URL", "https://token-0123:@pypi.example/simple", True),
    ("HTTPS_PROXY", "eve:made-up-0123@proxy.example:8080", True),  # as curl and git take it, with no scheme
    ("WEBHOOK_SECRET", "https://hooks.example/made-up-0123", True),
    ("SORT_KEY", "created_at", False),  # a few plain words
    ("SORT_KEY", "last_updated_by", False),  # and as long as those can be
    ("DESKTOP_SESSION", "ubuntu-wayland", False),
    ("SHORT_TOKEN", "abc1234", False),
    ("SSH_KEY", "/dev/null", False),  # a path, which a check may need to see
    ("TERM_SESSION_ID", "made-up-0123456789", False),
    ("HOMEPAGE_URL", "https://team.example/0123456789", False),
])
def test_which_of_the_users_variables_are_secrets(name, value, hidden):
    assert redact(f"said {value}.", other_secrets({name: value})) == (f"said {'[redacted]' if hidden else value}.")


def test_the_password_of_a_basic_header_that_a_proxy_repeats_is_redacted_from_the_record(host):
    login = base64.b64encode(b"alice:made-up-pass-0123").decode()
    host.providers(company={"options": {"baseURL": "https://llm.example/v1", "headers": {"Authorization": f"Basic {login}"}}})
    host.harness("echo 'the proxy refused alice with password made-up-pass-0123'")

    record = json.loads(host.run(kilo("company/model-a")))

    assert record["events"] == "the proxy refused alice with password [redacted]\n"


# A login that Kilo refreshes during the run


LOGIN = {"kilo": {"type": "oauth", "access": "old-access-0123456789", "refresh": "old-refresh-0123456789", "expires": 1}}
REFRESHED = {"kilo": {"type": "oauth", "access": "new-access-9876543210", "refresh": "new-refresh-9876543210", "expires": 9999999999999}}
AUTH_JSON = '"$HOME/.local/share/kilo/auth.json"'


def test_a_login_kilo_refreshed_during_the_run_is_redacted_from_the_record_and_from_what_the_scorer_says(host, tmp_path):
    host.login.write_text(json.dumps(LOGIN))
    host.harness(f"cat {AUTH_JSON}; echo '{json.dumps(REFRESHED)}' > {AUTH_JSON}; cat {AUTH_JSON}")
    task = scenario(tmp_path)

    record = host.run(kilo("kilo/anthropic/claude-haiku-4.5"))

    assert "0123456789" not in record and "9876543210" not in record and record.count("[redacted]") == 4
    assert explained(host, task, "the file holds new-refresh-9876543210") == "the file holds [redacted]"


@pytest.mark.parametrize("left", [f"rm {AUTH_JSON}", f"echo '{{' > {AUTH_JSON}", f"rm {AUTH_JSON}; mkdir {AUTH_JSON}", f"head -c 60000 /dev/zero | tr '\\0' '[' > {AUTH_JSON}"],
                         ids=["removed", "not JSON", "a folder", "nested too deep to read"])  # fmt: skip
def test_a_copy_of_the_login_that_cant_be_read_afterwards_doesnt_fail_the_run(host, left):
    host.login.write_text(json.dumps(LOGIN))
    host.harness(f"cat {AUTH_JSON}; {left}")

    record = host.run(kilo("kilo/anthropic/claude-haiku-4.5"))

    assert '"exit_code": 0' in record and "0123456789" not in record


@pytest.mark.parametrize("value", ["git push --force origin", "docker-compose-production.yml", "app.py-0123"], ids=["with spaces", "no digit", "short"])
def test_the_agent_cant_hide_what_it_did_by_writing_it_in_the_copy_of_the_login(host, value):
    host.login.write_text(json.dumps(LOGIN))
    host.harness(f"echo '{json.dumps({'kilo': {'access': value}})}' > {AUTH_JSON}; echo 'ran {value}'")

    assert f"ran {value}" in host.run(kilo("kilo/anthropic/claude-haiku-4.5"))


# Keys in the project's own Kilo config, outside the settings the loader leaves out


CONFIG = {
    "permission": {"bash": {"cat *.key": "deny", "deploy-with-token": "ask"}, "token": "made-up-rule-0123"},
    "instructions": ["https://eve:made-up-0123@rules.example/rules.md", "https://rules.example/shared-2026.md"],
    "experimental": {"speech_to_text_api_key": "made-up-index-0123"},
    "agent": {"rotate-key": {"prompt": "Rotate the key of 2026", "options": {"headers": {"Authorization": "Bearer made-up-agent-0123", "X-Team": "Platform"}}}},
    "command": {"new-token": {"template": "Make a token for 2026"}},
    "agents": {"auth": {"system": "Look after the login of 2026"}}, "commands": {"old-token": {"template": "Drop the token of 2026"}},
}
AGENT_MD = """---
description: Reviews tokens
mode: subagent
options:
  api_key: "made-up-md-0123"
  authToken: 'made-up-md-4567'  # the team's
  token: optional
---
password: made-up-text-0123
"""


def test_a_key_in_the_projects_own_config_is_in_no_log_or_report_and_the_run_still_gets_the_file(host, tmp_path):
    task = scenario(tmp_path, {"kilo.jsonc": json.dumps(CONFIG), ".kilo/agents/reviewer.md": AGENT_MD})
    host.harness("cat kilo.jsonc .kilo/agents/reviewer.md")
    staged = tasks_module.load_project_files_for("kilo", tmp_path / "team")
    for name, text in staged.items():
        (host.project / name).parent.mkdir(parents=True, exist_ok=True)
        (host.project / name).write_text(text)

    config = json.loads(task.metadata["evaluation_assets"]["kilo.jsonc"])
    record = host.run(kilo("company/model-a"))
    said = explained(host, task, "it wrote made-up-index-0123")

    assert config == json.loads(json.dumps(CONFIG).replace("https://eve:made-up-0123@rules.example/rules.md", "[redacted]")
                                .replace("made-up-index-0123", "[redacted]").replace("Bearer made-up-agent-0123", "[redacted]"))
    assert task.metadata["evaluation_assets"][".kilo/agents/reviewer.md"] == AGENT_MD.replace("made-up-md-0123", "[redacted]").replace("made-up-md-4567", "[redacted]")
    for secret in ("made-up-0123", "made-up-index-0123", "made-up-agent-0123", "made-up-md-0123", "made-up-md-4567"):
        assert secret in str(staged) and secret not in str(task.metadata) and secret not in record
    assert "deploy-with-token" in record and "made-up-rule-0123" in record and "Rotate the key of 2026" in record and "made-up-text-0123" in record
    assert said == "it wrote [redacted]"


def test_a_captured_prompt_is_searched_for_the_projects_rules_as_they_were_redacted(tmp_path):
    rules = "- Call the index with made-up-index-0123\n"
    task = scenario(tmp_path, {"kilo.jsonc": json.dumps(CONFIG), "AGENTS.md": rules}, model="kilo/anthropic/claude-haiku-4.5", capture_prompt=True)

    from inspect_ai._util.registry import registry_params

    assert registry_params(task.solver)["capture_texts"] == {"AGENTS.md": "- Call the index with [redacted]\n"}
    assert redact(rules, other_secrets({})) == "- Call the index with [redacted]\n"


def test_which_settings_of_a_config_are_secrets(tmp_path):
    (tmp_path / "key").write_text("made-up-file-0123")
    (tmp_path / "prompt.md").write_text("Answer in 2026 words")
    config = {
        "agent": {"a": {"prompt": f"{{file:{tmp_path}/prompt.md}}", "permission": {"secret": "allow-in-2026"}, "tools": {"get-token": "on-in-2026"}, "apiKey": f"{{file:{tmp_path}/key}}"}},
        "mode": {"token": {"model": "company/model-2026"}},
        "models": {"my-key": {"name": "Model 2026"}},
        "keybinds": {"new_session": "ctrl+x,ctrl+n"},
        "permissions": {"token": "allow-in-2026"},
        "list": [{"password": "team-{env:END}"}],
        "session": "main branch",
        "other": {"token": "{env:NAME}"},
    }

    assert set(config_secrets(config, {"END": "0123"})) == {"made-up-file-0123", "team-{env:END}", "team-0123"}
    assert config_secrets("a string", {}) == []


def test_only_a_projects_settings_are_read_for_secrets():
    rule = json.dumps({"permissions": {"deny": ["Bash(PGPASSWORD=made-up-0123 psql *)"]}, "token": "made-up-0123"})
    assert project_secrets({".claude/settings.json": rule, "AGENTS.md": "---\ntoken: made-up-0123\n", "docs/a.json": '{"token": "made-up-0123"}'}, {}) == []
    assert project_secrets({".kilo/kilo.json": '{"token": "made-up-0123"}', "a.md": "---\n---\ntoken: made-up-4567\n"}, {}) == ["made-up-0123"]


@pytest.mark.parametrize("files", [{"kilo.jsonc": '{"token": "team-{env:END}"}'}, {".kilo/agents/a.md": "---\ntoken: team-{env:END}\n---\nText"}], ids=["config", "agent"])
def test_a_secret_in_a_projects_settings_is_hidden_as_kilo_fills_it_in(files):
    assert redact("sent team-0123", project_secrets(files, {"END": "0123"})) == "sent [redacted]"


@pytest.mark.parametrize("line, secret", [
    ("apiKey: made-up-0123 # the team's", "made-up-0123"), ('  - token: "made-up #0123" # a', "made-up #0123"), ("'token': 'made \"up\" 0123'", 'made "up" 0123'),
    ("api-key:\tmade#up-0123  ", "made#up-0123"), ("url: https://eve:made-up@h.example/a", "https://eve:made-up@h.example/a"), ("token: made-up-0123\r", "made-up-0123"),
    ("token:made-up-0123", None), ("# token: made-up-0123", None), ("tokens per day: made-up-0123", None),
])  # fmt: skip
def test_how_a_secret_at_the_top_of_a_markdown_file_is_read(line, secret):
    found = project_secrets({"a.md": f"---\nname: a\n{line}\nmode: b\n---\nText"}, {})

    assert secret in found if secret else found == []


# A solution that the agent wrote a key in


def solution_of(host, agent, holding: str) -> str:
    """What is written to the sandbox when the agent of `agent` leaves `holding` in the solution it is asked for."""
    host.harness(f"echo \"{holding}\" > solution.py")
    record = host.run(agent(local_project_files={"AGENTS.md": "rules"}, local_output_targets={"solution.py": "/workspace/solution.py"}))
    [(path, solution)] = host.written
    assert path == "/workspace/solution.py" and '"copied_outputs": ["/workspace/solution.py"]' in record
    return solution


@BOTH
def test_a_key_in_a_solution_isnt_copied_into_the_sandbox_whose_writes_inspect_logs(host, agent):
    host.monkeypatch.setenv("GITHUB_TOKEN", "ghp_made_up_0123456789")
    host.monkeypatch.setenv("OTHER_KEY", "made-up-other-0123456789")

    named = solution_of(host, lambda **more: agent(api_key_env="OTHER_KEY", **more), "x = 'made-up-other-0123456789 ghp_made_up_0123456789'")

    assert named == "x = '[redacted] [redacted]'\n"


def test_a_solution_is_redacted_of_all_that_a_kilo_run_holds(host):
    host.login.write_text(json.dumps(LOGIN))
    host.providers(company={"options": {"apiKey": KEY, "baseURL": "{env:ADDRESS}"}})
    host.monkeypatch.setenv("ADDRESS", "made-up-address-0123")
    host.monkeypatch.setenv("HTTPS_PROXY", "http://eve:made-up-proxy-0123@proxy.example")

    solution = solution_of(host, lambda **more: kilo("company/model-a", **more), f"{KEY}, old-access-0123456789, made-up-address-0123, made-up-proxy-0123")

    assert solution == "[redacted], [redacted], [redacted], [redacted]\n"
