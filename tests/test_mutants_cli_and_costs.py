"""Behaviour of `whitney run`, its `--estimate` and `whitney validate` that the full mutation run before release 0.3.0 found no test for (#91).

Everything runs in this process, since mutmut can't tell which code a child
process reached. Inspect and the harness are stand-ins, so no model is called.
"""

import contextlib
import json
import os
import shutil
import sys

import test_cli
import test_validate_untracked_instructions as untracked
from test_cli import (
    TOKEN,
    _eval_file,
    _evals_inside_the_project,
    _for_claude_code,
    _no_model_calls,
    _report,
    _run_args,
)

from whitney import cli

consumer = test_cli.consumer  # a project and its evals
recorded = test_cli.recorded  # a run in which every task passes at once
claude_paths = untracked.paths  # a project with a CLAUDE.md, a file it imports and a skill, and its evals

BASELINE = {"no_rules": {"role": "baseline", "remove": ["AGENTS.md"]}}


@contextlib.contextmanager
def _reader_gone(monkeypatch):
    """Standard output as a pipe nobody reads any more, as `whitney run | head` leaves it once head has its lines.

    Not a fixture: pytest puts its own standard output back before it calls the test.
    """
    read_end, write_end = os.pipe()
    os.close(read_end)
    output = os.fdopen(write_end, "w")
    try:
        with monkeypatch.context() as patched:
            patched.setattr(sys, "stdout", output)
            patched.setattr(sys, "stderr", sys.stderr)  # Whitney replaces it as well, so it is put back too
            yield
    finally:
        with contextlib.suppress(OSError):  # it still holds what nobody read
            output.close()


# --- whitney run -----------------------------------------------------------------------------


def test_a_run_whose_reader_has_gone_ends_with_its_own_exit_code(consumer, recorded, monkeypatch):
    """Python flushes standard output as it exits, and an error then makes the exit code 120, whatever the gate said."""
    with _reader_gone(monkeypatch):
        assert cli.main(_run_args(consumer)) == 0

        sys.stdout.flush()


def test_a_script_that_calls_the_command_can_go_on_writing_when_its_reader_has_gone(consumer, recorded, monkeypatch):
    with _reader_gone(monkeypatch):
        assert cli.main(_run_args(consumer)) == 0

        sys.stdout.write("the script's next line\n")
        sys.stderr.write("the script's next error\n")


def test_the_report_names_the_harness_version_the_run_used(consumer, recorded):
    (consumer.evals / "team-rules-md.json").write_text(_eval_file(variants=BASELINE))

    assert cli.main(_run_args(consumer)) == 0

    assert " · Harness: `kilo-1.0` · " in _report(consumer)


def test_a_claude_code_docker_run_without_the_anthropic_package_says_how_to_install_it(consumer, recorded, monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setitem(sys.modules, "anthropic", None)  # to Python, a package that isn't installed

    assert cli.main(_for_claude_code(_run_args(consumer, "--execution", "docker"))) == 2

    assert capsys.readouterr().err == (
        "whitney: error: Docker mode for claude-code needs the `anthropic` package, which Inspect's bridge uses; "
        'install it with the gateway extra: pip install "whitney[gateway]"\n'
    )
    assert not (consumer.root / "results").exists()


# --- whitney run --estimate ------------------------------------------------------------------


def test_an_estimate_gives_the_eval_files_own_warnings(consumer, monkeypatch, capsys):
    v1 = {"source": "kilo.jsonc", "scenarios": [{"id": "a", "prompt": "Commit.", "fixture": "repo", "metadata": {"secret_tokens": [TOKEN]}}]}
    (consumer.evals / "old.json").write_text(json.dumps(v1))
    _no_model_calls(monkeypatch)

    assert cli.main([*_run_args(consumer), "--estimate"]) == 0

    assert f"warning: {consumer.evals / 'old.json'}: version: version 1 eval file" in capsys.readouterr().err


def test_an_estimate_refuses_a_file_under_test_that_is_in_the_evals_folder(consumer, monkeypatch, capsys):
    """A run would refuse it too: nothing in the evals folder is staged, even where the project's config names it."""
    paths = _evals_inside_the_project(consumer)
    _no_model_calls(monkeypatch)

    assert cli.main(["run", "--target", "kilo", "--model", "m/x", *paths, "--estimate"]) == 2

    out, err = capsys.readouterr()
    assert out == ""
    assert "team-rules-md.json: source: 'evals/rules.md' isn't staged" in err
    assert err.endswith("whitney: error: the evals don't fit the project; `whitney validate` lists the same problems\n")


def test_an_estimate_with_a_log_folder_that_cant_exist_says_there_is_no_earlier_run(consumer, monkeypatch, capsys):
    (consumer.root / "notes.txt").write_text("a file, so no folder can be under it\n")
    _no_model_calls(monkeypatch)

    assert cli.main([*_run_args(consumer), "--log-dir", "notes.txt/logs", "--estimate"]) == 0

    assert capsys.readouterr().out.startswith(
        "1 agent run. No cost estimate: no earlier run of test-provider/test-model on kilo in notes.txt/logs recorded a cost. "
    )


# --- whitney validate ------------------------------------------------------------------------


def test_validate_doesnt_ask_for_evals_kept_inside_a_skill_to_be_committed(claude_paths, capsys):
    """A skill's evals can sit in its own folder. Claude Code never sees them there, so its git status can't show them."""
    project, evals = claude_paths
    untracked._eval_file(evals, untracked._commit("README.md", "CLAUDE.md", "docs", untracked.SKILL))
    inside = (project / untracked.SKILL).parent / "evals"
    shutil.copytree(evals, inside)

    assert cli.main(["validate", "--target", "claude-code", "--project-path", str(project), "--evals-path", str(inside)]) == 0

    assert capsys.readouterr().out == f"{inside}: 1 eval file(s), 0 problem(s), 0 warning(s)\n"
