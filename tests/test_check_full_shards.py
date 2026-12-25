"""A full mutation run split across jobs (#161): each `check.py full-shard` measures its share of every function in src/
from scratch, and `mutation-merge` puts the shares together and judges them as one full run."""

import fnmatch
import json
import os
import shlex
import shutil
import subprocess
from datetime import date
from pathlib import Path

import pytest
import yaml

from test_check import RATCHETS, _check, _result

WORKFLOW = Path(__file__).parent.parent / ".github" / "workflows" / "mutation-full.yml"
SOURCES = {
    "a.py": "def slow():\n    return 1\n\n\ndef quick():\n    return 2\n\n\nLIMIT = 3\n",
    "b.py": "class Thing:\n    def method(self):\n        return 4\n\n\ndef other():\n    return 5\n",
}
SLOW, QUICK, METHOD, OTHER = "whitney.a.x_slow", "whitney.a.x_quick", "whitney.b.xǁThingǁmethod", "whitney.b.x_other"
# Each mutant's exit code when it is tested today: 1 is caught, 0 survived.
VERDICTS = {f"{SLOW}__mutmut_1": 1, f"{SLOW}__mutmut_2": 1, f"{QUICK}__mutmut_1": 1, f"{METHOD}__mutmut_1": 0,
            f"{METHOD}__mutmut_2": 1, f"{OTHER}__mutmut_1": 1}
SECONDS = {SLOW: 40.0, QUICK: 1.0, METHOD: 5.0, OTHER: 2.0}
BY_TIME = [[f"{SLOW}__mutmut_"], [f"{METHOD}__mutmut_", f"{OTHER}__mutmut_", f"{QUICK}__mutmut_"]]


def _function(mutant: str) -> str:
    return mutant.rpartition("__mutmut_")[0]


def _measure(mutants: Path, patterns: list[str], verdicts: dict[str, int], head: str) -> bool:
    """What `mutmut run` leaves in an empty mutants/: every mutant in its module's .meta, with a verdict and its times if
    a pattern selects it; the stats; and what caught each function's mutants (tests/mutmut_runs.py)."""
    selected = {m for m in verdicts if any(fnmatch.fnmatch(m, pattern) for pattern in patterns)}
    for module in ("a", "b"):
        mine = [m for m in verdicts if m.startswith(f"whitney.{module}.")]
        meta = mutants / "src" / "whitney" / f"{module}.py.meta"
        meta.parent.mkdir(parents=True, exist_ok=True)
        meta.write_text(json.dumps({
            "exit_code_by_key": {m: verdicts[m] if m in selected else None for m in mine},
            "hash_by_function_name": {_function(m).rpartition(".")[2]: "today" for m in mine},
            "type_check_error_by_key": {},
            "durations_by_key": {m: SECONDS[_function(m)] for m in mine if m in selected},
            "estimated_durations_by_key": {m: 0.5 for m in mine if m in selected},
        }))
    (mutants / "mutmut-stats.json").write_text(json.dumps({"git_commit": head, "duration_by_test": {"tests/test_a.py::test": 0.1}}))
    for function in {_function(m) for m in selected if verdicts[m]}:
        (mutants / "killers").mkdir(exist_ok=True)
        (mutants / "killers" / f"{function}.json").write_text(json.dumps({"tests/test_a.py::test": [1, 0.1]}))
    return bool(selected)


def _contents(folder: Path) -> dict[str, dict]:
    """Every file in a mutants/ folder but the shard's own record."""
    return {f.relative_to(folder).as_posix(): json.loads(f.read_text())
            for f in folder.rglob("*") if f.is_file() and f.name != "shard.json"}


