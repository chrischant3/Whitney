"""The Claude Code PostToolUse hook that runs `scripts/check.py fast` after an edit (#117).

Each test pipes the JSON Claude Code sends a PostToolUse hook into the script, in a small
project whose `scripts/check.py` is a stand-in that records that it ran and passes or fails
as the test says. The real `check.py fast` is shown failing on a suppression comment in the PR.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
HOOK = REPO / ".claude" / "hooks" / "check-after-edit.sh"

FAKE_CHECK = """\
import pathlib, sys
root = pathlib.Path(__file__).resolve().parents[1]
(root / "check-ran").write_text(" ".join(sys.argv[1:]))
if (root / "check-fails").exists():
    print("[FAIL] floor guard: [silenced-checker] src/app.py:1")
    print("checks: blocked")
    sys.exit(1)
print("checks: pass")
"""


@pytest.fixture
def project(tmp_path):
    """A git repository with a committed stand-in check.py, as the session's project folder."""
    root = tmp_path / "project"
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "check.py").write_text(FAKE_CHECK)
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "scripts/check.py")
    git(root, "commit", "-q", "-m", "stand-in check")
    return root.resolve()


def git(folder: Path, *args: str) -> None:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", *identity, *args], cwd=folder, check=True, capture_output=True)


def run_hook(project: Path, file_path: str, tool: str = "Edit", cwd: Path | None = None):
    """Run the hook as Claude Code does after `tool` changed `file_path`, which by then exists."""
    written = Path(cwd or project, file_path)
    written.parent.mkdir(parents=True, exist_ok=True)
    written.write_text("b")
    tool_input = {"file_path": file_path, "old_string": "a", "new_string": "b"} if tool == "Edit" else {"file_path": file_path, "content": "b"}
    event = {
        "session_id": "abc123",
        "transcript_path": "/tmp/transcript.jsonl",
        "cwd": str(cwd or project),
        "permission_mode": "default",
        "hook_event_name": "PostToolUse",
        "tool_name": tool,
        "tool_input": tool_input,
        "tool_response": {"filePath": file_path, "success": True},
    }
    env = os.environ | {"CLAUDE_PROJECT_DIR": str(project)}
    return subprocess.run([str(HOOK)], input=json.dumps(event), capture_output=True, text=True, env=env, cwd=cwd or project)


@pytest.mark.parametrize("name", ["src/app.py", "evals/agents-md.json", "ci.yml", "ci.yaml", "docs/notes.md"])
@pytest.mark.parametrize("tool", ["Edit", "Write"])
def test_a_clean_edit_of_a_checked_file_runs_check_fast_and_says_nothing(project, name, tool):
    result = run_hook(project, str(project / name), tool)

    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert (project / "check-ran").read_text() == "fast"


def test_a_failing_check_reports_its_output_to_claude_on_stderr(project):
    (project / "check-fails").touch()

    result = run_hook(project, str(project / "src" / "app.py"))

    assert result.returncode == 2
    assert "[silenced-checker] src/app.py:1" in result.stderr
    assert "checks: blocked" in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize("name", ["notes.txt", ".claude/hooks/gate.sh", "Makefile", "data.py.bak"])
def test_another_file_type_is_not_checked(project, name):
    (project / "check-fails").touch()

    result = run_hook(project, str(project / name))

    assert (result.returncode, result.stderr) == (0, "")
    assert not (project / "check-ran").exists()


def test_a_file_outside_the_project_is_not_checked(project, tmp_path):
    (project / "check-fails").touch()
    (tmp_path / "scratch").mkdir()

    result = run_hook(project, str(tmp_path / "scratch" / "commit-message.md"), "Write")

    assert (result.returncode, result.stderr) == (0, "")
    assert not (project / "check-ran").exists()


def test_a_sibling_folder_whose_name_starts_with_the_projects_is_outside_it(project, tmp_path):
    sibling = tmp_path / "project-issue-117"
    sibling.mkdir()

    result = run_hook(project, str(sibling / "app.py"))

    assert result.returncode == 0
    assert not (project / "check-ran").exists()


