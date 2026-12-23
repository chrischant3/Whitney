"""Run scripts/install-eval-skills.sh in temporary folders and check what it links (#198).

The script is copied into a stand-in checkout, because it clones beside the checkout it runs from. HOME and
both skills folders are temporary, and the clone URL names a local repository, so no test reaches the real
home folder or the network.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = "scripts/install-eval-skills.sh"
SKILLS_INSTALLER = REPO / "tests" / "data" / "skills-install-local.sh"
FROM_CLONE = ["eval-skill", "eval-driven-development", "rules-audit"]
FOUR = sorted([*FROM_CLONE, "write-evals"])


def make_skill(folder: Path) -> None:
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(f"---\nname: {folder.name}\n---\n", encoding="utf-8")


def git(folder: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True)


def commit_all(folder: Path) -> None:
    git(folder, "init", "-q")
    git(folder, "add", ".")
    git(folder, "commit", "-qm", "Initial")


def fill_clone(folder: Path) -> None:
    """A stand-in for a Skills clone: the three skills, one the script must not link, and its own installer."""
    for name in [*FROM_CLONE, "verifier"]:
        make_skill(folder / name)
    (folder / "scripts").mkdir()
    shutil.copy(SKILLS_INSTALLER, folder / "scripts" / "install-local.sh")


class Machine:
    """A stand-in Whitney checkout, Skills clone, home folder and skills folders, all temporary."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.checkout = root / "work" / "Whitney"
        (self.checkout / "scripts").mkdir(parents=True)
        shutil.copy(REPO / SCRIPT, self.checkout / SCRIPT)
        make_skill(self.checkout / ".claude" / "skills" / "write-evals")
        make_skill(self.checkout / ".claude" / "skills" / "release")
        self.clone = root / "my skills" / "Skills"
        fill_clone(self.clone)
        self.beside = root / "work" / "Skills"  # where the script offers to clone
        self.claude = root / "claude-skills"
        self.agents = root / "agents-skills"
        self.home = root / "home"
        self.home.mkdir()

    def _run(self, script: Path, args: tuple, answer: str, cwd: Path | None, extra: dict[str, str]):
        env = {
            **os.environ,
            "HOME": str(self.home),
            "CLAUDE_SKILLS_DIR": str(self.claude),
            "AGENTS_SKILLS_DIR": str(self.agents),
            "CLAUDE_AGENTS_DIR": str(self.root / "claude-agents"),
            "SKILLS_REPO_URL": str(self.root / "no-such-repository"),
            **extra,
        }
        command = ["sh", str(script), *map(str, args)]
        return subprocess.run(command, input=answer, env=env, cwd=cwd or self.root, capture_output=True, text=True)

    def install(self, *args, answer: str = "", cwd: Path | None = None, checkout: Path | None = None, **extra: str):
        return self._run((checkout or self.checkout) / SCRIPT, args, answer, cwd, extra)

    def run_skills_installer(self):
        """The Skills repository's own installer, which links every skill in the clone."""
        result = self._run(self.clone / "scripts" / "install-local.sh", (), "", None, {})
        assert result.returncode == 0, result.stderr
        return result

    def expected(self, clone: Path | None = None) -> dict[str, str]:
        links = {name: str((clone or self.clone) / name) for name in FROM_CLONE}
        return {**links, "write-evals": str(self.checkout / ".claude" / "skills" / "write-evals")}

    def nothing_linked(self) -> bool:
        return not any(folder.exists() and names_in(folder) for folder in (self.claude, self.agents))


@pytest.fixture
def machine(tmp_path) -> Machine:
    return Machine(tmp_path)


def links_in(folder: Path) -> dict[str, str]:
    return {p.name: os.readlink(p) for p in folder.iterdir() if p.is_symlink()}


