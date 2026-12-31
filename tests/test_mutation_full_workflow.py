"""Which full mutation runs save their results, for pull requests to start from (.github/workflows/mutation-full.yml)."""

import re
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOW = Path(__file__).parent.parent / ".github" / "workflows" / "mutation-full.yml"
LIST, SAVE = "List every mutant's result", "Save the results for pull requests to start from"
FINISHED = "    whitney.a.x_f__mutmut_1: killed\n    whitney.a.x_f__mutmut_2: survived\n    whitney.a.x_g__mutmut_1: timeout\n"


@pytest.fixture
def saves(tmp_path):
    """Whether a full run saves its results, going by the workflow's own steps and conditions."""
    def run(listing: str, listing_fails: bool = False, check_fails: bool = False, ref: str = "refs/heads/main", stats: bool = True) -> bool:
        if stats:  # the last file that `check.py mutation-merge` writes
            (tmp_path / "mutants").mkdir()
            (tmp_path / "mutants" / "mutmut-stats.json").touch()
        python = tmp_path / ".venv" / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.write_text(f"""#!/bin/sh\n[ "$*" = "-m mutmut results --all true" ] && cat <<'END'\n{listing}END\nexit {int(listing_fails)}\n""")
        python.chmod(0o755)
        output = tmp_path / "output"
        output.touch()
        known = {"github.ref": ref}

        def runs(step: dict) -> bool:
            """GitHub skips a step after one that failed, unless its condition names a status function."""
            condition = step.get("if", "")
            if check_fails and "always()" not in condition:
                return False
            condition = condition.replace("always()", "True").replace("&&", "and")
            return eval(re.sub(r"\b(?:github|steps)\.[\w.]+", lambda name: repr(known.get(name[0], "")), condition) or "True")

        for step in yaml.safe_load(WORKFLOW.read_text())["jobs"]["full"]["steps"]:
            if step.get("name") == LIST and runs(step):
                subprocess.run(["bash", "-e", "-c", step["run"]], cwd=tmp_path, env={"PATH": "/usr/bin:/bin", "GITHUB_OUTPUT": str(output)}, check=True)
                known |= {f"steps.{step.get('id')}.outputs.{name}": value for name, value in re.findall(r"(\w+)=(.*)", output.read_text())}
            if step.get("name") == SAVE:
                return runs(step)
        raise AssertionError(f"no step is called {SAVE!r}")

    return run


@pytest.mark.parametrize("check_fails", [False, True], ids=["passed", "failed on its score or another check"])
def test_a_finished_run_saves_its_results(saves, check_fails):
    assert saves(FINISHED, check_fails=check_fails)


@pytest.mark.parametrize("listing", [
    pytest.param(FINISHED + "    whitney.b.x_h__mutmut_1: not checked\n", id="cut off, or mutmut stopped part way"),
    pytest.param("    whitney.a.x_f__mutmut_1: not checked\n", id="the unchanged code failed its tests"),
    pytest.param("", id="mutmut never started"),
])
def test_an_unfinished_run_leaves_the_last_finished_ones_results_in_place(saves, listing):
    """The run cut off on 2026-12-20 saved its own, so pull requests started with no verdict for 1,137 mutants."""
    assert not saves(listing, check_fails=True)


def test_a_run_whose_results_could_not_all_be_listed_does_not_save(saves):
    """mutmut lists one file at a time, and stops at one that was cut off while it was being written."""
    assert not saves(FINISHED + "Traceback (most recent call last):\n", listing_fails=True, check_fails=True)


def test_a_run_whose_shards_were_only_partly_merged_does_not_save(saves):
    assert not saves(FINISHED, stats=False, check_fails=True)


def test_only_a_run_on_main_saves(saves):
    assert not saves(FINISHED, ref="refs/heads/fix/some-branch")
