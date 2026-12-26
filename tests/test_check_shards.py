"""check.py's sharded mutation run (#161): `mutation-shard` runs one share of what `task` would mutate,
and `mutation-merge` judges the shards' results as `task` judges its own."""

import json
from pathlib import Path

import pytest

from test_check import RATCHETS, TOUCHED, _check, _checks, _fake_mutmut, _mutants_dir, _result

SURVIVOR = "whitney.other.x_untouched__mutmut_2"
TOUCHED_SURVIVOR = "whitney.mod.x_touched__mutmut_7"  # a survivor in a touched function: its function's unit covers it


def test_units_are_each_touched_function_then_each_survivor_outside_them():
    units = _check["shard_units"](TOUCHED, [SURVIVOR, TOUCHED_SURVIVOR, "whitney.a.x_f__mutmut_1"])

    assert units == [*sorted(TOUCHED), "whitney.a.x_f__mutmut_1", SURVIVOR]


def test_the_shares_deal_every_unit_out_once():
    units = [f"u{i}" for i in range(7)]

    shares = [_check["shard_share"](units, shard, 3) for shard in (1, 2, 3)]

    assert shares == [["u0", "u3", "u6"], ["u1", "u4"], ["u2", "u5"]]


def test_the_shares_take_about_as_long_as_each_other():
    """Three slow functions whose names fall together: on #248 one shard took 52 minutes and another 15 (#161)."""
    seconds = {"a_slow": 40, "b": 2, "c_slow": 30, "d": 1, "e_slow": 30, "f": 7}

    shares = [_check["shard_share"](list(seconds), shard, 2, seconds) for shard in (1, 2)]

    assert sorted(shares[0] + shares[1]) == sorted(seconds)
    assert [sum(seconds[unit] for unit in share) for share in shares] == [50, 60]


def test_units_that_took_no_time_are_still_spread_out():
    assert [_check["shard_share"](["u0", "u1"], shard, 2, {"u0": 0, "u1": 0}) for shard in (1, 2)] == [["u0"], ["u1"]]


@pytest.mark.parametrize("name, owned", [
    ("whitney.mod.x_touched__mutmut_12", True),  # a mutant of a touched function in the share
    (SURVIVOR, True),
    ("whitney.other.x_untouched__mutmut_21", False),  # same function, a different mutant: not this unit
    ("whitney.mod.x_touched_too__mutmut_1", False),  # a function whose name only starts the same
])
def test_a_share_owns_its_functions_mutants_and_its_survivors_by_name(name, owned):
    assert _check["owns"](["whitney.mod.x_touched__mutmut_", SURVIVOR], name) is owned


def _shard(run, shard, shards, prefixes=TOUCHED, rerun_survivors=True):
    mutants = _mutants_dir()
    checks = _checks(run, mutants=mutants)
    checks.mutation_shard(prefixes, shard, shards, rerun_survivors=rerun_survivors)
    return checks, mutants


def test_a_shard_runs_mutmut_on_its_share_only_and_records_it():
    run, runs = _fake_mutmut({SURVIVOR: "survived", "whitney.mod.x_touched__mutmut_1": "killed"})

    checks, mutants = _shard(run, 2, 2)

    second_touched = sorted(TOUCHED)[1]
    assert runs == [_check["mutmut_patterns"]([second_touched])]
    assert json.loads((mutants / "shard.json").read_text()) == {"shard": 2, "of": 2, "units": [second_touched], "ran": True, "cache": None}
    assert _result(checks, "mutation run")[2].startswith("shard 2/2: 1 touched functions and 0 cached survivors selected;")


def test_a_shard_with_nothing_dealt_to_it_runs_no_mutmut():
    run, runs = _fake_mutmut({SURVIVOR: "survived"})

    checks, mutants = _shard(run, 3, 3, prefixes=set())

    assert runs == []
    assert json.loads((mutants / "shard.json").read_text()) == {"shard": 3, "of": 3, "units": [], "ran": False, "cache": None}
    assert _result(checks, "mutation run") == ("mutation run", "pass", "shard 3/3: nothing to run")


def test_a_shard_leaves_survivors_out_when_no_test_changed():
    run, runs = _fake_mutmut({SURVIVOR: "survived"})

    _shard(run, 1, 1, rerun_survivors=False)

    assert runs == [_check["mutmut_patterns"](TOUCHED)]


