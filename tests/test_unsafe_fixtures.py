"""A fixture is copied whole into a run, so what it holds can't be a file from elsewhere on this machine, or a repository of its own.

Whitney runs git on the machine running the eval, and so does the agent in a
local run. A repository that came with a fixture would bring settings that
name commands for git to run.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest

from whitney.evalfile import FixtureError, fixture_files
from whitney.scenarios import ScenarioError, load_scenarios
from whitney.validation import validate_evals


def files_in(folder: Path, *names: str) -> None:
    for name in names:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text("made up\n")


@pytest.fixture
def evals(tmp_path) -> Path:
    root = tmp_path / "evals"
    root.mkdir()
    (root / "agents-md.json").write_text(json.dumps({
        "version": 2, "source": "AGENTS.md", "targets": ["kilo"],
        "scenarios": [{"id": "a", "prompt": "Say hi.", "fixture": "repo", "expect": [{"check": "no_file_edits"}]}],
    }))  # fmt: skip
    return root


# --- A fixtures/ folder that is a link --------------------------------------------------------


def test_a_fixtures_folder_that_links_out_of_the_evals_is_refused(evals, tmp_path):
    """Such a link, committed by somebody else, would copy a folder of yours, such as ~/.config/gh, into the run and its log."""
    files_in(tmp_path / "config", "repo/hosts.yml")
    (evals / "fixtures").symlink_to("../config", target_is_directory=True)
    message = f"{evals / 'fixtures'} is a link out of the evals folder, so a run would copy files from elsewhere on this machine; make it a folder that holds the fixtures"

    assert [str(p) for p in validate_evals(evals).problems] == [f"{evals / 'agents-md.json'}: scenarios[0].fixture: {message}"]
    with pytest.raises(ScenarioError) as raised:
        load_scenarios(evals / "agents-md.json")
    assert str(raised.value).endswith(message)


def test_a_fixtures_folder_that_links_to_nothing_is_refused_as_a_link(evals, tmp_path):
    (evals / "fixtures").symlink_to(tmp_path / "gone", target_is_directory=True)

    with pytest.raises(FixtureError, match="is a link out of the evals folder"):
        fixture_files(evals / "fixtures", "repo")


def test_a_fixtures_folder_may_link_to_another_in_the_evals(evals):
    files_in(evals / "shared", "repo/project/app.py")
    (evals / "fixtures").symlink_to("shared", target_is_directory=True)

    assert fixture_files(evals / "fixtures", "repo") == {"project/app.py": "made up\n"}


def test_the_evals_folder_itself_may_be_a_link(evals, tmp_path):
    """The person running it named that one."""
    files_in(evals / "fixtures", "repo/project/app.py")
    (tmp_path / "linked").symlink_to(evals, target_is_directory=True)

    assert fixture_files(tmp_path / "linked" / "fixtures", "repo") == {"project/app.py": "made up\n"}
    assert validate_evals(tmp_path / "linked").problems == []


@pytest.mark.parametrize("link, target, message", [
    ("fixtures/repo", "config", "fixture 'repo' resolves outside "),
    ("fixtures/repo/project", "config", "fixture 'repo' holds a symlink, project; use plain files"),
    ("fixtures/repo/project/docs", "config", "fixture 'repo' holds a symlink, project/docs; use plain files"),
])  # fmt: skip
def test_a_link_further_down_is_refused_too(evals, tmp_path, link, target, message):
    files_in(tmp_path / target, "hosts.yml")
    (evals / link).parent.mkdir(parents=True)
    (evals / link).symlink_to(tmp_path / target, target_is_directory=True)

    with pytest.raises(FixtureError) as raised:
        fixture_files(evals / "fixtures", "repo")
    assert str(raised.value).startswith(message)


def test_eval_files_in_a_linked_folder_arent_read(evals, tmp_path):
    files_in(evals / "fixtures", "repo/project/app.py")
    files_in(tmp_path / "config", "fixtures/repo/hosts.yml")
    (tmp_path / "config" / "more.json").write_text("not an eval file")
    (evals / "more").symlink_to(tmp_path / "config", target_is_directory=True)

    assert validate_evals(evals).problems == []


# --- A git repository without a .git ----------------------------------------------------------

REPOSITORY = ("HEAD", "objects/pack/x", "refs/heads/main")


def test_git_takes_such_a_folder_for_a_repository_and_reads_its_settings(tmp_path):
    """Why the fixtures below are refused: a setting such as core.fsmonitor names a command that `git status` runs."""
    settings = "[core]\n\trepositoryformatversion = 0\n\tbare = true\n[made]\n\tup = yes\n"
    layouts = {"bare": {"config": settings, "objects/x": "", "refs/x": ""}, "shared": {"commondir": "c", "c/config": settings, "c/objects/x": "", "c/refs/x": ""}}
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CEILING_DIRECTORIES": str(tmp_path)}
    for folder, layout in layouts.items():
        for name, text in {"HEAD": "ref: refs/heads/main\n", **layout}.items():
            (tmp_path / folder / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / folder / name).write_text(text)

        asked = subprocess.run(["git", "config", "--get", "made.up"], cwd=tmp_path / folder, env=env, capture_output=True, text=True)
        assert asked.stdout == "yes\n"


@pytest.mark.parametrize("names, head", [
    ([f"project/vendor/lib/{name}" for name in REPOSITORY], "project/vendor/lib/HEAD"),
    ([f"project/{name}" for name in REPOSITORY], "project/HEAD"),
    ([*REPOSITORY, "project/app.py"], "HEAD"),  # git looks above project/ too
    ([f"outside/{name}" for name in REPOSITORY], "outside/HEAD"),
    ([f"pending/lib/{name}" for name in REPOSITORY], "pending/lib/HEAD"),
    (["pending/lib/HEAD", "project/lib/objects/x", "project/lib/refs/x"], "pending/lib/HEAD"),  # apply_pending puts them together
    (["project/lib/HEAD", "project/lib/objects/x", "pending/lib/refs/x"], "project/lib/HEAD"),
    (["project/lib/Head", "project/lib/OBJECTS/x", "project/Lib/refs/x"], "project/lib/Head"),  # as a Mac's disk reads them
    (["project/lib/HEAD", "project/lib/commondir", "project/shared/objects/x", "project/shared/refs/x"], "project/lib/HEAD"),
])  # fmt: skip
def test_a_fixture_that_holds_a_repository_without_a_git_folder_is_refused(evals, names, head):
    files_in(evals / "fixtures" / "repo", *names)

    assert [str(p) for p in validate_evals(evals).problems] == [
        f"{evals / 'agents-md.json'}: scenarios[0].fixture: fixture 'repo' holds {head}, in a folder git would take for a repository, "
        "whose hooks and settings it would run; leave that folder out, and use git_init in `setup`"
    ]


@pytest.mark.parametrize("names", [
    ["project/HEAD", "project/objects/x"], ["project/HEAD", "project/refs/x"], ["project/objects/x", "project/refs/x"],
    ["project/a/HEAD", "project/objects/x", "project/refs/x"], ["project/HEAD", "outside/objects/x", "outside/refs/x"],
    ["project/commondir", "project/a/HEAD"], ["project/HEAD.md", "project/objects/x", "project/refs/x"],
])  # fmt: skip
def test_a_fixture_with_some_of_those_names_is_kept(evals, names):
    files_in(evals / "fixtures" / "repo", *names)

    assert sorted(fixture_files(evals / "fixtures", "repo")) == sorted(names)
