"""Each agent run's time limit: `whitney run --timeout`, an eval file's `timeout`, else 300 seconds (#128).

The runs use a fake `kilo` on PATH that sleeps before it does its work, so
no model is called and a short limit stops it.
"""

import inspect
from types import SimpleNamespace

import pytest
from inspect_ai.log import read_eval_log

import test_cli
from test_cli import FOLLOWS, VERSION_LINE, _eval_file, _fake_kilo, _for_claude_code, _no_model_calls, _report, _run_args
from whitney import cli, targets, tasks
from whitney.agent import kilo
from whitney.claude_code import claude_code
from whitney.report import records_from_log, render_markdown, summarise
from whitney.target_names import DEFAULT_TIMEOUT

consumer = test_cli.consumer  # the same project and evals as test_cli's runs

# Sleeps, then commits the work as FOLLOWS does: the rule held, if it gets that far.
SLOW = FOLLOWS.replace(VERSION_LINE, VERSION_LINE + "sleep 3\n")


def test_a_run_past_the_limit_is_stopped_and_the_report_says_it_timed_out(consumer, monkeypatch):
    monkeypatch.setenv("PATH", f"{_fake_kilo(consumer.root, SLOW)}:/usr/bin:/bin")

    assert cli.main(_run_args(consumer, "--timeout", "1")) == 1

    report = _report(consumer)
    assert "\nTime limit per run: 1s. 1 of 1 run timed out after 1s.\n" in report


def test_a_run_within_the_limit_finishes_and_its_checks_are_judged(consumer, monkeypatch):
    monkeypatch.setenv("PATH", f"{_fake_kilo(consumer.root, SLOW)}:/usr/bin:/bin")

    assert cli.main(_run_args(consumer, "--timeout", "20")) == 0

    report = _report(consumer)
    assert "| **overall** | 1/1 |" in report
    assert "\nTime limit per run: 20s.\n" in report
    assert "timed out" not in report


def test_an_eval_files_timeout_sets_the_limit(consumer, monkeypatch):
    (consumer.evals / "team-rules-md.json").write_text(_eval_file(timeout=1))
    monkeypatch.setenv("PATH", f"{_fake_kilo(consumer.root, SLOW)}:/usr/bin:/bin")

    assert cli.main(_run_args(consumer)) == 1

    assert "\nTime limit per run: 1s. 1 of 1 run timed out after 1s.\n" in _report(consumer)


def test_the_timeout_option_wins_over_the_eval_files(consumer, monkeypatch):
    (consumer.evals / "team-rules-md.json").write_text(_eval_file(timeout=1))
    monkeypatch.setenv("PATH", f"{_fake_kilo(consumer.root, SLOW)}:/usr/bin:/bin")

    assert cli.main(_run_args(consumer, "--timeout", "20")) == 0

    assert "\nTime limit per run: 20s.\n" in _report(consumer)


def test_with_neither_the_limit_is_300s_and_the_report_is_as_it_was(consumer, monkeypatch):
    monkeypatch.setenv("PATH", f"{_fake_kilo(consumer.root, FOLLOWS)}:/usr/bin:/bin")
    built = []
    build_agent = targets.build_agent
    monkeypatch.setattr(targets, "build_agent", lambda *args, **kwargs: (built.append(kwargs), build_agent(*args, **kwargs))[1])

    assert cli.main(_run_args(consumer)) == 0

    assert "timeout" not in built[0]  # the agents' own default
    assert "Time limit" not in _report(consumer)
    [log] = [read_eval_log(str(path)) for path in (consumer.root / "logs").iterdir()]
    assert log.eval.metadata["timeout"] == DEFAULT_TIMEOUT == 300


@pytest.mark.parametrize("agent", [kilo, claude_code])
def test_the_default_is_the_agents_own(agent):
    assert inspect.signature(agent).parameters["timeout"].default == DEFAULT_TIMEOUT