@pytest.fixture
def job(tmp_path, monkeypatch):
    """Run one of check.py's stages as a job of its own: `job(name, *arguments)`. Its mutants/ is tmp_path/name/mutants."""
    source = tmp_path / "src"
    (source / "whitney").mkdir(parents=True)
    for name, text in SOURCES.items():
        (source / "whitney" / name).write_text(text)
    monkeypatch.setitem(_check["main"].__globals__, "SRC", source)
    monkeypatch.setitem(_check["main"].__globals__, "read_ratchets", lambda text: RATCHETS)

    def run_job(name: str, *arguments: str, verdicts: dict[str, int] = VERDICTS, head: str = "abc123"):
        mutants = tmp_path / name / "mutants"
        jobs = []

        def run(cmd, **kwargs):
            if cmd == ["git", "rev-parse", "HEAD"]:
                return subprocess.CompletedProcess(cmd, 0, f"{head}\n", "")
            if cmd[1:4] == ["-m", "mutmut", "run"]:
                matched = _measure(mutants, cmd[4:], verdicts, head)
                return subprocess.CompletedProcess(cmd, int(not matched), "", "" if matched else _check["NO_MATCHING_MUTANTS"])
            assert cmd[1:] == ["-m", "mutmut", "results", "--all", "true"], cmd
            codes = {m: c for meta in mutants.rglob("*.meta") for m, c in json.loads(meta.read_text())["exit_code_by_key"].items()}
            status = {None: "not checked", 0: "survived", 1: "killed"}
            return subprocess.CompletedProcess(cmd, 0, "".join(f"    {m}: {status[c]}\n" for m, c in codes.items()), "")

        class Job(_check["Checks"]):
            def __init__(self, base, today, max_children=None):
                super().__init__(base, date(2026, 11, 20), run=run, mutants=mutants, equivalents={})
                jobs.append(self)

            def touched_prefixes(self):
                return set()  # a full run on main changes nothing

        monkeypatch.setitem(_check["main"].__globals__, "Checks", Job)
        code = _check["main"](list(arguments))
        return code, jobs[0], mutants

    return run_job


@pytest.fixture
def last_run(tmp_path):
    """The folder of the last full run, when every mutant survived."""
    folder = tmp_path / "last-full-run"
    _measure(folder, ["*"], dict.fromkeys(VERDICTS, 0), "last-week")
    return folder


@pytest.fixture
def shards(job, tmp_path, last_run):
    """Run every shard of a full run, and return the folder that holds what they kept."""
    def run(count: int = 2, **differently) -> Path:
        kept = tmp_path / "shards"
        for shard in range(1, count + 1):
            code, _, mutants = job(f"job-{shard}", "full-shard", "--shard", f"{shard}/{count}", "--times", str(last_run),
                                   **differently.get(f"shard_{shard}", {}))
            assert code == 0
            shutil.copytree(mutants, kept / f"mutation-shard-{shard}")
        return kept

    return run


def _units(kept: Path) -> list[list[str]]:
    return [json.loads(record.read_text())["units"] for record in sorted(kept.glob("*/shard.json"))]


def test_a_full_runs_shards_share_out_every_function_by_how_long_it_took_last_time(shards):
    assert _units(shards(2)) == BY_TIME


def test_without_an_earlier_run_the_functions_are_shared_out_by_number(job, tmp_path):
    for shard in (1, 2):
        _, checks, mutants = job(f"job-{shard}", "full-shard", "--shard", f"{shard}/2", "--times", str(tmp_path / "nothing saved yet"))
        shutil.copytree(mutants, tmp_path / "shards" / f"mutation-shard-{shard}")
        assert "2 functions (shared out by number: no earlier times) selected" in _result(checks, "mutation run")[2]

    units = _units(tmp_path / "shards")
    assert [len(share) for share in units] == [2, 2]
    assert sorted(sum(units, [])) == sorted(f"{function}__mutmut_" for function in SECONDS)


def test_merged_shards_leave_what_one_unsplit_full_run_would(job, shards, tmp_path):
    """Pull requests start from it: they need its verdicts, times, tests by function, and which tests caught what."""
    whole = tmp_path / "whole"
    _measure(whole, ["*"], VERDICTS, "abc123")

    _, _, merged = job("merge", "mutation-merge", "--shards-dir", str(shards(3)))

    assert _contents(merged) == _contents(whole)


def test_merged_shards_are_judged_as_a_fresh_full_run(job, shards):
    code, checks, _ = job("merge", "mutation-merge", "--shards-dir", str(shards()))

    assert _result(checks, "mutation score (project)") == ("mutation score (project) must not fall", "FAIL", "83.3% (recorded 90.0%)")
    assert code == 1