def test_a_file_in_another_repository_is_not_checked(project, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q")

    result = run_hook(project, str(other / "app.py"))

    assert (result.returncode, result.stderr) == (0, "")
    assert not (project / "check-ran").exists()


def test_nothing_is_checked_when_the_project_is_not_a_git_repository(tmp_path):
    plain = (tmp_path / "plain").resolve()
    (plain / "scripts").mkdir(parents=True)
    (plain / "scripts" / "check.py").write_text(FAKE_CHECK)
    (plain / "check-fails").touch()

    result = run_hook(plain, str(plain / "app.py"))

    assert (result.returncode, result.stderr) == (0, "")
    assert not (plain / "check-ran").exists()


@pytest.mark.parametrize("where", ["sibling", "nested"])
def test_an_edit_in_a_worktree_of_the_project_runs_that_worktrees_check(project, tmp_path, where):
    # Agents edit in worktrees beside the project (../Whitney-issue-<n>) or in it (.claude/worktrees/),
    # while CLAUDE_PROJECT_DIR stays the folder the session started in. The diff to judge is the worktree's.
    worktree = tmp_path / "project-issue-1" if where == "sibling" else project / ".claude" / "worktrees" / "one"
    git(project, "worktree", "add", "-q", "-b", f"issue-{where}", str(worktree))
    (worktree / "check-fails").touch()

    result = run_hook(project, str(worktree / "src" / "app.py"))

    assert result.returncode == 2
    assert (worktree / "check-ran").read_text() == "fast"
    assert not (project / "check-ran").exists()


def test_a_relative_path_is_read_against_the_sessions_folder(project):
    (project / "src").mkdir()
    (project / "check-fails").touch()

    result = run_hook(project, "app.py", cwd=project / "src")

    assert result.returncode == 2
    assert (project / "check-ran").read_text() == "fast"


def test_a_path_through_a_symlink_to_the_project_is_inside_it(project, tmp_path):
    link = tmp_path / "link"
    link.symlink_to(project)

    result = run_hook(project, str(link / "app.py"))

    assert result.returncode == 0
    assert (project / "check-ran").exists()


def test_an_event_without_a_file_path_is_left_alone(project):
    env = os.environ | {"CLAUDE_PROJECT_DIR": str(project)}
    event = {"hook_event_name": "PostToolUse", "tool_name": "Edit", "cwd": str(project), "tool_input": {}}

    result = subprocess.run([str(HOOK)], input=json.dumps(event), capture_output=True, text=True, env=env)

    assert (result.returncode, result.stderr) == (0, "")
    assert not (project / "check-ran").exists()


def test_the_projects_own_python_runs_the_check_when_it_has_one(project):
    # check.py's tools (gitleaks aside) live in the project's venv, so the hook must not use whatever python3 is first on PATH.
    venv_bin = project / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    (venv_bin / "python").write_text('#!/bin/sh\necho "venv python ran $*"\nexit 1\n')
    (venv_bin / "python").chmod(0o755)

    result = run_hook(project, str(project / "app.py"))

    assert result.returncode == 2
    assert "venv python ran scripts/check.py fast" in result.stderr


def test_settings_run_the_hook_after_edit_and_write():
    settings = json.loads((REPO / ".claude" / "settings.json").read_text())

    post = settings["hooks"]["PostToolUse"]
    commands = [h["command"] for entry in post if entry["matcher"] == "Edit|Write" for h in entry["hooks"]]
    assert commands == ['"$CLAUDE_PROJECT_DIR"/.claude/hooks/check-after-edit.sh']


def test_settings_ask_before_editing_the_rules_files():
    # Only the presence of the rules is testable here; that Claude Code prompts on them rests on its
    # permissions docs. A worktree beside the project (../Whitney-issue-<n>) is outside every rule.
    settings = json.loads((REPO / ".claude" / "settings.json").read_text())

    assert {
        "Edit(/CONSTRAINTS.md)",
        "Edit(/AGENTS.md)",
        "Edit(/.claude/worktrees/*/CONSTRAINTS.md)",
        "Edit(/.claude/worktrees/*/AGENTS.md)",
    } <= set(settings["permissions"]["ask"])


KEYS = ["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "GH_TOKEN", "GITHUB_TOKEN", "KILO_API_KEY", "OPENAI_API_KEY"]


def test_the_check_gets_none_of_the_sessions_keys(project, monkeypatch):
    # It is the worktree's own code, which can be a branch someone else wrote.
    for name in KEYS:
        monkeypatch.setenv(name, "made-up-key-0123456789")
    monkeypatch.setenv("KEPT_FOR_THE_CHECK", "yes")
    (project / "scripts" / "check.py").write_text(
        "import os, pathlib\npathlib.Path('seen').write_text(' '.join(sorted(k for k, v in os.environ.items() if 'made-up-key' in v or k.startswith('KEPT'))))\n"
    )

    result = run_hook(project, str(project / "app.py"))

    assert (result.returncode, result.stderr) == (0, "")
    assert (project / "seen").read_text() == "KEPT_FOR_THE_CHECK"
