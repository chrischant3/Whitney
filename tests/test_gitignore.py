"""What `whitney run` writes stays out of git wherever it is started from: its logs hold full transcripts (README.md)."""

import subprocess
from pathlib import Path

import pytest


def _git(*args: str, cwd: Path = Path(__file__).parent) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)


ROOT = Path(_git("rev-parse", "--show-toplevel").stdout.strip())  # the repository's, also in the copy mutmut tests


def _ignored(path: str) -> bool:
    return _git("check-ignore", "--no-index", "-q", path, cwd=ROOT).returncode == 0


@pytest.mark.parametrize("folder", ["", "examples/read-before-edit/", "template/", "tests/data/junit/example/"])
@pytest.mark.parametrize("written", ["logs/2026-12-26_scenario.eval", "logs/2026-12-26_scenario.json", "results/report.md", "whitney-junit.xml", "moved.eval"])
def test_what_a_run_writes_is_ignored_wherever_it_ran(folder, written):
    assert _ignored(folder + written)


@pytest.mark.parametrize("path", ["docs/results/2026-12-26-new-evidence.md", "docs/results/2026-12-26-runs/summary.json", "docs/logs.md", "tests/data/junit/JUnit.xsd"])
def test_evidence_and_sources_are_not_ignored(path):
    assert not _ignored(path)


def test_no_file_in_the_repository_is_ignored():
    # A rule that ignored one would hide the next file added beside it.
    assert _git("ls-files", "--cached", "--ignored", "--exclude-standard", cwd=ROOT).stdout == ""