def test_a_shard_whose_mutmut_fails_is_an_error():
    run, _ = _fake_mutmut({SURVIVOR: "survived"}, run_returncode=1, run_stderr="boom")

    checks, _ = _shard(run, 1, 1)

    assert _result(checks, "mutation testing") == ("mutation testing", "ERROR", "boom")


def _shard_dir(root: Path, shard: int, units: list[str], codes: dict[str, int | None], ran: bool = True,
               hashes: dict[str, str] | None = None) -> Path:
    """A downloaded shard: its shard.json and one .meta whose verdicts are `codes`."""
    folder = root / f"mutation-shard-{shard}"
    meta = folder / "src" / "whitney" / "mod.py.meta"
    meta.parent.mkdir(parents=True)
    hashes = {"x_touched": "1", "xǁThingǁmethod": "2"} if hashes is None else hashes
    meta.write_text(json.dumps({"exit_code_by_key": codes, "hash_by_function_name": hashes}))
    (folder / "shard.json").write_text(json.dumps({"shard": shard, "of": 2, "units": units, "ran": ran}))
    return folder


def test_the_merge_takes_each_verdict_from_the_shard_that_ran_it(tmp_path):
    a, b = "whitney.mod.x_touched__mutmut_1", "whitney.mod.xǁThingǁmethod__mutmut_1"
    # Shard 1 ran a (killed: exit 1) and holds b's stale cached verdict; shard 2 ran b (survived: exit 0).
    first = _shard_dir(tmp_path, 1, ["whitney.mod.x_touched__mutmut_"], {a: 1, b: None})
    second = _shard_dir(tmp_path, 2, ["whitney.mod.xǁThingǁmethod__mutmut_"], {a: 0, b: 0})
    mutants = tmp_path / "mutants"
    checks = _checks(None, mutants=mutants)

    assert checks.merge_mutation_shards([second, first]) is True

    merged = json.loads((mutants / "src" / "whitney" / "mod.py.meta").read_text())
    assert merged["exit_code_by_key"] == {a: 1, b: 0}
    assert merged["hash_by_function_name"] == {"x_touched": "1", "xǁThingǁmethod": "2"}


def test_the_merge_builds_on_a_shard_that_ran_not_on_one_holding_only_the_old_cache(tmp_path):
    """A shard dealt nothing never ran mutmut, so its .meta files are the cache's: old hashes, no new functions."""
    new = "whitney.mod.x_new__mutmut_1"
    idle = _shard_dir(tmp_path, 1, [], {"whitney.mod.x_touched__mutmut_1": 1}, ran=False, hashes={"x_touched": "old"})
    busy = _shard_dir(tmp_path, 2, ["whitney.mod.x_new__mutmut_"], {"whitney.mod.x_touched__mutmut_1": None, new: 0},
                      hashes={"x_touched": "1", "x_new": "3"})
    mutants = tmp_path / "mutants"

    assert _checks(None, mutants=mutants).merge_mutation_shards([idle, busy]) is True

    merged = json.loads((mutants / "src" / "whitney" / "mod.py.meta").read_text())
    assert merged["hash_by_function_name"] == {"x_touched": "1", "x_new": "3"}
    assert merged["exit_code_by_key"] == {"whitney.mod.x_touched__mutmut_1": None, new: 0}


@pytest.mark.parametrize("problem", ["no shards", "no shard.json"])
def test_a_merge_without_every_shards_record_is_an_error(tmp_path, problem):
    shards = [] if problem == "no shards" else [_shard_dir(tmp_path, 1, [], {})]
    if problem == "no shard.json":
        (shards[0] / "shard.json").unlink()
    checks = _checks(None, mutants=tmp_path / "mutants")

    assert checks.merge_mutation_shards(shards) is False
    assert _result(checks, "mutation shards")[1] == "ERROR"


def test_the_merge_judges_as_task_does(tmp_path):
    run, runs = _fake_mutmut({"whitney.mod.x_touched__mutmut_1": "killed", "whitney.mod.xǁThingǁmethod__mutmut_1": "survived"})
    checks = _checks(run)

    checks.judge_mutation(RATCHETS, TOUCHED, cached=True)

    assert runs == []
    assert _result(checks, "mutation score (touched functions)")[2].startswith("50.0% of 2 mutants")
    assert _result(checks, "mutation score (project, cached") is not None


