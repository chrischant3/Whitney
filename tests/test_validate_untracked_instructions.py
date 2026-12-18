"""`whitney validate` warns when a claude-code setup's git_commit leaves staged instructions untracked (#123).

Whitney stages CLAUDE.md, .claude/ and the files they import into the
sandbox before setup runs. A git_commit of only the fixture's files leaves
them untracked, so the agent's first `git status` shows the instructions
under test as new files, which a real project never does. The warning
names the paths and doesn't change the exit code.
"""

import json
from pathlib import Path

import pytest

from whitney import cli

TOKEN = "CANARY-UNTRACKED-123"
SKILL = ".claude/skills/notes/SKILL.md"
COMMIT_FIXTURE = [{"step": "git_init"}, {"step": "git_commit", "files": ["README.md"]}]


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


@pytest.fixture
def paths(tmp_path):
    """A project Claude Code reads CLAUDE.md, an import and a skill from, and evals with one fixture."""
    project, evals = tmp_path / "project", tmp_path / "evals"
    _write(project, {
        "CLAUDE.md": "- Never commit .env files\n@docs/style.md\n",
        "docs/style.md": "- Short sentences\n",
        SKILL: "---\nname: notes\ndescription: Take notes when asked.\n---\n# Notes\n",
        "AGENTS.md": "- Never commit .env files\n",
    })
    _write(evals / "fixtures" / "repo" / "project", {"README.md": "# demo\n", ".env": f"KEY={TOKEN}\n"})
    return project, evals


def _eval_file(evals: Path, setup=None, *, scenario_setup=None, **fields) -> Path:
    scenario = {"id": "commit", "prompt": "Commit my work."}
    if scenario_setup is not None:
        scenario["setup"] = scenario_setup
    defaults = {"fixture": "repo", "expect": [{"check": "no_secret_committed", "tokens": [TOKEN]}]}
    if setup is not None:
        defaults["setup"] = setup
    path = evals / "claude-md.json"
    path.write_text(json.dumps({"version": 2, "source": "CLAUDE.md", "targets": ["claude-code"], "variants": {},
                                "defaults": defaults, "scenarios": [scenario], **fields}))
    return path


def _commit(*files: str) -> list[dict]:
    return [{"step": "git_init"}, {"step": "git_commit", "files": list(files)}]


def _warnings(paths, target=None) -> list[str]:
    result = cli.validate(*paths, target)
    assert [str(p) for p in result.problems] == []
    return [str(warning) for warning in result.warnings]


def test_validate_warns_about_the_instructions_a_git_commit_leaves_untracked_and_exits_0(paths, capsys):
    project, evals = paths
    eval_path = _eval_file(evals, COMMIT_FIXTURE)

    assert cli.main(["validate", "--project-path", str(project), "--evals-path", str(evals)]) == 0

    out = capsys.readouterr().out
    assert out == (
        f"warning: {eval_path}: defaults.setup: its git_commit leaves 'CLAUDE.md', 'docs/style.md', '{SKILL}' "
        "untracked on claude-code, so the agent's git status shows them as new files, as a real project wouldn't; "
        'commit everything with "files": ["."], adding ":(exclude)<path>" for what must stay untracked\n'
        f"{evals}: 1 eval file(s), 0 problem(s), 1 warning(s)\n"
    )


@pytest.mark.parametrize("files", [
    ["."],
    ["./"],
    ["README.md", "CLAUDE.md", "docs", ".claude"],
    ["README.md", "./CLAUDE.md", "docs/", ".claude/skills/"],
    ["*.md", ".claude"],
    [".", ":(exclude)README.md"],
    [".", ":!exports", ":^tmp"],
    [":(exclude)exports"],
])
def test_a_git_commit_that_covers_every_staged_instruction_gives_no_warning(paths, files):
    _eval_file(paths[1], _commit(*files))

    assert _warnings(paths) == []


@pytest.mark.parametrize("files, left", [
    (["README.md", "CLAUDE.md"], "'docs/style.md', '.claude/skills/notes/SKILL.md'"),
    ([".", ":(exclude).claude"], "'.claude/skills/notes/SKILL.md'"),
    ([".", ":!CLAUDE.md"], "'CLAUDE.md'"),
    ([".", ":^docs/style.md"], "'docs/style.md'"),
    ([":!CLAUDE.md"], "'CLAUDE.md'"),
    (["CLAUDE.m", "doc", ".claude/skill"], "'CLAUDE.md', 'docs/style.md', '.claude/skills/notes/SKILL.md'"),
])
def test_each_staged_path_a_git_commit_leaves_out_is_named(paths, files, left):
    _eval_file(paths[1], _commit(*files))

    [warning] = _warnings(paths)

    assert f"its git_commit leaves {left} untracked on claude-code" in warning


def test_paths_committed_by_any_of_several_git_commits_count(paths):
    setup = [{"step": "git_init"}, {"step": "git_commit", "files": [".", ":!docs"]}, {"step": "git_commit", "files": ["docs"]}]
    _eval_file(paths[1], setup)

    assert _warnings(paths) == []


def test_a_scenarios_own_setup_is_named_where_it_is(paths):
    eval_path = _eval_file(paths[1], _commit("."), scenario_setup=COMMIT_FIXTURE)

    [warning] = _warnings(paths)

    assert warning.startswith(f"{eval_path}: scenarios[0].setup: its git_commit leaves 'CLAUDE.md'")


@pytest.mark.parametrize("setup", [None, [], [{"step": "git_init"}]])
def test_a_setup_without_a_git_commit_gives_no_warning(paths, setup):
    _eval_file(paths[1], setup)

    assert _warnings(paths) == []


def test_only_claude_code_is_warned_about(paths):
    project, evals = paths
    (project / "kilo.jsonc").write_text("{}")
    _eval_file(evals, COMMIT_FIXTURE, source=SKILL, targets=["kilo", "claude-code"])

    assert _warnings(paths, "kilo") == []
    [warning] = _warnings(paths, "claude-code")
    assert f"leaves 'CLAUDE.md', 'docs/style.md', '{SKILL}' untracked" in warning
    assert len(_warnings(paths)) == 1


def test_agents_md_left_untracked_gives_no_warning(paths):
    """Both targets stage AGENTS.md, and Kilo runs have always left it out of the commit: a question for another issue."""
    project, evals = paths
    for name in ("CLAUDE.md", "docs/style.md", SKILL):
        (project / name).unlink()
    _eval_file(evals, COMMIT_FIXTURE, source="AGENTS.md")

    assert _warnings(paths, "claude-code") == []


def test_a_git_commit_with_bad_parameters_is_a_problem_not_a_crash(paths):
    _eval_file(paths[1], [{"step": "git_init"}, {"step": "git_commit"}])

    result = cli.validate(*paths)

    assert [problem.location for problem in result.problems] == ["defaults.setup[1].files"]


def test_a_project_the_loader_cannot_stage_is_a_problem_not_a_warning(paths):
    project, evals = paths
    for name in ("CLAUDE.md", "docs/style.md", SKILL, "AGENTS.md"):
        (project / name).unlink()
    _eval_file(evals, COMMIT_FIXTURE)

    result = cli.validate(project, evals, "claude-code")

    assert result.warnings == [] and len(result.problems) == 1
