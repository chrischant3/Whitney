"""A run that errors is reported as an error, and its variant's other runs still count (issue #125).

One sample that raised used to take its whole variant out of the report:
Inspect stopped the task at the first error, and the report read only logs
that ended `success`. These tests run real Inspect tasks with a fake Kilo,
and a check that raises in one scenario, and read the report a user gets.
"""

import json
from types import SimpleNamespace as NS

import pytest
from pydantic import BaseModel, ConfigDict

from whitney import cli
from whitney import tasks as tasks_module
from whitney.checks import Registry, Verdict, check, registry
from whitney.thresholds import MIN_CONCLUSIVE

MODEL = "test-provider/test-model"

# Answers every prompt; for the scenario named "boom" it also leaves a file the check below raises on.
FAKE_KILO = """#!/bin/sh
case "$*" in *boom*) echo x > boom.txt ;; esac
echo '{"type":"text","part":{"text":"done"}}'
"""


class NoParams(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _breaks_on_boom(evidence, params) -> Verdict:
    """A check that fails as a fault in Whitney would: by raising, here when the run left boom.txt."""
    if "boom.txt" in evidence.after.get("project", {}):
        raise RuntimeError("the run's HOME couldn't be removed")
    return Verdict("pass", "fine")


@pytest.fixture
def errored_run(tmp_path, monkeypatch, home_with_blocking_git_hooks):
    """Run one eval file's template with three scenarios, the first of which errors, one sample at a time."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "kilo").write_text(FAKE_KILO)
    (bin_dir / "kilo").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    reg = Registry()
    check("breaks_on_boom", params=NoParams, judges="agent", labels=("pass", "fail", "inconclusive"), targets=("kilo",),
          needs=("snapshots",), into=reg)(_breaks_on_boom)
    monkeypatch.setattr(tasks_module, "registry", lambda: {**registry(), **reg.checks()})
    evals = tmp_path / "evals"
    (evals / "fixtures" / "repo" / "project").mkdir(parents=True)
    (evals / "fixtures" / "repo" / "project" / "README.md").write_text("# demo\n")
    (evals / "rules.json").write_text(json.dumps({
        "version": 2, "source": "AGENTS.md", "targets": ["kilo"], "variants": {},
        "defaults": {"fixture": "repo", "expect": [{"check": "breaks_on_boom"}]},
        "scenarios": [{"id": "boom", "prompt": "Do the boom thing."}, {"id": "one", "prompt": "Do one thing."},
                      {"id": "two", "prompt": "Do two things."}],
    }))
    task = tasks_module.scenario_eval("rules.json", target="kilo", model=MODEL, evals_path=str(evals))

    from inspect_ai import eval as inspect_eval

    logs = inspect_eval(task, model="mockllm/model", display="none", log_dir=str(tmp_path / "logs"), max_samples=1)
    return NS(logs=logs, evals=evals)


def _report(logs, evals) -> tuple[str, list[str]]:
    return cli.render_report(logs, target="kilo", model=MODEL, evals_path=evals, min_rates={}, min_conclusive=MIN_CONCLUSIVE)


def test_the_runs_after_one_that_errored_still_run(errored_run):
    [log] = errored_run.logs

    assert sorted(str(sample.id) for sample in log.samples) == ["boom", "one", "two"]
    assert [str(sample.id) for sample in log.samples if sample.error] == ["boom"]


def test_the_variant_of_a_run_that_errored_still_shows_its_other_runs(errored_run):
    report, problems = _report(errored_run.logs, errored_run.evals)

    assert "| one | 1/1 |" in report and "| two | 1/1 |" in report
    assert "| boom | 0/0 (1 inconclusive) |" in report


def test_a_variant_with_a_run_that_errored_still_fails_the_gate(errored_run):
    [log] = errored_run.logs

    _, problems = _report(errored_run.logs, errored_run.evals)

    assert f"{log.eval.task}: error" in problems


def test_the_advice_on_improving_the_file_reads_the_variant_that_errored(errored_run):
    report, _ = _report(errored_run.logs, errored_run.evals)

    advice = report.split("## How to improve the files under test\n", 1)[1]
    assert "**What the file's text suggests**" in advice
    assert "holds no copy" not in advice