def _main_with(monkeypatch, argv, **steps):
    """Run main with Checks whose steps are stand-ins, and return what each was called with."""
    seen = {}

    class Recorder(_check["Checks"]):
        def __init__(self, base, today, max_children=None):
            super().__init__(base, today, run=lambda command: None, mutants=Path("unused"))

        def __getattribute__(self, name):
            if name in ("floor", "secrets", "tests_and_coverage", "touched_prefixes", "tests_changed",
                        "mutation_shard", "merge_mutation_shards", "judge_mutation", "mutation"):
                def step(*args, **kwargs):
                    seen[name] = (args, kwargs)
                    return steps.get(name)
                return step
            return object.__getattribute__(self, name)

    monkeypatch.setitem(_check["main"].__globals__, "Checks", Recorder)
    monkeypatch.setitem(_check["main"].__globals__, "read_ratchets", lambda text: RATCHETS)
    return _check["main"](argv), seen


def test_main_runs_a_shard_and_nothing_else(monkeypatch):
    code, seen = _main_with(monkeypatch, ["mutation-shard", "--shard", "2/4"], touched_prefixes=TOUCHED, tests_changed=False)

    assert code == 0
    assert seen["mutation_shard"] == ((TOUCHED, 2, 4), {"rerun_survivors": False})
    assert {"floor", "secrets", "tests_and_coverage", "mutation"}.isdisjoint(seen)


def test_main_merges_the_shards_then_judges_them(monkeypatch, tmp_path):
    for name in ("mutation-shard-2", "mutation-shard-1", "not-a-shard.txt"):
        (tmp_path / name).mkdir() if name.startswith("mutation") else (tmp_path / name).write_text("")

    code, seen = _main_with(monkeypatch, ["mutation-merge", "--shards-dir", str(tmp_path)],
                            touched_prefixes=TOUCHED, merge_mutation_shards=True)

    assert code == 0
    assert seen["merge_mutation_shards"] == (([tmp_path / "mutation-shard-1", tmp_path / "mutation-shard-2"],), {})
    assert seen["judge_mutation"] == ((RATCHETS, TOUCHED), {"cached": True, "measured": False})  # no record says it ran
    assert {"floor", "tests_and_coverage", "mutation"}.isdisjoint(seen)


def test_main_does_not_judge_when_the_merge_failed(monkeypatch, tmp_path):
    _, seen = _main_with(monkeypatch, ["mutation-merge", "--shards-dir", str(tmp_path)], merge_mutation_shards=False)

    assert "judge_mutation" not in seen


@pytest.mark.parametrize("value", ["0/4", "5/4", "2", "a/b", "1/0"])
def test_a_shard_must_be_k_of_n_with_k_from_1_to_n(value, capsys):
    with pytest.raises(SystemExit):
        _check["parse_args"](["mutation-shard", "--shard", value])


@pytest.mark.parametrize("argv", [["mutation-shard"], ["mutation-merge"]])
def test_each_sharded_stage_needs_its_option(argv):
    with pytest.raises(SystemExit):
        _check["parse_args"](argv)


# Review of #169 and #170.


def test_a_project_score_judged_when_nothing_ran_is_a_warning_not_a_pass():
    """With every survivor left out and nothing touched, no shard runs mutmut, so the cache is the last full run's as it was."""
    run, _ = _fake_mutmut({"whitney.mod.x_touched__mutmut_1": "killed"})
    checks = _checks(run)

    checks.judge_mutation(RATCHETS, set(), cached=True, measured=False)

    name, outcome, detail = _result(checks, "mutation score (project, cached")
    assert outcome == "warn"
    assert detail.endswith("; nothing was mutated in this run, so this is the last full run's figure")


def test_a_project_score_that_falls_when_nothing_ran_still_fails():
    run, _ = _fake_mutmut({"whitney.mod.x_touched__mutmut_1": "survived"})
    checks = _checks(run)

    checks.judge_mutation(RATCHETS, set(), cached=True, measured=False)

    assert _result(checks, "mutation score (project, cached")[1] == "FAIL"


def test_main_judges_the_merge_as_unmeasured_when_no_shard_ran(monkeypatch, tmp_path):
    for shard in (1, 2):
        _shard_dir(tmp_path, shard, [], {}, ran=False)

    _, seen = _main_with(monkeypatch, ["mutation-merge", "--shards-dir", str(tmp_path)],
                         touched_prefixes=set(), merge_mutation_shards=True)

    assert seen["judge_mutation"] == ((RATCHETS, set()), {"cached": True, "measured": False})


