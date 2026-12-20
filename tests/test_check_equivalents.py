"""check.py leaves a known equivalent mutant out of `task`'s rerun of the cached survivors while its
function is unchanged (#161): no test can kill one, and rerunning the 109 took most of a run."""

import json
import tempfile
from pathlib import Path

from test_check import RATCHETS, TOUCHED, _check, _fake_mutmut, _result

EQUIVALENT = "whitney.other.x_same__mutmut_2"  # listed, and its function is as it was when listed
CHANGED = "whitney.other.x_changed__mutmut_1"  # listed, but its function has changed since
FRESH = "whitney.other.x_new__mutmut_4"  # a survivor nobody has listed


def _mutants(hashes: dict[str, str]) -> Path:
    """A mutants/ folder whose whitney/other.py.meta records these function hashes."""
    root = Path(tempfile.mkdtemp())
    meta = root / "src" / "whitney" / "other.py.meta"
    meta.parent.mkdir(parents=True)
    meta.write_text(json.dumps({"exit_code_by_key": {}, "hash_by_function_name": hashes}))
    mod = root / "src" / "whitney" / "mod.py.meta"
    mod.write_text(json.dumps({"exit_code_by_key": {}, "hash_by_function_name": {"x_touched": "0", "xǁThingǁmethod": "0"}}))
    return root


LISTED = {EQUIVALENT: "h-same", CHANGED: "h-before", "whitney.other.x_gone__mutmut_9": "h-gone"}
UNHASHED = "whitney.nometa.x_f__mutmut_1"  # an unlisted survivor in a module with no .meta: no hash, still rerun
HASHES = {"x_same": "h-same", "x_changed": "h-after", "x_new": "h-new"}
STATUSES = {
    EQUIVALENT: "survived", CHANGED: "survived", FRESH: "survived", UNHASHED: "survived",
    "whitney.mod.x_touched__mutmut_1": "killed", "whitney.mod.xǁThingǁmethod__mutmut_1": "killed",
}


import pytest


@pytest.fixture(autouse=True)
def _nothing_changed_since_the_cache(monkeypatch):
    monkeypatch.setitem(_check["Checks"]._cached_survivors.__globals__, "src_files_changed_since", lambda commit, root: set())


def _checks(run, equivalents=LISTED, hashes=HASHES):
    return _check["Checks"]("origin/main", _check["WARN_UNTIL"], run=run, mutants=_mutants(hashes), equivalents=equivalents)


def test_the_list_is_a_name_and_a_hash_per_line_with_comments_and_blanks_ignored():
    text = "# equivalent mutants, see CONSTRAINTS.md\n\nwhitney.a.x_f__mutmut_1 abc123\n  whitney.b.x_g__mutmut_2   def456  \n"

    assert _check["read_equivalents"](text) == {"whitney.a.x_f__mutmut_1": "abc123", "whitney.b.x_g__mutmut_2": "def456"}


def test_task_leaves_out_a_listed_survivor_whose_function_is_unchanged_and_reruns_the_rest():
    run, runs = _fake_mutmut(STATUSES)
    checks = _checks(run)

    checks.mutation(RATCHETS, TOUCHED, stage="task")

    assert runs == [[*_check["mutmut_patterns"](TOUCHED), UNHASHED, CHANGED, FRESH]]
    assert _result(checks, "known equivalent mutants") == (
        "known equivalent mutants", "pass", "1 left out of the rerun (scripts/equivalent-mutants.txt)"
    )


def test_listed_mutants_that_no_longer_match_are_a_warning_that_names_them():
    run, _ = _fake_mutmut(STATUSES)
    checks = _checks(run)

    checks.mutation(RATCHETS, TOUCHED, stage="task")

    name, outcome, detail = _result(checks, "equivalent mutants list")
    assert outcome == "warn"
    assert detail.startswith("2 entries are out of date (their function changed, or they no longer survive): ")
    assert CHANGED in detail and "whitney.other.x_gone__mutmut_9" in detail
    assert "python scripts/check.py equivalent-mutants" in detail


def test_with_an_empty_list_nothing_is_left_out_or_reported():
    run, runs = _fake_mutmut(STATUSES)
    checks = _checks(run, equivalents={})

    checks.mutation(RATCHETS, TOUCHED, stage="task")

    assert runs == [[*_check["mutmut_patterns"](TOUCHED), UNHASHED, CHANGED, FRESH, EQUIVALENT]]
    assert _result(checks, "known equivalent mutants") is None
    assert _result(checks, "equivalent mutants list") is None


def test_a_shard_leaves_the_same_ones_out():
    run, runs = _fake_mutmut(STATUSES)

    _checks(run).mutation_shard(set(), 1, 1)

    assert runs == [[UNHASHED, CHANGED, FRESH]]


def test_full_reruns_every_mutant_listed_or_not():
    run, runs = _fake_mutmut(STATUSES)

    _checks(run).mutation(RATCHETS, TOUCHED, stage="full")

    assert runs == [["*"]]


def test_the_list_can_be_written_from_the_cache_one_line_per_survivor(capsys):
    run, _ = _fake_mutmut(STATUSES)

    _checks(run).print_equivalents()

    printed = capsys.readouterr()
    assert printed.out == f"{CHANGED} h-after\n{FRESH} h-new\n{EQUIVALENT} h-same\n"
    assert printed.err == f"left out: {UNHASHED} has no function hash in mutants/\n"


