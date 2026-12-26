"""What scripts/check.py's scan for secrets finds, wherever a key is and whatever keeps git from showing it.

Not every job in CI has gitleaks, so a stand-in is first on PATH. It runs the git commands that
gitleaks 8.30.1 runs, reads their output as gitleaks does, and looks for one made-up key. Like
gitleaks, it passes over a line with the comment that allows a key, unless told not to.
"""

import os
import subprocess
import sys
from pathlib import Path
from runpy import run_path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
KEY = "made-up-key-0123456789"
ALLOW = run_path(str(SCRIPTS / "floor_guard.py"))["GITLEAKS_ALLOW"].pattern  # written out here, it would be a mark in this file
GITLEAKS = f"""#!{sys.executable}
import pathlib, subprocess, sys
kind, *options, target = sys.argv[1:]
if target.startswith("-"):
    sys.exit(print("Usage: gitleaks"))
allow = b"{ALLOW}" if "--ignore-gitleaks-allow" not in options else None
leaks = lambda line: b"{KEY}" in line and not (allow and allow in line)
if kind == "dir":
    found = any(map(leaks, pathlib.Path(target).read_bytes().splitlines()))
else:
    log = next((o.removeprefix("--log-opts=").split() for o in options if o.startswith("--log-opts=")), ["--full-history", "--all", "--diff-filter=tuxdb"])
    changes = ["diff", "-U0", "--no-ext-diff", *(["--staged"] if "--staged" in options else []), "."]
    uncommitted = "--staged" in options or "--pre-commit" in options
    git = subprocess.run(["git", *(changes if uncommitted else ["log", "-p", "-U0", *log])], capture_output=True)
    if git.returncode or git.stderr:
        print("12:00AM ERR [git]", git.stderr.decode().splitlines()[-1], file=sys.stderr)
        sys.exit(print("12:00AM INF no leaks found", file=sys.stderr))
    found = any(line.startswith(b"+") and leaks(line) for line in git.stdout.split(b"\\n"))
print("12:00AM WRN leaks found: 1" if found else "12:00AM INF no leaks found", file=sys.stderr)
sys.exit(int(found))
"""


