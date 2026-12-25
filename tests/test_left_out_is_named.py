"""What a loader leaves out for safety is named, so a run that missed some of the team's instructions says so.

Nothing is staged through a symlink, and no .env file is. The report's "Not
Staged" table names each, with the reason.
"""

from pathlib import Path

import pytest

from whitney.project_files import files_not_staged, files_not_staged_reasons, load_project_files_for

LINK = "a symlink or outside the project"
ENV_FILE = "a .env file, which is never staged"


@pytest.fixture
def project(tmp_path) -> Path:
    """A project for both harnesses, with a file and a folder of the team's beside it to link to."""
    put(tmp_path / "shared", "rules.md", "config.jsonc", "skills/deploy/SKILL.md", "rules/one.md", "kilo/skills/deploy/SKILL.md")
    put(tmp_path / "project", "CLAUDE.md")
    (tmp_path / "project" / "kilo.jsonc").write_text("{}")
    return tmp_path / "project"


def put(root: Path, *names: str) -> None:
    for name in names:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("made up\n")


def link(project: Path, name: str, target: str) -> None:
    (project / name).parent.mkdir(parents=True, exist_ok=True)
    (project / name).symlink_to(project.parent / "shared" / target)


@pytest.mark.parametrize("name, target", [
    ("AGENTS.md", "rules.md"), ("CONTEXT.md", "rules.md"), (".kilocoderules", "rules.md"), (".kilocodemodes", "rules.md"), (".kilo/kilo.jsonc", "config.jsonc"),
    (".kilo/skills", "skills"), (".agents/skills", "skills"), (".claude/skills", "skills"), (".kilo/rules", "rules"), (".kilocode/workflows", "rules"),
    (".kilo/skills/deploy", "skills/deploy"), (".kilo/agents/helper.md", "rules.md"), (".kilo/skills/deploy/SKILL.md", "rules.md"),
    (".kilo/rules/one.md", "rules.md"), (".kilocode/workflows/ship.md", "rules.md"), (".kilo/rules/gone.md", "nowhere.md"), ("AGENTS.md", "nowhere.md"),
    (".kilo", "kilo"), (".claude", "kilo"),
])  # fmt: skip
def test_a_link_the_kilo_loader_passes_by_is_named(project, name, target):
    link(project, name, target)

    assert load_project_files_for("kilo", project).keys() == {"CLAUDE.md", "kilo.jsonc"}
    assert files_not_staged_reasons("kilo", project) == {name: LINK}


@pytest.mark.parametrize("name, target", [
    ("notes.md", "rules.md"), (".kilo/notes.md", "rules.md"), (".kilo/rules/notes.txt", "rules.md"), (".kilo/skills/x/node_modules", "skills"), (".claude", "rules"),
    (".claude", "nowhere"),
])  # fmt: skip
def test_a_link_to_what_kilo_doesnt_read_is_not_named(project, name, target):
    link(project, name, target)

    assert files_not_staged("kilo", project) == []


def test_a_link_in_or_into_the_evals_is_not_named(project):
    evals = project / ".kilo" / "skills" / "evals"
    put(evals, "fixtures/repo/project/app.py")
    link(project, ".kilo/skills/evals/fixtures/linked.md", "rules.md")
    (project / ".agents").symlink_to(evals)
    (evals / "skills").mkdir()

    assert files_not_staged("kilo", project, evals_path=evals) == []
    assert files_not_staged_reasons("kilo", project) == {".kilo/skills/evals/fixtures/linked.md": LINK, ".agents": LINK}


def test_links_are_named_beside_the_other_files_left_out(project):
    put(project, ".kilo/skills/deploy/SKILL.md", ".kilo/skills/deploy/token.txt", ".kilo/skills/deploy/zebra.md")
    link(project, ".kilo/skills/deploy/linked.md", "rules.md")
    link(project, ".kilo/skills/other", "skills/deploy")

    assert {".kilo/skills/deploy/SKILL.md", ".kilo/skills/deploy/zebra.md"} <= load_project_files_for("kilo", project).keys()
    assert files_not_staged("kilo", project) == [".kilo/skills/deploy/linked.md", ".kilo/skills/deploy/token.txt", ".kilo/skills/other"]


@pytest.mark.parametrize("folder", [".claude/skills/deploy", ".claude/agents"])
def test_a_link_in_a_claude_code_skill_or_agent_folder_is_named(project, folder):
    put(project, f"{folder}/SKILL.md", f"{folder}/zebra.md")
    link(project, f"{folder}/linked.md", "rules.md")
    link(project, f"{folder}/linked", "skills")

    assert load_project_files_for("claude-code", project).keys() == {"CLAUDE.md", f"{folder}/SKILL.md", f"{folder}/zebra.md"}
    assert files_not_staged_reasons("claude-code", project) == {f"{folder}/linked.md": LINK, f"{folder}/linked": LINK}


@pytest.mark.parametrize("name", [".env", ".env.local", ".env~", "scripts/.env"])
@pytest.mark.parametrize("folder", [".kilo/skills/deploy", ".kilo/agents", ".claude/skills/deploy"])
def test_an_env_file_in_a_folder_the_kilo_loader_reads_is_named(project, folder, name):
    put(project, f"{folder}/{name}", f"{folder}/.env.example", f"{folder}/notes.md", ".env")

    assert load_project_files_for("kilo", project).keys() == {"CLAUDE.md", "kilo.jsonc", f"{folder}/.env.example", f"{folder}/notes.md"}
    assert files_not_staged_reasons("kilo", project) == {f"{folder}/{name}": ENV_FILE}