def test_the_shipped_list_reads_and_names_only_whitney_mutants():
    listed = _check["read_equivalents"](_check["EQUIVALENT_MUTANTS"].read_text(encoding="utf-8"))

    assert listed
    assert all(name.startswith("whitney.") and "__mutmut_" in name and digest for name, digest in listed.items())


def test_main_prints_only_the_list_so_it_can_be_redirected_into_the_file(monkeypatch, capsys):
    run, _ = _fake_mutmut({EQUIVALENT: "survived"})
    monkeypatch.setitem(_check["main"].__globals__, "Checks", lambda base, today, max_children=None: _checks(run))

    assert _check["main"](["equivalent-mutants"]) == 0

    assert capsys.readouterr().out == f"{EQUIVALENT} h-same\n"


def test_main_exits_2_when_mutmut_has_no_results(monkeypatch, capsys):
    run, _ = _fake_mutmut({}, results_returncode=1)
    monkeypatch.setitem(_check["main"].__globals__, "Checks", lambda base, today, max_children=None: _checks(run))

    assert _check["main"](["equivalent-mutants"]) == 2

    assert capsys.readouterr().out == ""


# Review of #170: the hashes compared are the restored cache's, from before mutmut regenerates, so a
# function changed since the last full run still matched. A listed survivor is now left out only
# when its source file hasn't changed since the commit that cache was built from.


def _changed_since_cache(monkeypatch, files):
    """Make the source files changed since the cache's commit `files` (None: git can't say)."""
    monkeypatch.setitem(_check["Checks"]._cached_survivors.__globals__, "src_files_changed_since", lambda commit, root: files)


def test_a_listed_survivor_in_a_file_changed_since_the_cache_is_rerun(monkeypatch):
    _changed_since_cache(monkeypatch, {"src/whitney/other.py"})
    run, runs = _fake_mutmut(STATUSES)
    checks = _checks(run)

    checks.mutation(RATCHETS, TOUCHED, stage="task")

    assert EQUIVALENT in runs[0]
    assert _result(checks, "known equivalent mutants")[2] == (
        "0 left out of the rerun (scripts/equivalent-mutants.txt); 1 rerun because their file changed since the cached full run"
    )


def test_a_listed_survivor_is_rerun_when_git_cannot_say_what_changed(monkeypatch):
    _changed_since_cache(monkeypatch, None)
    run, runs = _fake_mutmut(STATUSES)
    checks = _checks(run)

    checks.mutation(RATCHETS, TOUCHED, stage="task")

    assert EQUIVALENT in runs[0]
    assert _result(checks, "known equivalent mutants")[2] == (
        "0 left out of the rerun (scripts/equivalent-mutants.txt); 1 rerun because git couldn't say "
        "what changed since the cached full run"
    )


def test_a_listed_survivor_in_an_unchanged_file_is_still_left_out(monkeypatch):
    _changed_since_cache(monkeypatch, {"src/whitney/cli.py"})
    run, runs = _fake_mutmut(STATUSES)

    _checks(run).mutation(RATCHETS, TOUCHED, stage="task")

    assert EQUIVALENT not in runs[0]


def test_a_package_modules_file_is_its_init(monkeypatch):
    _changed_since_cache(monkeypatch, {"src/whitney/other/__init__.py"})
    run, runs = _fake_mutmut(STATUSES)

    _checks(run).mutation(RATCHETS, TOUCHED, stage="task")

    assert EQUIVALENT in runs[0]


def _git_repo(tmp_path):
    import subprocess
    git = lambda *a: subprocess.run(["git", "-C", str(tmp_path), *a], check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "src" / "whitney").mkdir(parents=True)
    (tmp_path / "src" / "whitney" / "a.py").write_text("x = 1\n")
    (tmp_path / "src" / "whitney" / "b.py").write_text("y = 1\n")
    (tmp_path / "README.md").write_text("r\n")
    git("add", "-A")
    git("commit", "-q", "-m", "one")
    return git, git("rev-parse", "HEAD")


def test_files_changed_since_a_commit_are_the_src_files_committed_or_edited_since(tmp_path):
    git, first = _git_repo(tmp_path)
    (tmp_path / "src" / "whitney" / "a.py").write_text("x = 2\n")
    git("commit", "-qam", "two")
    (tmp_path / "src" / "whitney" / "b.py").write_text("y = 2\n")  # edited, not committed
    (tmp_path / "README.md").write_text("changed\n")

    assert _check["src_files_changed_since"](first, tmp_path) == {"src/whitney/a.py", "src/whitney/b.py"}


def test_files_changed_since_an_unknown_commit_cannot_be_said(tmp_path):
    _git_repo(tmp_path)

    assert _check["src_files_changed_since"]("0" * 40, tmp_path) is None
    assert _check["src_files_changed_since"](None, tmp_path) is None


def test_a_malformed_line_in_the_list_is_an_error_that_names_it():
    run, runs = _fake_mutmut(STATUSES)
    checks = _check["Checks"]("origin/main", _check["WARN_UNTIL"], run=run, mutants=_mutants(HASHES),
                              equivalents_text="whitney.a.x_f__mutmut_1 abc\nwhitney.b.x_g__mutmut_2\n")

    checks.mutation(RATCHETS, TOUCHED, stage="task")

    assert _result(checks, "equivalent mutants list") == (
        "equivalent mutants list", "ERROR",
        "scripts/equivalent-mutants.txt line 2: expected a mutant name and a hash, got 'whitney.b.x_g__mutmut_2'",
    )
    assert EQUIVALENT in runs[0]  # nothing is left out of a list that can't be read
