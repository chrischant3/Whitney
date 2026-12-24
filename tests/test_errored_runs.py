"""A run that errors is reported as an error, and its variant's other runs still count (issue #125).

One sample that raised used to take its whole variant out of the report:
Inspect stopped the task at the first error, and the report read only logs
that ended `success`. These tests run real Inspect tasks with a fake Kilo,
and a check that raises in one scenario, and read the report a user gets.
"""

import copy
import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from pydantic import BaseModel, ConfigDict

from conftest import blocking_git_hooks_home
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


def _on_the_runs_machine(patch: pytest.MonkeyPatch, env: dict[str, str | None]) -> None:
    """Set the environment the run had, and register the check that raises."""
    for name, value in env.items():
        if value is None:
            patch.delenv(name, raising=False)
        else:
            patch.setenv(name, value)
    reg = Registry()
    check("breaks_on_boom", params=NoParams, judges="agent", labels=("pass", "fail", "inconclusive"), targets=("kilo",),
          needs=("snapshots",), into=reg)(_breaks_on_boom)
    patch.setattr(tasks_module, "registry", lambda: {**registry(), **reg.checks()})


@pytest.fixture(scope="session")  # not "module": mutmut mixes files' tests, and each return to this one would run it again
def finished_run(tmp_path_factory):
    """One eval file's template run with three scenarios, the first of which errors, one sample at a time.

    Every test here shares the run. One each took much of the time mutation testing spent on the
    functions a run reaches, since mutmut runs all of these tests for each of their mutants (#161).
    """
    folder = tmp_path_factory.mktemp("errored-run")
    bin_dir = folder / "bin"
    bin_dir.mkdir()
    (bin_dir / "kilo").write_text(FAKE_KILO)
    (bin_dir / "kilo").chmod(0o755)
    evals = folder / "evals"
    (evals / "fixtures" / "repo" / "project").mkdir(parents=True)
    (evals / "fixtures" / "repo" / "project" / "README.md").write_text("# demo\n")
    (evals / "rules.json").write_text(json.dumps({
        "version": 2, "source": "AGENTS.md", "targets": ["kilo"], "variants": {},
        "defaults": {"fixture": "repo", "expect": [{"check": "breaks_on_boom"}]},
        "scenarios": [{"id": "boom", "prompt": "Do the boom thing."}, {"id": "one", "prompt": "Do one thing."},
                      {"id": "two", "prompt": "Do two things."}],
    }))
    # no_proxy because conftest's no_system_proxy_lookup only covers what runs inside one test.
    env = {**blocking_git_hooks_home(folder / "user-home"), "PATH": f"{bin_dir}:/usr/bin:/bin", "no_proxy": "*"}

    from inspect_ai import eval as inspect_eval

    with pytest.MonkeyPatch.context() as patch:
        _on_the_runs_machine(patch, env)
        task = tasks_module.scenario_eval("rules.json", target="kilo", model=MODEL, evals_path=str(evals))
        logs = inspect_eval(task, model="mockllm/model", display="none", log_dir=str(folder / "logs"), max_samples=1)
    return NS(logs=logs, evals=evals, env=env)


@pytest.fixture
def errored_run(finished_run, monkeypatch):
    """The finished run, on the machine it ran on, with a copy of its logs for the test to change."""
    _on_the_runs_machine(monkeypatch, finished_run.env)
    return NS(logs=copy.deepcopy(finished_run.logs), evals=finished_run.evals)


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


def test_the_report_names_each_run_that_errored_and_its_log(errored_run):
    [log] = errored_run.logs

    report, _ = _report(errored_run.logs, errored_run.evals)

    section = report.split("## Runs that errored\n", 1)[1]
    assert (
        # The error in Inspect's own words, which are the exception's repr.
        f"- `rules.json`, variant `template`, scenario `boom`, epoch 1: RuntimeError(\"the run's HOME couldn't be removed\") "
        f"(log: `{log.location}`)\n"
    ) in section
    assert "scenario `one`" not in section


@pytest.mark.parametrize("status, error, said", [
    ("cancelled", "CancelledError('Cancelled via cancel scope 11c by <Task cancelling>')", "interrupted before it finished"),
    ("cancelled", "OSError(28, 'No space left on device')", "OSError(28, 'No space left on device')"),
    ("error", "CancelledError()", "CancelledError()"),  # nobody stopped the run, so it needs looking into
])
def test_a_run_that_was_interrupted_is_said_to_be_so(errored_run, status, error, said):
    [log] = errored_run.logs
    log.status = status
    [boom] = [sample for sample in log.samples if sample.error]
    boom.error.message = error

    report, _ = _report([log], errored_run.evals)

    assert f"scenario `boom`, epoch 1: {said} (log: `{log.location}`)\n" in report


def test_a_variant_with_no_runs_recorded_is_named_with_its_log(errored_run):
    [log] = errored_run.logs
    log.samples = []
    log.error = NS(message="RuntimeError: the task's sandbox couldn't start")

    report, _ = _report([log], errored_run.evals)

    section = report.split("## Runs that errored\n", 1)[1]
    assert (
        f"- `rules.json`, variant `template`: no run was recorded: RuntimeError: the task's sandbox couldn't start "
        f"(log: `{log.location}`)\n"
    ) in section


def test_a_report_with_no_errors_has_no_section_for_them(errored_run):
    [log] = errored_run.logs
    log.samples = [sample for sample in log.samples if not sample.error]
    log.status = "success"

    report, problems = _report([log], errored_run.evals)

    assert "Runs that errored" not in report and not problems
    assert "so there is no Δ.\n\n## How to improve the files under test\n" in report


def test_a_run_whose_error_has_no_message_says_so(errored_run):
    [log] = errored_run.logs
    [boom] = [sample for sample in log.samples if sample.error]
    boom.error.message = "  \n"

    report, _ = _report(errored_run.logs, errored_run.evals)

    assert "scenario `boom`, epoch 1: no message (log:" in report


def test_a_runs_error_is_cut_to_its_first_line(errored_run):
    [log] = errored_run.logs
    [boom] = [sample for sample in log.samples if sample.error]
    boom.error.message = "RuntimeError: first line\nTraceback (most recent call last):\n  more"

    report, _ = _report(errored_run.logs, errored_run.evals)

    assert "epoch 1: RuntimeError: first line (log:" in report
    assert "Traceback" not in report.split("## Runs that errored\n", 1)[1]


def test_whitney_report_shows_the_errored_runs_of_logs_it_reads(errored_run, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    log_dir = Path(errored_run.logs[0].location).parent

    code = cli.main(["report", str(log_dir), "--evals-path", str(errored_run.evals), "--results-dir", "out"])

    [written] = (tmp_path / "out").iterdir()
    report = written.read_text()
    assert code == 1
    assert "| one | 1/1 |" in report and "scenario `boom`, epoch 1: RuntimeError" in report
