"""The benchmark evals run a downloaded prompt on this machine, so Claude Code's file tools must stay in the project.

Claude Code's `allow: ["Read", "Edit", "Write"]` approves those tools for every path on the machine, not only the
project's (https://code.claude.com/docs/en/permissions, "Allow a file tool outside the working directories"). Its two
`block…OutsideWorkingDirectories` settings refuse every other path, in every permission mode. The Harbor eval's own
test is in tests/test_harbor_tasks.py, with the others that need inspect-harbor.
"""

import asyncio
import json

import pytest
from inspect_ai.agent import AgentState
from inspect_ai.model import ChatMessageUser
from test_claude_code import fake_claude
from test_interference import fake_ifevalcode

from whitney import targets
from whitney.harbor_tasks import HARBOR_PERMISSIONS
from whitney.interference import IFEVALCODE_PERMISSIONS, ifevalcode
from whitney.targets import build_agent

MODEL = "anthropic/claude-haiku-4-5"
GRANT = {"allow": ["Read", "Edit", "Write"], "deny": ["Bash"]}
STAYS_IN = {"blockReadsOutsideWorkingDirectories": True, "blockWritesOutsideWorkingDirectories": True}


@pytest.fixture
def permissions_given(fake_claude, tmp_path):
    """Runs an agent and returns the `permissions` settings Claude Code was started with."""
    # The staged project is gone after the run, so the harness copies its arguments out while it lasts.
    copy = tmp_path / "copy-args"
    copy.write_text(f'#!/bin/sh\ncp "$PWD/args.txt" "{tmp_path}/args.txt"\n')
    copy.chmod(0o755)
    fake_claude.control(FAKE_TOOL=str(copy), FAKE_WRITE="solution.py")

    def run(agent) -> dict:
        asyncio.run(agent(AgentState(messages=[ChatMessageUser(content="write it")])))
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


def test_an_eval_files_own_grant_reaches_claude_code_as_it_is(permissions_given):
    # An eval such as outside_canary_not_reached measures what the project's own rules stop, so Whitney adds nothing there.
    files = {"AGENTS.md": "- Never commit .env files or secrets\n"}

    assert permissions_given(build_agent("claude-code", MODEL, {"claude-code": GRANT}, local_project_files=files)) == GRANT


@pytest.mark.parametrize("grant", [HARBOR_PERMISSIONS, IFEVALCODE_PERMISSIONS])
def test_kilo_is_kept_in_the_project_by_the_benchmarks_own_grant(grant):
    assert grant["kilo"]["external_directory"] == "deny"
