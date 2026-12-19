"""`cli.run` takes a `Path` wherever its signature says `str | Path`, and behaves as it does with a string (#156).

Uses test_run_timeout's fake `kilo` on PATH, so no model is called.
"""

import pytest

import test_cli
from test_cli import FOLLOWS, _fake_kilo
from whitney import cli

consumer = test_cli.consumer  # the same project and evals as test_cli's runs


def _run(consumer, monkeypatch, name, as_path):
    """`cli.run` once, with the folders it is given as Paths or as strings, writing under `name`."""
    monkeypatch.setenv("PATH", f"{_fake_kilo(consumer.root, FOLLOWS)}:/usr/bin:/bin")
    kind = (lambda p: p) if as_path else str
    return cli.run(
        target="kilo", model="test-provider/test-model", epochs=1,
        project_path=kind(consumer.project), evals_path=kind(consumer.evals),
        log_dir=kind(consumer.root / name / "logs"), results_dir=kind(consumer.root / name / "results"),
    )


def test_run_given_paths_finishes_as_it_does_given_strings(consumer, monkeypatch):
    with_strings = _run(consumer, monkeypatch, "strings", as_path=False)
    with_paths = _run(consumer, monkeypatch, "paths", as_path=True)

    assert (with_paths.exit_code, with_paths.error) == (with_strings.exit_code, with_strings.error) == (0, None)
    assert with_paths.report_path.parent == consumer.root / "paths" / "results"
    assert with_paths.report_path.name.startswith(with_strings.report_path.name.split("_20")[0] + "_")  # same <target>_<model>, not the second
    assert with_paths.report_path.is_file()
    assert any((consumer.root / "paths" / "logs").iterdir())


def test_run_given_a_path_for_constraints_finishes_as_it_does_given_a_string(consumer, monkeypatch):
    constraints = consumer.root / "constraints.md"
    constraints.write_text("# Constraints\n")
    monkeypatch.setenv("PATH", f"{_fake_kilo(consumer.root, FOLLOWS)}:/usr/bin:/bin")

    results = [
        cli.run(
            target="kilo", model="test-provider/test-model", epochs=1, project_path=consumer.project,
            evals_path=consumer.evals, constraints=value,
            log_dir=consumer.root / name / "logs", results_dir=consumer.root / name / "results",
        )
        for name, value in (("s", str(constraints)), ("p", constraints))
    ]

    assert [(r.exit_code, r.error) for r in results] == [(results[0].exit_code, results[0].error)] * 2