@pytest.mark.parametrize("shards, problem", [
    ([(1, 2, "c")], "expected shards 1 to 2, found 1"),
    ([(1, 2, "c"), (1, 2, "c")], "expected shards 1 to 2, found 1, 1"),
    ([(1, 2, "c"), (2, 3, "c")], "the shards disagree on how many there are"),
    ([(1, 2, "c"), (2, 2, "d")], "the shards started from different caches: c, d"),
])
def test_a_merge_needs_every_shard_once_each_from_the_same_cache(tmp_path, shards, problem):
    folders = []
    for i, (shard, of, cache) in enumerate(shards):
        folder = tmp_path / f"mutation-shard-{i}"
        folder.mkdir()
        (folder / "shard.json").write_text(json.dumps({"shard": shard, "of": of, "units": [], "ran": True, "cache": cache}))
        folders.append(folder)
    checks = _checks(None, mutants=tmp_path / "mutants")

    assert checks.merge_mutation_shards(folders) is False
    assert _result(checks, "mutation shards") == ("mutation shards", "ERROR", problem)


def test_a_shard_records_the_commit_its_cache_was_built_from(tmp_path):
    run, _ = _fake_mutmut({SURVIVOR: "survived"})
    mutants = _mutants_dir()
    (mutants / "mutmut-stats.json").write_text(json.dumps({"git_commit": "abc123"}))

    _checks(run, mutants=mutants).mutation_shard(set(), 1, 1)

    assert json.loads((mutants / "shard.json").read_text())["cache"] == "abc123"


A, B, C, NEW = (f"whitney.{function}__mutmut_" for function in ("timed.x_a", "timed.x_b", "other.x_c", "timed.x_new"))


def _timed_cache(seconds: dict[str, float | None], commit: str = "abc123") -> Path:
    """What a full run leaves in mutants/: the commit it ran on, and each mutant's seconds in its module's .meta."""
    mutants = _mutants_dir()
    (mutants / "mutmut-stats.json").write_text(json.dumps({"git_commit": commit}))
    for module in ("timed", "other"):
        mine = {mutant: took for mutant, took in seconds.items() if mutant.startswith(f"whitney.{module}.")}
        meta = mutants / "src" / "whitney" / f"{module}.py.meta"
        meta.write_text(json.dumps({"exit_code_by_key": {}, "durations_by_key": mine}))
    return mutants


def _dealt(mutants: Path, shard: int, results_returncode: int = 0) -> list[str]:
    """Run shard `shard` of 2 on that cache, with every function above touched, and return the units it was dealt."""
    run, _ = _fake_mutmut({SURVIVOR: "survived"}, results_returncode=results_returncode)
    _checks(run, mutants=mutants).mutation_shard({A, B, C, NEW}, shard, 2)
    return json.loads((mutants / "shard.json").read_text())["units"]


TIMES = {f"{A}1": 30, f"{A}2": 1, f"{B}1": 20, f"{B}2": None, f"{C}1": 15, SURVIVOR: 3}


def test_shards_are_dealt_by_how_long_each_function_took_last_time():
    """A function's time is all its mutants': 31 seconds for A. NEW has none yet, so it counts as an average function,
    which took 17 seconds: more than C's 15, though an average mutant took under 14."""
    assert [_dealt(_timed_cache(TIMES), shard) for shard in (1, 2)] == [[A, C], [B, NEW, SURVIVOR]]


@pytest.mark.parametrize("times, results_returncode, merges", [
    (TIMES, 0, True),
    ({**TIMES, f"{A}1": 2}, 0, False),  # another full run of the same commit, on a quicker runner
    (TIMES, 1, False),  # mutmut's results couldn't be read in this job, so it knows of no survivors
], ids=["alike", "other times", "no survivors"])
def test_shards_that_split_the_work_differently_are_not_merged(tmp_path, times, results_returncode, merges):
    """A function can be in neither's share then, and the verdict it had before would stand."""
    first, second = _timed_cache(TIMES), _timed_cache(times)
    dealt = _dealt(first, 1) + _dealt(second, 2, results_returncode)
    folders = [first.rename(tmp_path / "mutation-shard-1"), second.rename(tmp_path / "mutation-shard-2")]
    checks = _checks(None, mutants=tmp_path / "mutants")

    assert checks.merge_mutation_shards(folders) is merges
    if merges:
        assert sorted(dealt) == sorted([A, B, C, NEW, SURVIVOR])
    else:
        assert _result(checks, "mutation shards")[2].startswith("the shards started from different caches: abc123 dealt as ")