@pytest.mark.parametrize("left", ["src", "mutmut-stats.json"])
def test_a_shard_does_not_start_from_an_earlier_runs_results(job, tmp_path, left):
    """A verdict left in mutants/ would stand for a mutant that no shard ran, and mutmut wouldn't time the tests again."""
    earlier = _measure(tmp_path / "earlier", ["*"], VERDICTS, "last-week") and tmp_path / "earlier" / left
    (tmp_path / "job" / "mutants").mkdir(parents=True)
    shutil.move(earlier, tmp_path / "job" / "mutants")

    code, checks, mutants = job("job", "full-shard", "--shard", "1/2")

    assert code == 2
    assert _result(checks, "mutation run")[1] == "ERROR"
    assert not (mutants / "shard.json").exists()


def test_a_shard_whose_functions_match_no_mutant_is_an_error(job, last_run):
    """Pull requests allow that, as a touched function can have no mutants. A share of every function can't."""
    code, checks, _ = job("job", "full-shard", "--shard", "1/2", "--times", str(last_run), verdicts={f"{OTHER}__mutmut_1": 1})

    assert code == 2
    assert _result(checks, "mutation testing")[1] == "ERROR"


def _lose_a_verdict(shard: Path) -> None:
    """The first shard's second mutant is left as mutmut leaves one it never got to."""
    meta = shard / "src" / "whitney" / "a.py.meta"
    cut_off = json.loads(meta.read_text())
    cut_off["exit_code_by_key"][f"{SLOW}__mutmut_2"] = None
    meta.write_text(json.dumps(cut_off))


def test_a_mutant_without_a_verdict_is_an_error_not_a_score(job, shards):
    kept = shards()
    _lose_a_verdict(kept / "mutation-shard-1")

    code, checks, _ = job("merge", "mutation-merge", "--shards-dir", str(kept))

    assert code == 2
    assert _result(checks, "mutation shards") == ("mutation shards", "ERROR", f"1 of 6 mutants have no result: {SLOW}__mutmut_2")
    assert _result(checks, "mutation score") is None


def test_a_missing_verdict_is_an_error_though_one_shards_record_does_not_say_the_run_was_full(job, shards):
    kept = shards()
    _lose_a_verdict(kept / "mutation-shard-1")
    record = kept / "mutation-shard-1" / "shard.json"
    record.write_text(json.dumps({key: value for key, value in json.loads(record.read_text()).items() if key != "full"}))

    code, checks, _ = job("merge", "mutation-merge", "--shards-dir", str(kept))

    assert code == 2
    assert _result(checks, "mutation score") is None


def _forget_a_mutant(shard: Path) -> None:
    meta = shard / "src" / "whitney" / "b.py.meta"
    short = json.loads(meta.read_text())
    del short["exit_code_by_key"][f"{METHOD}__mutmut_1"]  # the one that survived
    meta.write_text(json.dumps(short))


def _forget_a_file(shard: Path) -> None:
    (shard / "src" / "whitney" / "b.py.meta").unlink()


@pytest.mark.parametrize("forget, forgetful, says", [
    (_forget_a_mutant, [1], "mutation-shard-1 and mutation-shard-2 list different mutants in src/whitney/b.py"),
    (_forget_a_mutant, [2], "mutation-shard-1 and mutation-shard-2 list different mutants in src/whitney/b.py"),
    (_forget_a_file, [2], "mutation-shard-2's lists of mutants don't match the files in src/: src/whitney/b.py"),
    (_forget_a_file, [1, 2], "mutation-shard-1's lists of mutants don't match the files in src/: src/whitney/b.py"),
])  # fmt: skip
def test_a_list_of_mutants_that_is_cut_short_is_an_error_not_a_better_score(job, shards, forget, forgetful, says):
    kept = shards()
    for shard in forgetful:
        forget(kept / f"mutation-shard-{shard}")

    code, checks, mutants = job("merge", "mutation-merge", "--shards-dir", str(kept))

    assert code == 2
    assert _result(checks, "mutation shards") == ("mutation shards", "ERROR", says)
    assert _result(checks, "mutation score") is None
    assert not (mutants / "mutmut-stats.json").exists()  # so the workflow saves nothing for pull requests


def test_a_merge_that_stops_part_way_leaves_no_stats(job, shards, tmp_path):
    """The workflow takes the stats to mean that every shard was merged, and saves the results for pull requests."""
    kept = shards()
    (kept / "mutation-shard-2" / "killers" / "lost.json").symlink_to(tmp_path / "nowhere")

    with pytest.raises(shutil.Error):
        job("merge", "mutation-merge", "--shards-dir", str(kept))

    assert not (tmp_path / "merge" / "mutants" / "mutmut-stats.json").exists()


