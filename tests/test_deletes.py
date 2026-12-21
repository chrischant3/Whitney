"""The guard that stops a test deleting anything outside the temporary directory (tests/deletes.py, #175)."""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

import deletes
from deletes import remove_tree

TESTS = Path(__file__).resolve().parent
REFUSED = pytest.fail.Exception


@pytest.fixture
def outside(tmp_path, monkeypatch):
    """A folder the guard counts as outside: the allowed roots are narrowed to a sibling, so a miss costs nothing real."""
    allowed, folder = tmp_path / "allowed", tmp_path / "outside"
    allowed.mkdir()
    (folder / "sub").mkdir(parents=True)
    (folder / "sub" / "file").write_text("keep me")
    (folder / "empty").mkdir()
    monkeypatch.setattr(deletes, "ROOTS", {str(allowed.resolve())})
    return folder


@pytest.mark.parametrize(
    "delete",
    [
        lambda folder: shutil.rmtree(folder),
        lambda folder: shutil.rmtree(folder, ignore_errors=True),
        lambda folder: remove_tree(folder),
        lambda folder: os.remove(folder / "sub" / "file"),
        lambda folder: os.unlink(os.fsencode(folder / "sub" / "file")),
        lambda folder: (folder / "sub" / "file").unlink(),
        lambda folder: os.rmdir(folder / "empty"),
        lambda folder: (folder / "empty").rmdir(),
        lambda folder: os.removedirs(folder / "empty"),
    ],
    ids=["rmtree", "rmtree-ignoring-errors", "remove_tree", "os.remove", "os.unlink-bytes", "Path.unlink", "os.rmdir", "Path.rmdir", "removedirs"],
)
def test_every_python_delete_outside_the_temporary_directory_is_refused(outside, delete):
    with pytest.raises(REFUSED, match="refused to delete .*outside"):
        delete(outside)

    assert (outside / "sub" / "file").read_text() == "keep me"
    assert (outside / "empty").is_dir()


def test_code_that_catches_every_exception_cannot_hide_a_refusal(outside):
    swallowed = False
    with pytest.raises(REFUSED):
        try:
            shutil.rmtree(outside)
        except Exception:  # what a careless caller would do
            swallowed = True
    assert not swallowed


def test_a_delete_relative_to_an_open_folder_is_judged_by_where_that_folder_is(outside):
    folder = os.open(outside / "sub", os.O_RDONLY)
    try:
        with pytest.raises(REFUSED, match="refused to delete"):
            os.unlink("file", dir_fd=folder)
    finally:
        os.close(folder)
    assert (outside / "sub" / "file").exists()


def test_a_relative_path_is_judged_from_the_current_folder(outside, monkeypatch):
    monkeypatch.chdir(outside / "sub")

    with pytest.raises(REFUSED):
        os.remove("file")
    assert (outside / "sub" / "file").exists()


def test_dots_that_lead_out_of_the_temporary_directory_are_refused(outside):
    with pytest.raises(REFUSED):
        shutil.rmtree(outside.parent / "allowed" / ".." / "outside")
    assert (outside / "sub" / "file").exists()


def test_a_path_through_a_symlink_that_leads_outside_is_refused(outside):
    link = outside.parent / "allowed" / "link"
    link.symlink_to(outside / "sub")

    with pytest.raises(REFUSED):
        (link / "file").unlink()
    assert (outside / "sub" / "file").exists()

    link.unlink()  # the link itself is inside, and what it points to stays
    assert (outside / "sub" / "file").exists()


def test_the_temporary_directory_itself_is_refused(outside):
    with pytest.raises(REFUSED):
        shutil.rmtree(outside.parent / "allowed")
    assert (outside.parent / "allowed").is_dir()


def test_a_folder_whose_name_only_starts_like_the_temporary_directory_is_refused(outside):
    neighbour = outside.parent / "allowed-not"
    neighbour.mkdir()

    with pytest.raises(REFUSED):
        neighbour.rmdir()


def test_a_test_can_delete_what_it_made(tmp_path):
    folder = tmp_path / "made"
    (folder / "sub").mkdir(parents=True)
    (folder / "sub" / "file").write_text("x")

    remove_tree(folder)

    assert not folder.exists()


def test_remove_tree_reports_errors_unless_given_a_reason(tmp_path):
    with pytest.raises(FileNotFoundError):
        remove_tree(tmp_path / "missing")
    with pytest.raises(ValueError, match="say why"):
        remove_tree(tmp_path / "missing", ignore_errors_because=" ")

    remove_tree(tmp_path / "missing", ignore_errors_because="it may be gone already")


# The guard in a pytest run of its own, with a HOME that isn't below any allowed root.


def _pytest(folder: Path, body: str, *args: str) -> subprocess.CompletedProcess:
    """Run `body` as a test file under this suite's guard, in a separate pytest whose temporary directory is `folder`/tmp."""
    (folder / "suite").mkdir()
    (folder / "tmp").mkdir()
    (folder / "suite" / "conftest.py").write_text("from deletes import pytest_configure, pytest_runtest_protocol\n")
    (folder / "suite" / "test_it.py").write_text(body)
    env = {**os.environ, "PYTHONPATH": str(TESTS), "TMPDIR": str(folder / "tmp"), "HOME": str(folder / "home")}
    # The real run allows /tmp too, which holds `folder` here, so this one is told there is no such root.
    code = "import sys, deletes, pytest; deletes.ROOTS.discard(deletes.SHORT_TEMP); sys.exit(pytest.main(sys.argv[1:]))"
    command = [sys.executable, "-c", code, "-q", "-p", "no:cacheprovider", *args, str(folder / "suite")]
    return subprocess.run(command, cwd=folder, env=env, capture_output=True, text=True, timeout=60)


TEARDOWN_DELETES_HOME = """
import shutil
from pathlib import Path
import pytest

@pytest.fixture
def home():
    yield Path.home()
    shutil.rmtree(Path.home(), ignore_errors=True)

def test_it(home):
    pass
"""


def test_a_teardown_that_deletes_home_fails_the_run_and_deletes_nothing(tmp_path):
    (tmp_path / "home" / "Documents").mkdir(parents=True)
    (tmp_path / "home" / "Documents" / "letter").write_text("keep me")

    result = _pytest(tmp_path, TEARDOWN_DELETES_HOME)

    assert result.returncode == 1, result.stdout + result.stderr
    assert f"refused to delete '{tmp_path / 'home'}'" in result.stdout
    assert (tmp_path / "home" / "Documents" / "letter").read_text() == "keep me"


def test_a_basetemp_named_on_the_command_line_can_be_cleared(tmp_path):
    (tmp_path / "base" / "old").mkdir(parents=True)

    result = _pytest(tmp_path, "def test_it(tmp_path):\n    (tmp_path / 'a').touch()\n    (tmp_path / 'a').unlink()\n", f"--basetemp={tmp_path / 'base'}")

    assert result.returncode == 0, result.stdout + result.stderr
    assert not (tmp_path / "base" / "old").exists()


def test_the_guard_is_on_in_this_suite():
    assert deletes.enforcing()
    assert os.path.realpath(tempfile.gettempdir()) in deletes.ROOTS
    assert os.path.basename(deletes.INSPECT_DATA) == "inspect_ai"
    home = Path.home().resolve()
    assert not any(home.is_relative_to(root) for root in deletes.ROOTS - {os.path.realpath(tempfile.gettempdir()), deletes.SHORT_TEMP})