def names_in(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


# Criterion 1: the four skills, in both folders, and no others


def test_a_fresh_install_links_the_four_skills_and_nothing_else(machine):
    result = machine.install(machine.clone)

    assert result.returncode == 0, result.stderr
    for folder in (machine.claude, machine.agents):
        assert names_in(folder) == FOUR
        assert links_in(folder) == machine.expected()
        assert all((folder / name / "SKILL.md").is_file() for name in FOUR)
    assert result.stdout.count("installed  ") == 8
    assert result.stderr == ""


def test_without_overrides_the_links_go_under_the_home_folder(machine):
    result = machine.install(machine.clone, CLAUDE_SKILLS_DIR="", AGENTS_SKILLS_DIR="")

    assert result.returncode == 0, result.stderr
    assert names_in(machine.home / ".claude" / "skills") == FOUR
    assert names_in(machine.home / ".agents" / "skills") == FOUR


def test_a_relative_path_makes_absolute_links(machine):
    machine.install("../../my skills/Skills", cwd=machine.checkout)

    assert links_in(machine.claude) == machine.expected()


@pytest.mark.parametrize("how", ["same path", "a link to the other"])
def test_one_folder_for_both_destinations_is_linked_once(machine, how):
    if how == "same path":
        machine.agents = machine.claude
    else:
        machine.claude.mkdir()
        machine.agents.symlink_to(machine.claude)

    result = machine.install(machine.clone)

    assert result.returncode == 0, result.stderr
    assert names_in(machine.claude) == FOUR
    assert result.stdout.count("installed  ") == 4
    assert "Other agents use the same folder; skipped." in result.stdout


@pytest.mark.parametrize("args", [["no-such-folder"], [""], ["one", "two"]])
def test_a_wrong_path_links_nothing_and_shows_the_usage(machine, args):
    result = machine.install(*args)

    assert result.returncode == 2
    assert "Usage:" in result.stderr
    assert machine.nothing_linked()


# Criterion 2: no path given


@pytest.fixture
def remote(machine) -> str:
    folder = machine.root / "remote"
    fill_clone(folder)
    commit_all(folder)
    return str(folder)


def test_with_no_path_it_clones_beside_the_checkout_after_yes(machine, remote):
    result = machine.install(answer="y\n", SKILLS_REPO_URL=remote)

    assert result.returncode == 0, result.stderr
    assert f"Clone {remote} to {machine.beside}? [y/N]" in result.stdout
    assert (machine.beside / ".git").is_dir()
    assert links_in(machine.claude) == machine.expected(machine.beside)


@pytest.mark.parametrize("answer", ["n\n", "", "\n", "yes please\n"])
def test_with_no_path_and_no_yes_nothing_is_cloned_or_linked(machine, remote, answer):
    result = machine.install(answer=answer, SKILLS_REPO_URL=remote)

    assert result.returncode == 1
    assert "Nothing was cloned or linked" in result.stderr
    assert not machine.beside.exists()
    assert machine.nothing_linked()


def test_the_default_clone_url_is_the_skills_repository(machine):
    result = machine.install(answer="n\n", SKILLS_REPO_URL="")

    assert f"Clone https://github.com/chrischant3/Skills to {machine.beside}? [y/N]" in result.stdout


def test_a_clone_already_beside_the_checkout_is_used_without_asking(machine, remote):
    fill_clone(machine.beside)
    commit_all(machine.beside)

    result = machine.install(SKILLS_REPO_URL=remote)

    assert result.returncode == 0, result.stderr
    assert f"Using the clone already at {machine.beside}" in result.stdout
    assert "[y/N]" not in result.stdout
    assert links_in(machine.claude) == machine.expected(machine.beside)


@pytest.mark.parametrize("contents", [["notes.txt"], []])
def test_another_folder_where_the_clone_would_go_is_left_alone(machine, remote, contents):
    machine.beside.mkdir()
    for name in contents:
        (machine.beside / name).write_text("mine", encoding="utf-8")

    result = machine.install(answer="y\n", SKILLS_REPO_URL=remote)

    assert result.returncode == 1
    assert f"{machine.beside} exists but isn't a Skills clone" in result.stderr
    assert names_in(machine.beside) == contents
    assert machine.nothing_linked()


def test_a_clone_that_fails_links_nothing(machine):
    result = machine.install(answer="y\n")

    assert result.returncode != 0
    assert "no-such-repository" in result.stderr
    assert machine.nothing_linked()


# Criterion 3: a second run


def test_a_second_run_reports_every_link_as_unchanged(machine):
    machine.install(machine.clone)

    result = machine.install(machine.clone)

    assert result.returncode == 0, result.stderr
    assert result.stdout.count("unchanged  ") == 8
    assert "installed" not in result.stdout
    assert links_in(machine.claude) == machine.expected()


# Criterion 4: links that point elsewhere, and real files and folders


@pytest.fixture
def old_link(machine) -> str:
    old = machine.root / "old-clone" / "rules-audit"
    make_skill(old)
    machine.claude.mkdir()
    (machine.claude / "rules-audit").symlink_to(old)
    return str(old)


def test_a_link_pointing_elsewhere_is_repointed_after_yes(machine, old_link):
    result = machine.install(machine.clone, answer="y\n")

    assert f"rules-audit points to {old_link}" in result.stdout
    assert "repointed  rules-audit" in result.stdout
    assert links_in(machine.claude) == machine.expected()


@pytest.mark.parametrize("answer", ["n\n", ""])
def test_a_link_pointing_elsewhere_is_kept_without_a_yes(machine, old_link, answer):
    result = machine.install(machine.clone, answer=answer)

    assert "conflict   rules-audit" in result.stderr
    assert links_in(machine.claude) == {**machine.expected(), "rules-audit": old_link}


def test_a_copied_write_evals_folder_is_left_alone_and_reported(machine):
    mine = machine.claude / "write-evals"
    make_skill(mine)
    (mine / "SKILL.md").write_text("my copy", encoding="utf-8")

    result = machine.install(machine.clone, answer="y\n" * 10)

    assert not mine.is_symlink()
    assert (mine / "SKILL.md").read_text(encoding="utf-8") == "my copy"
    assert names_in(mine) == ["SKILL.md"]
    assert "conflict   write-evals (a real file or folder, left untouched" in result.stderr
    assert sorted(links_in(machine.claude)) == sorted(FROM_CLONE)
    assert links_in(machine.agents) == machine.expected()


# Criterion 5: a skill missing from the clone


def test_a_missing_skill_is_named_and_the_others_are_linked(machine):
    (machine.clone / "eval-skill" / "SKILL.md").unlink()

    result = machine.install(machine.clone)

    assert result.returncode == 1
    assert "missing    eval-skill" in result.stderr
    for folder in (machine.claude, machine.agents):
        assert names_in(folder) == ["eval-driven-development", "rules-audit", "write-evals"]


# Sharing the folders with the Skills repository's own installer


def test_the_skills_installer_run_second_keeps_every_link(machine):
    machine.install(machine.clone)

    theirs = machine.run_skills_installer()

    assert links_in(machine.claude) == {**machine.expected(), "verifier": str(machine.clone / "verifier")}
    assert theirs.stdout.count("unchanged  ") == 6
    assert "[y/N]" not in theirs.stdout
    assert "removed" not in theirs.stdout


def test_the_skills_installer_run_first_and_again_keeps_every_link(machine):
    machine.run_skills_installer()
    manifest = machine.claude / ".skills-install-links"
    before = manifest.read_text(encoding="utf-8")

    ours = machine.install(machine.clone)
    after = manifest.read_text(encoding="utf-8")
    theirs = machine.run_skills_installer()

    assert after == before
    assert ours.stdout.count("unchanged  ") == 6
    assert ours.stdout.count("installed  write-evals") == 2
    assert "[y/N]" not in ours.stdout + theirs.stdout
    assert "removed" not in theirs.stdout
    assert links_in(machine.claude) == {**machine.expected(), "verifier": str(machine.clone / "verifier")}


def test_a_link_that_reaches_the_same_skill_by_another_path_is_unchanged(machine):
    shortcut = machine.root / "shortcut"
    shortcut.symlink_to(machine.clone)
    machine.install(shortcut)

    result = machine.install(machine.clone)

    assert result.stdout.count("unchanged  ") == 8
    assert "[y/N]" not in result.stdout


# Links into a git worktree, which break when the worktree is removed


def test_running_from_a_worktree_warns_that_its_link_will_break(machine):
    commit_all(machine.checkout)
    worktree = machine.root / "work" / "Whitney-issue-1"
    git(machine.checkout, "worktree", "add", "-q", str(worktree))

    result = machine.install(machine.clone, checkout=worktree)

    assert result.returncode == 0, result.stderr
    assert f"warning: {worktree} is a git worktree" in result.stderr


def test_an_ordinary_checkout_gets_no_worktree_warning(machine):
    commit_all(machine.checkout)

    assert "worktree" not in machine.install(machine.clone).stderr


def test_the_guides_steps_for_building_a_project_leave_a_linked_skill_whole(tmp_path):
    """This script installs skills as links. The guide copies a skill, then deletes evals/ and tests/ from the copy."""
    real, work = tmp_path / "clone" / "my-skill", tmp_path / "work"
    make_skill(real)
    for folder in ("evals", "tests"):
        (real / folder).mkdir()
        (real / folder / "kept.txt").write_text("kept", encoding="utf-8")
    work.mkdir()
    (work / "my-skill").symlink_to(real)
    guide = (REPO / "docs" / "evaluating-skills.md").read_text(encoding="utf-8")
    [steps] = [block.split("```")[0] for block in guide.split("```bash\n") if block.startswith("rm -rf .whitney/project\n")]

    subprocess.run(["sh", "-euc", steps], cwd=work, check=True)

    assert (real / "evals" / "kept.txt").exists() and (real / "tests" / "kept.txt").exists()
    assert sorted(p.name for p in (work / ".whitney/project/.claude/skills/my-skill").iterdir()) == ["SKILL.md"]