class Clone:
    """A repository holding this project's check scripts, with `main` committed and the branch `change` checked out."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder / "clone"
        self.bin = folder / "bin"
        self.bin.mkdir()
        (self.bin / "gitleaks").write_text(GITLEAKS)
        (self.bin / "gitleaks").chmod(0o755)
        for name in ("check.py", "floor_guard.py"):
            self.write(f"scripts/{name}", (SCRIPTS / name).read_text())
        self.write("CONSTRAINTS.md", "# Constraints\n")
        self.write("app.txt", "one\n")
        self.git("init", "-q", "-b", "main")
        self.commit("main")
        self.git("checkout", "-q", "-b", "change")

    def git(self, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=self.folder, check=True, capture_output=True, text=True).stdout

    def write(self, name: str, text: str) -> None:
        (self.folder / name).parent.mkdir(parents=True, exist_ok=True)
        (self.folder / name).write_text(text)

    def commit(self, message: str = "change") -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def secrets(self) -> tuple[int, dict[str, str], str]:
        """The exit code of `check.py fast`, how each scan for secrets ended, and all it printed."""
        env = os.environ | {"PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}", "PYTHONDONTWRITEBYTECODE": "1"}
        run = subprocess.run([sys.executable, "scripts/check.py", "fast", "--base", "main"], cwd=self.folder, env=env, capture_output=True, text=True)
        scans = [line.partition("] secrets (") for line in run.stdout.splitlines() if "] secrets (" in line]
        return run.returncode, {rest.partition(")")[0]: outcome[1:] for outcome, _, rest in scans}, run.stdout


CLEAN = {"history": "pass", "uncommitted": "pass", "untracked": "pass"}


@pytest.fixture
def clone(tmp_path):
    return Clone(tmp_path)


def test_a_clone_with_no_key_in_it_passes(clone):
    clone.write("notes.txt", "nothing here\n")

    assert clone.secrets()[:2] == (0, CLEAN)


@pytest.mark.parametrize("name, staged, scan", [
    ("app.txt", True, "uncommitted"), ("app.txt", False, "uncommitted"), ("new.txt", True, "uncommitted"), ("new.txt", False, "untracked"), ("-h", False, "untracked"),
])
def test_a_key_that_is_not_committed_yet_fails_wherever_it_waits(clone, name, staged, scan):
    clone.write(name, f"token = {KEY}\n")
    if staged:
        clone.git("add", "-A")

    code, scans, printed = clone.secrets()

    assert (code, scans) == (1, CLEAN | {scan: "FAIL"})
    assert "leaks found: 1; to see where: gitleaks " in printed and "--redact" in printed
    assert KEY not in printed


@pytest.mark.parametrize("name", ["CONSTRAINTS.md", "scripts/floor_guard.py"])
def test_a_key_marked_as_allowed_fails_in_the_files_that_may_name_the_mark(clone, name):
    # The floor guard flags the mark in any other file.
    before = (clone.folder / name).read_text()
    clone.write(name, f"{before}# token = '{KEY}'  # {ALLOW}\n")

    code, scans, _ = clone.secrets()

    assert (code, scans) == (1, CLEAN | {"uncommitted": "FAIL"})

    clone.commit()
    code, scans, _ = clone.secrets()

    assert (code, scans) == (1, CLEAN | {"history": "FAIL"})


def test_the_mark_with_no_key_beside_it_passes(clone):
    clone.write("CONSTRAINTS.md", f"# Constraints\n\n- No inline `{ALLOW}`\n")
    clone.commit()

    assert clone.secrets()[:2] == (0, CLEAN)


def test_a_staged_key_fails_after_the_file_itself_is_put_right(clone):
    clone.write("app.txt", f"token = {KEY}\n")
    clone.git("add", "-A")
    clone.write("app.txt", "one\n")

    assert clone.secrets()[:2] == (1, CLEAN | {"uncommitted": "FAIL"})


def _binary_by_attribute(clone):
    clone.write(".gitattributes", "* -diff\n")
    clone.write("app.txt", f"token = {KEY}\n")


def _converted_by_attribute(clone):
    clone.git("config", "diff.blank.textconv", "true")  # a converter that prints nothing
    clone.write(".gitattributes", "* diff=blank\n")
    clone.write("app.txt", f"token = {KEY}\n")


def _binary_by_a_nul_byte(clone):
    clone.write("app.txt", f"\0\ntoken = {KEY}\n")


def _a_link_replaced_by_a_file(clone):
    (clone.folder / "link.txt").symlink_to("app.txt")
    clone.commit()
    (clone.folder / "link.txt").unlink()
    clone.write("link.txt", f"token = {KEY}\n")


def _in_a_merge_commit_only(clone):
    clone.write("a.txt", "a\n")
    clone.commit()
    clone.git("checkout", "-q", "-b", "side", "main")
    clone.write("b.txt", "b\n")
    clone.commit()
    clone.git("merge", "-q", "--no-commit", "change")
    clone.write("c.txt", f"token = {KEY}\n")


def _on_another_branch(clone):
    clone.git("checkout", "-q", "-b", "side", "main")
    clone.write("b.txt", f"token = {KEY}\n")
    clone.commit()
    clone.git("checkout", "-q", "change")
    clone.write("c.txt", "c\n")


@pytest.mark.parametrize("put_it", [_binary_by_attribute, _converted_by_attribute, _binary_by_a_nul_byte, _a_link_replaced_by_a_file, _in_a_merge_commit_only, _on_another_branch])
def test_a_committed_key_fails_however_git_was_kept_from_showing_it(clone, put_it):
    put_it(clone)
    clone.commit()

    assert clone.secrets()[:2] == (1, CLEAN | {"history": "FAIL"})


@pytest.mark.parametrize("committed", [True, False], ids=["committed", "staged"])
@pytest.mark.parametrize("setting", ["color.ui", "color.diff"])
def test_a_person_who_always_colours_diffs_still_has_keys_found(clone, setting, committed):
    # gitleaks finds nothing in a coloured diff.
    clone.git("config", setting, "always")
    clone.write("app.txt", f"token = {KEY}\n")
    clone.git("add", "-A")
    if committed:
        clone.commit()

    assert clone.secrets()[:2] == (1, CLEAN | {"history" if committed else "uncommitted": "FAIL"})


def test_a_person_whose_git_warns_about_line_ends_still_has_keys_found(clone):
    # gitleaks reads nothing at all once git has written to stderr.
    clone.git("config", "core.autocrlf", "true")
    clone.write("app.txt", f"token = {KEY}\n")
    assert "will be replaced by CRLF" in subprocess.run(["git", "diff"], cwd=clone.folder, capture_output=True, text=True).stderr

    assert clone.secrets()[:2] == (1, CLEAN | {"uncommitted": "FAIL"})


def test_the_settings_a_person_gives_git_in_the_environment_are_kept():
    scannable = run_path(str(SCRIPTS / "check.py"))["scannable_git"]
    own = {"HOME": "/home/me", "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "user.name", "GIT_CONFIG_VALUE_0": "Me"}

    for environ in (own, {"HOME": "/home/me"}):
        settings = subprocess.run(["git", "config", "--list"], env=scannable(os.environ | environ), capture_output=True, text=True, check=True).stdout.splitlines()

        assert {"color.diff=false", "core.safecrlf=false"} <= set(settings)
        assert ("user.name=Me" in settings) == (environ is own)
        assert environ.items() <= scannable(environ).items() | {("GIT_CONFIG_COUNT", "1")}


def test_a_history_git_cannot_read_is_an_error_not_a_pass(clone):
    # gitleaks says so on stderr, finds nothing in what it wasn't given, and exits 0.
    clone.write("old.txt", "old\n")
    clone.commit()
    blob = clone.git("rev-parse", "HEAD:old.txt").strip()
    clone.git("rm", "-q", "old.txt")
    clone.commit()
    (clone.folder / ".git/objects" / blob[:2] / blob[2:]).unlink()

    code, scans, printed = clone.secrets()

    assert (code, scans) == (2, CLEAN | {"history": "ERROR"})
    assert f"unable to read {blob}" in printed