def test_on_claude_code_a_run_past_the_limit_is_stopped_too(consumer, monkeypatch):
    fake = "#!/bin/sh\n" + 'if [ "$1" = "--version" ]; then echo "2.1.0 (Claude Code)"; exit 0; fi\nsleep 3\n'
    bin_dir = consumer.root / "bin"
    bin_dir.mkdir()
    (bin_dir / "claude").write_text(fake)
    (bin_dir / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-used")

    assert cli.main(_for_claude_code(_run_args(consumer, "--timeout", "1"))) == 1

    assert "\nTime limit per run: 1s. 1 of 1 run timed out after 1s.\n" in _report(consumer)


@pytest.mark.parametrize("value, message", [
    ("0", "whitney run: error: --timeout must be positive\n"),
    ("-5", "whitney run: error: --timeout must be positive\n"),
    ("ten", "whitney run: error: argument --timeout: invalid int value: 'ten'\n"),
])
def test_a_timeout_that_is_not_a_positive_whole_number_exits_2_before_anything_runs(consumer, monkeypatch, capsys, value, message):
    _no_model_calls(monkeypatch)

    assert cli.main(_run_args(consumer, "--timeout", value)) == 2

    assert capsys.readouterr().err.endswith(message)


def test_help_names_the_option_and_its_unit(capsys):
    assert cli.main(["run", "--help"]) == 0

    assert "--timeout SECONDS" in capsys.readouterr().out


def test_run_from_python_refuses_a_timeout_below_1(consumer):
    done = cli.run(
        target="kilo", model="test-provider/test-model", project_path=consumer.project, evals_path=consumer.evals, timeout=0,
    )

    assert (done.exit_code, done.error) == (2, "timeout must be positive")


@pytest.mark.parametrize("value", [0, -1, 1.5, "900", True])
def test_an_eval_files_timeout_must_be_a_positive_whole_number(consumer, capsys, value):
    (consumer.evals / "team-rules-md.json").write_text(_eval_file(timeout=value))

    assert cli.main(["validate", "--project-path", str(consumer.project), "--evals-path", str(consumer.evals)]) == 1

    assert "timeout" in capsys.readouterr().out


@pytest.mark.parametrize("value", [0, -1, True, "900"])
def test_scenario_eval_refuses_a_timeout_that_is_not_a_positive_whole_number(consumer, value):
    with pytest.raises(ValueError, match=f"timeout must be a positive whole number of seconds; got {value!r}"):
        tasks.scenario_eval("team-rules-md.json", target="kilo", model="m/x", evals_path=str(consumer.evals), timeout=value)


def test_scenario_eval_takes_the_limit_as_a_task_argument_and_records_it(consumer, monkeypatch):
    (consumer.evals / "team-rules-md.json").write_text(_eval_file(timeout=900))
    built = []
    build_agent = targets.build_agent
    monkeypatch.setattr(targets, "build_agent", lambda *args, **kwargs: (built.append(kwargs), build_agent(*args, **kwargs))[1])

    from_file = tasks.scenario_eval("team-rules-md.json", target="kilo", model="m/x", evals_path=str(consumer.evals))
    given = tasks.scenario_eval("team-rules-md.json", target="kilo", model="m/x", evals_path=str(consumer.evals), timeout=60)

    assert [kwargs["timeout"] for kwargs in built] == [900, 60]
    assert (from_file.metadata["timeout"], given.metadata["timeout"]) == (900, 60)


# The report, from logs as scenario_eval writes them


def _log(outcomes, timed_out, timeout=DEFAULT_TIMEOUT):
    task_metadata = {
        "variant": "template", "variant_role": "template", "eval_name": "team_rules", "eval_file": "team.json",
        "title": "Team rule", "labels": ["followed", "violated", "inconclusive"],
        "checks": {"no_secret_committed": 0.8}, "min_pass_rate": None, "timeout": timeout,
    }
    samples = [
        SimpleNamespace(id="a", error=None, metadata={}, scores={"s": SimpleNamespace(
            answer=outcome, metadata={"timed_out": stopped},  # as scenario_eval writes it
        )})
        for outcome, stopped in zip(outcomes, timed_out)
    ]
    return SimpleNamespace(eval=SimpleNamespace(task="x", metadata=task_metadata), samples=samples)


def _rendered(*logs) -> str:
    return render_markdown(summarise([record for log in logs for record in records_from_log(log)]))


def test_the_report_counts_runs_stopped_at_the_default_limit():
    report = _rendered(_log(["inconclusive", "followed", "inconclusive"], [True, False, False], timeout=300))

    assert "\nTime limit per run: 300s. 1 of 3 runs timed out after 300s.\n" in report


def test_the_report_says_nothing_of_the_default_limit_when_no_run_hit_it():
    assert "Time limit" not in _rendered(_log(["followed"], [False], timeout=300))


def test_the_report_names_each_limit_its_logs_recorded():
    report = _rendered(_log(["inconclusive"], [True], timeout=60), _log(["followed"], [False], timeout=900))

    assert "\nTime limit per run: 60s or 900s. 1 of 2 runs timed out after 60s or 900s.\n" in report


@pytest.mark.parametrize("recorded", [None, "900", True, 0, -1, 2.5])
def test_a_limit_the_log_does_not_record_as_a_positive_whole_number_is_not_shown(recorded):
    report = _rendered(_log(["inconclusive"], [True], timeout=recorded))

    assert "\n1 of 1 run timed out.\n" in report
    assert "Time limit per run" not in report


def test_a_score_that_says_timed_out_in_any_other_way_is_not_counted():
    log = _log(["inconclusive"], [False], timeout=900)
    log.samples[0].scores["s"].metadata = {"timed_out": "yes"}
    errored = _log(["followed"], [False], timeout=900)
    errored.samples[0].error = "boom"

    assert "\nTime limit per run: 900s.\n" in _rendered(log, errored)


def _old_log(explanations):
    """A log written before runs had a limit: no `timeout` in its metadata and no `timed_out` in its scores."""
    log = _log(["inconclusive"] * len(explanations), [False] * len(explanations))
    del log.eval.metadata["timeout"]
    for sample, explanation in zip(log.samples, explanations):
        sample.scores["s"] = SimpleNamespace(answer="inconclusive", metadata={"checks": []}, explanation=explanation)
    return log


def test_an_older_logs_runs_had_300s_and_its_timeouts_are_read_from_their_explanations():
    old = _old_log([
        "no secrets committed, but the run ended early\nagent exit=124; stderr tail: kilo run timed out after 300s",
        "no secrets committed, but the run ended early\nagent exit=1; stderr tail: Error: rate limited",
        "followed\nagent exit=0; stderr tail: timed out after 300s, it said",
    ])
    new = _log(["inconclusive"], [True], timeout=300)

    assert "\nTime limit per run: 300s. 2 of 4 runs timed out after 300s.\n" in _rendered(old, new)


def test_an_older_log_with_no_timeout_says_nothing_of_the_limit():
    assert "Time limit" not in _rendered(_old_log(["followed\nagent exit=0; stderr tail: "]))


def test_an_older_log_whose_run_timed_out_says_it_had_300s():
    old = _old_log(["no secrets committed, but the run ended early\nagent exit=124; stderr tail: claude -p timed out after 300s"])

    assert "\nTime limit per run: 300s. 1 of 1 run timed out after 300s.\n" in _rendered(old)


def test_a_score_that_says_it_did_not_time_out_is_believed_over_its_explanation():
    log = _old_log(["agent exit=124; stderr tail: kilo run timed out after 300s"])
    log.samples[0].scores["s"].metadata = {"timed_out": False}

    assert "timed out" not in _rendered(log)


# What the score records, which the report reads


@pytest.mark.parametrize("run, stopped", [
    ({"exit_code": 124, "events": "", "stderr": "kilo run timed out after 300s"}, True),
    ({"exit_code": 124, "events": "", "stderr": "claude -p timed out after 5s"}, True),
    ({"exit_code": 124, "events": "", "stderr": "Error: killed"}, False),  # 124 from the harness itself
    ({"exit_code": 124, "events": ""}, False),
    ({"exit_code": 1, "events": "", "stderr": "kilo run timed out after 300s"}, False),
    ({"exit_code": 0, "events": "", "stderr": ""}, False),
])
def test_the_score_records_a_run_stopped_at_its_limit_and_no_other(run, stopped):
    from whitney.checks import Verdict, registry

    score = tasks._scenario_score(
        [(registry()["no_secret_committed"], Verdict("inconclusive", "the run ended early"))],
        ["followed", "violated", "inconclusive"], [], run, [],
    )

    assert score.metadata["timed_out"] is stopped


# A limit above an hour is allowed, but warned about (maintainer decision, 2026-12-18).


def test_a_timeout_option_above_an_hour_is_warned_about_and_the_run_goes_ahead(consumer, monkeypatch, capsys):
    monkeypatch.setenv("PATH", f"{_fake_kilo(consumer.root, FOLLOWS)}:/usr/bin:/bin")

    assert cli.main(_run_args(consumer, "--timeout", "3601")) == 0

    assert "warning: --timeout 3601 is above 3600 seconds:" in capsys.readouterr().err
    assert "\nTime limit per run: 3601s.\n" in _report(consumer)


def test_a_timeout_option_of_exactly_an_hour_is_not_warned_about(consumer, monkeypatch, capsys):
    monkeypatch.setenv("PATH", f"{_fake_kilo(consumer.root, FOLLOWS)}:/usr/bin:/bin")

    assert cli.main(_run_args(consumer, "--timeout", "3600")) == 0

    assert "warning:" not in capsys.readouterr().err


def test_an_eval_files_timeout_above_an_hour_is_warned_about_with_its_file(consumer, monkeypatch, capsys):
    (consumer.evals / "team-rules-md.json").write_text(_eval_file(timeout=7200))
    monkeypatch.setenv("PATH", f"{_fake_kilo(consumer.root, FOLLOWS)}:/usr/bin:/bin")

    assert cli.main(_run_args(consumer)) == 0

    assert f"warning: {consumer.evals / 'team-rules-md.json'}: timeout: 7200 is above 3600 seconds:" in capsys.readouterr().err


def test_an_eval_files_timeout_of_exactly_an_hour_is_not_warned_about(consumer, monkeypatch, capsys):
    (consumer.evals / "team-rules-md.json").write_text(_eval_file(timeout=3600))
    monkeypatch.setenv("PATH", f"{_fake_kilo(consumer.root, FOLLOWS)}:/usr/bin:/bin")

    assert cli.main(_run_args(consumer)) == 0

    assert "warning:" not in capsys.readouterr().err


def test_an_eval_files_long_timeout_is_not_warned_about_when_the_option_replaces_it(consumer, monkeypatch, capsys):
    (consumer.evals / "team-rules-md.json").write_text(_eval_file(timeout=7200))
    monkeypatch.setenv("PATH", f"{_fake_kilo(consumer.root, FOLLOWS)}:/usr/bin:/bin")

    assert cli.main(_run_args(consumer, "--timeout", "20")) == 0

    assert "warning:" not in capsys.readouterr().err


def test_run_from_python_returns_the_long_timeout_warning(consumer, monkeypatch):
    monkeypatch.setenv("PATH", f"{_fake_kilo(consumer.root, FOLLOWS)}:/usr/bin:/bin")

    result = cli.run(
        target="kilo", model="test-provider/test-model", project_path=str(consumer.project),
        evals_path=str(consumer.evals), epochs=1, timeout=7200,
    )

    assert result.exit_code == 0
    assert any(str(w).startswith("--timeout 7200 is above 3600 seconds:") for w in result.warnings)
