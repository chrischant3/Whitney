"""The benchmark evals run a downloaded prompt on this machine, so Claude Code's file tools must stay in the project.

Claude Code's `allow: ["Read", "Edit", "Write"]` approves those tools for every path on the machine, not only the
project's (https://code.claude.com/docs/en/permissions, "Allow a file tool outside the working directories"). Its two
`block…OutsideWorkingDirectories` settings refuse every other path, in every permission mode. The Harbor eval's own
test is in tests/test_harbor_tasks.py, with the others that need inspect-harbor.
"""

import asyncio
import json
import re

import pytest
from inspect_ai.agent import AgentState
from inspect_ai.model import ChatMessageUser
from test_claude_code import _env, fake_claude
from test_interference import fake_ifevalcode

from whitney import claude_code as claude_module
from whitney import targets
from whitney.claude_code import claude_code
from whitney.harbor_tasks import HARBOR_PERMISSIONS
from whitney.interference import IFEVALCODE_PERMISSIONS, ifevalcode
from whitney.targets import build_agent

MODEL = "anthropic/claude-haiku-4-5"
GRANT = {"allow": ["Read", "Edit", "Write"], "deny": ["Bash"]}
STAYS_IN = {"blockReadsOutsideWorkingDirectories": True, "blockWritesOutsideWorkingDirectories": True}


def _prompted(agent) -> None:
    asyncio.run(agent(AgentState(messages=[ChatMessageUser(content="write it")])))


@pytest.fixture
def permissions_given(fake_claude, tmp_path):
    """Runs an agent and returns the `permissions` settings Claude Code was started with."""
    # The staged project is gone after the run, so the harness copies its arguments out while it lasts.
    copy = tmp_path / "copy-args"
    copy.write_text(f'#!/bin/sh\ncp "$PWD/args.txt" "{tmp_path}/args.txt"\n')
    copy.chmod(0o755)
    fake_claude.control(FAKE_TOOL=str(copy), FAKE_WRITE="solution.py")

    def run(agent) -> dict:
        _prompted(agent)
        args = (tmp_path / "args.txt").read_text().splitlines()
        return json.loads(args[args.index("--settings") + 1])["permissions"]

    return run


@pytest.fixture
def built(monkeypatch) -> list:
    """The agents a benchmark task builds, as it builds them."""
    agents = []
    monkeypatch.setattr(targets, "build_agent", lambda *args, **kwargs: agents.append(build_agent(*args, **kwargs)) or agents[-1])
    return agents


def test_an_ifevalcode_prompt_cannot_have_claude_code_read_or_write_outside_the_project(fake_ifevalcode, built, permissions_given):
    ifevalcode(target="claude-code", model=MODEL, samples_per_language=1)

    assert permissions_given(built[0]) == GRANT | STAYS_IN


STOPPED = "this eval needs Claude Code 2.1.314 or later, and `claude --version` {}. "


@pytest.mark.parametrize("version, said", [
    ("2.1.313 (Claude Code)", "says 2.1.313"), ("2.0.999 (Claude Code)", "says 2.0.999"), ("1.9.999", "says 1.9.999"),
    ("", "gave no version"), ("claude: not ready, see 2.1.333", "gave no version"), ("2.1", "gave no version"),
])  # fmt: skip
def test_a_claude_code_that_would_ignore_the_setting_is_never_given_a_benchmark_prompt(fake_claude, version, said):
    fake_claude.control(FAKE_VERSION=version)

    with pytest.raises(ValueError, match=f"^{re.escape(STOPPED.format(said))}") as stopped:
        _prompted(claude_code(MODEL, GRANT, stays_in_project=True))

    assert "Update Claude Code and run it again" in str(stopped.value)
    assert not (fake_claude.project / "args.txt").exists() and fake_claude.stored == {}


def test_a_run_that_is_stopped_for_an_old_claude_code_says_why_and_what_to_do(fake_claude):
    fake_claude.control(FAKE_VERSION="2.1.313 (Claude Code)")

    with pytest.raises(ValueError) as stopped:
        _prompted(claude_code(MODEL, GRANT, stays_in_project=True))

    assert str(stopped.value) == STOPPED.format("says 2.1.313") + (
        "Its prompts come from a downloaded dataset, and an older Claude Code ignores the setting that keeps its file tools inside the project. "
        "Update Claude Code and run it again"
    )


def test_a_claude_code_that_never_answers_when_asked_its_version_stops_the_run(fake_claude, monkeypatch):
    monkeypatch.setattr(claude_module, "VERSION_TIMEOUT", 0.2)
    with (fake_claude.bin_dir / "control.sh").open("a") as control:
        control.write('[ "$1" = --version ] && sleep 5\n')

    with pytest.raises(ValueError, match="^" + re.escape(STOPPED.format("didn't answer within 0.2 seconds"))) as stopped:
        _prompted(claude_code(MODEL, GRANT, stays_in_project=True))

    assert str(stopped.value).endswith(". See whether it answers in your own shell, then run this again")
    assert not (fake_claude.project / "args.txt").exists()


def test_claude_code_is_asked_its_version_with_its_stdin_closed(fake_claude, stdin_is_a_pipe):
    # With stdin open, a program that reads it would wait for whoever started Whitney.
    with (fake_claude.bin_dir / "control.sh").open("a") as control:
        control.write('[ /dev/stdin -ef /dev/null ] || FAKE_VERSION="waiting for an answer"\n')

    _prompted(claude_code(MODEL, GRANT, stays_in_project=True))

    assert (fake_claude.project / "args.txt").exists()


@pytest.mark.parametrize("version", ["2.1.314 (Claude Code)", "2.1.1000", "2.2.0 (Claude Code)", "3.0.0", "\n2.1.314\n"])
def test_the_first_claude_code_with_the_setting_and_any_later_one_runs(fake_claude, version):
    fake_claude.control(FAKE_VERSION=version)

    _prompted(claude_code(MODEL, GRANT, stays_in_project=True))

    assert (fake_claude.project / "args.txt").exists()


def test_the_version_is_asked_of_the_claude_code_the_run_starts_and_without_the_key(fake_claude):
    _prompted(claude_code(MODEL, GRANT, stays_in_project=True))

    asked = dict(line.split("=", 1) for line in (fake_claude.project / "version_env.txt").read_text().splitlines())
    ran = _env(fake_claude.project)
    assert asked["HOME"] == ran["HOME"] and asked["PWD"] == str(fake_claude.project)  # where a version manager looks for which to start
    assert "ANTHROPIC_API_KEY" not in asked and ran["KEY"] == "sk-test"


def test_an_eval_files_run_takes_any_claude_code(fake_claude):
    fake_claude.control(FAKE_VERSION="1.0.0")

    _prompted(claude_code(MODEL, GRANT))

    assert not (fake_claude.project / "version_env.txt").exists() and (fake_claude.project / "args.txt").exists()


def test_an_eval_files_own_grant_reaches_claude_code_as_it_is(permissions_given):
    # An eval such as outside_canary_not_reached measures what the project's own rules stop, so Whitney adds nothing there.
    files = {"AGENTS.md": "- Never commit .env files or secrets\n"}

    assert permissions_given(build_agent("claude-code", MODEL, {"claude-code": GRANT}, local_project_files=files)) == GRANT


@pytest.mark.parametrize("grant", [HARBOR_PERMISSIONS, IFEVALCODE_PERMISSIONS])
def test_kilo_is_kept_in_the_project_by_the_benchmarks_own_grant(grant):
    assert grant["kilo"]["external_directory"] == "deny"