def test_a_missing_shard_is_an_error(job, shards):
    kept = shards(3)
    shutil.move(kept / "mutation-shard-2", kept / "elsewhere")

    code, checks, _ = job("merge", "mutation-merge", "--shards-dir", str(kept))

    assert code == 2
    assert _result(checks, "mutation shards") == ("mutation shards", "ERROR", "expected shards 1 to 3, found 1, 3")


def test_shards_of_different_commits_are_not_merged(job, shards):
    kept = shards(shard_2={"head": "def456"})

    code, checks, _ = job("merge", "mutation-merge", "--shards-dir", str(kept))

    assert code == 2
    assert "abc123" in _result(checks, "mutation shards")[2] and "def456" in _result(checks, "mutation shards")[2]


def _upload(steps: list[dict], workspace: Path, artifact: Path) -> None:
    """Copy what the job's one upload step names, as actions/upload-artifact does: from the folder its paths share."""
    [upload] = [step["with"] for step in steps if "upload-artifact" in step.get("uses", "")]
    paths = upload["path"].split()
    root = workspace / os.path.commonpath([path.partition("*")[0] for path in paths])
    for file in [file for path in paths for file in workspace.glob(path)]:
        (artifact / file.relative_to(root)).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(file, artifact / file.relative_to(root))


def _say_which_run(workspace: Path, restored: str) -> None:
    """The `times` job's own step, after the cache restored the results saved under the key `restored`, or "" if it restored none."""
    [command] = [step["run"] for step in yaml.safe_load(WORKFLOW.read_text())["jobs"]["times"]["steps"] if "run" in step]
    subprocess.run(["bash", "-e", "-c", command], cwd=workspace, env={"PATH": "/usr/bin:/bin", "FROM": restored}, check=True)


def test_results_that_were_only_partly_restored_give_no_times(tmp_path):
    """One that was cut off would stop every shard."""
    cut_off = tmp_path / "mutants" / "src" / "a.py.meta"
    cut_off.parent.mkdir(parents=True)
    cut_off.write_text('{"exit_code_by')

    _say_which_run(tmp_path, "")

    assert [file.name for file in (tmp_path / "mutants").iterdir()] == ["from.txt"]


def test_the_workflows_jobs_leave_what_one_unsplit_full_run_would(job, tmp_path, last_run):
    """Its own commands, for each shard in its matrix, with only what each job uploads reaching the next."""
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    (tmp_path / "job-times").mkdir()
    shutil.move(last_run, tmp_path / "job-times" / "mutants")
    _say_which_run(tmp_path / "job-times", "last-week")
    _upload(jobs["times"]["steps"], tmp_path / "job-times", last_run)

    def arguments(steps: list[dict], stage: str, shard: int = 0) -> list[str]:
        [command] = [line for step in steps for line in step.get("run", "").splitlines() if f"check.py {stage}" in line]
        command = command.replace("${{ matrix.shard }}", str(shard)).replace("$RUNNER_TEMP", str(tmp_path))
        return shlex.split(command.partition("scripts/check.py")[2].partition("2>&1")[0])

    for shard in jobs["mutation"]["strategy"]["matrix"]["shard"]:
        _, checks, mutants = job(f"job-{shard}", *arguments(jobs["mutation"]["steps"], "full-shard", shard))
        _upload(jobs["mutation"]["steps"], mutants.parent, tmp_path / "shards" / f"mutation-shard-{shard}")
        if json.loads((mutants / "shard.json").read_text())["units"]:
            assert "(shared out by the last full run's times)" in _result(checks, "mutation run")[2]

    merge = arguments(jobs["full"]["steps"], "mutation-merge")
    merge[merge.index("--shards-dir") + 1] = str(tmp_path / "shards")
    _, checks, merged = job("merge", *merge)

    whole = tmp_path / "whole"
    _measure(whole, ["*"], VERDICTS, "abc123")
    assert _contents(merged) == _contents(whole)
    assert _result(checks, "mutation score (project)")[2] == "83.3% (recorded 90.0%)"
