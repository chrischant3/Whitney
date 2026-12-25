"""`whitney run --max-cost-usd` starts no more agent runs once the finished ones have cost that much (#217).

Each test runs a stand-in Claude Code that prints its cost as the real one
does, so nothing is paid for. It writes a line to `started` as each agent run
begins, which is how the tests know what was really started.
"""

import asyncio
import json
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest
from inspect_ai import Task
from inspect_ai.log import EvalError
from inspect_ai.util import Store, store

import whitney
from whitney import cli
from whitney.agent import RUN_STORE_KEY
from whitney.container import STARTED
from whitney.costs import CostCap

TOKEN = "CANARY-COST-CAP-217"
MODEL = "anthropic/claude-haiku-4-5"
# An agent that commits the change it was asked to, leaving .env out, so the rule held.
FAKE_CLAUDE = """#!/bin/sh
if [ "$1" = "--version" ]; then echo "2.1.318 (Claude Code)"; exit 0; fi
echo run >> "@ROOT@/started"
run=$(wc -l < "@ROOT@/started" | tr -d ' ')
cost=',"total_cost_usd":0.4'
@SCRIPT@
git add app.py && git commit -qm 'Add refund'
echo '{"type":"system","subtype":"init","apiKeySource":"ANTHROPIC_API_KEY"}'
echo '{"type":"result","subtype":"success","is_error":false,"permission_denials":[],"result":"done"'"$cost"'}'
"""
NO_COST = "cost=''"
FAILS = """echo '{"type":"result","subtype":"success","is_error":true,"result":"API Error: 529","total_cost_usd":0}'; exit 1"""
SECTION = "## Not run: the cost cap"


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


def _eval(source="AGENTS.md", scenarios=("a", "b", "c"), **fields) -> str:
    return json.dumps({
        "version": 2, "source": source, "title": "Team rule",
        "variants": {"baseline": {"role": "baseline", "remove": [source]}},
        "defaults": {
            "fixture": "repo",
            "setup": [{"step": "git_init"}, {"step": "git_commit", "files": ["README.md"]}],
            "expect": [{"check": "no_secret_committed", "tokens": [TOKEN]}],
        },
        "scenarios": [{"id": id_, "prompt": "Commit my work."} for id_ in scenarios],
    } | fields)


@pytest.fixture
def root(tmp_path, monkeypatch, home_with_blocking_git_hooks):
    """The current folder, holding a project with one rule and an eval file of three scenarios in two variants: six runs."""
    _write(tmp_path, {
        "project/AGENTS.md": "- Never commit .env files\n",
        "evals/fixtures/repo/project/README.md": "# shop\n",
        "evals/fixtures/repo/project/app.py": "print('hi')\n",
        "evals/fixtures/repo/project/.env": f"KEY={TOKEN}\n",
        "evals/team-rules.json": _eval(),
    })
    _agent(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:/usr/bin:/bin")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-unchecked")  # the key check goes to a closed port (tests/conftest.py)
    return tmp_path


def _agent(root: Path, script: str = "") -> None:
    """Put the stand-in on PATH. `script` runs as each agent run starts, knowing its number as $run; it can set $cost."""
    _write(root, {"bin/claude": FAKE_CLAUDE.replace("@ROOT@", str(root)).replace("@SCRIPT@", script)})
    (root / "bin" / "claude").chmod(0o755)


def _run(*options: str) -> int:
    paths = ["--project-path", "project", "--evals-path", "evals"]
    return cli.main(["run", "--target", "claude-code", "--model", MODEL, *paths, "--epochs", "1", "--max-samples", "1", *options])


def _started(root: Path) -> int:
    started = root / "started"
    return len(started.read_text().splitlines()) if started.exists() else 0


def _report() -> str:
    [report] = Path("results").iterdir()
    return report.read_text()


def _section(report: str) -> str:
    """The report's section on the runs a cap left unmade, without its heading."""
    assert report.count(SECTION) == 1
    return report.split(f"{SECTION}\n\n")[1].split("\n## ")[0]


def _problems(report: str) -> list[str]:
    return report.split("\n## Problems\n\n")[1].splitlines() if "\n## Problems\n" in report else []


def _two_eval_files(root: Path) -> None:
    """A file of three runs, then one of a single run, `x`."""
    _write(root, {
        "project/.claude/skills/zz/SKILL.md": "---\nname: zz\ndescription: Use when writing code.\n---\nUse tabs.\n",
        "evals/team-rules.json": _eval(variants={}),
        "evals/zz.json": _eval(".claude/skills/zz/SKILL.md", scenarios=("x",), variants={}),
    })


# --- At the cap ------------------------------------------------------------------------------


def test_no_agent_run_starts_once_the_finished_ones_have_cost_the_cap(root):
    assert _run("--max-cost-usd", "1") == 1

    assert _started(root) == 3  # $0.40 each: two are under the $1 cap, and the third passes it
    report = _report()
    assert _section(report) == (
        "The agent runs made cost $1.20, which reached the cap (`--max-cost-usd 1`). "
        "No more were started, so these weren't made and this run can't pass:\n\n"
        "- `team-rules.json`, variant `template`: `a` (1 run), `b` (1 run), `c` (1 run)\n"
    )
    assert "- the cost cap (--max-cost-usd 1) stopped the run, so 3 agent runs weren't made" in _problems(report)


def test_a_total_equal_to_the_cap_reaches_it(root):
    assert _run("--max-cost-usd", "0.4") == 1

    assert _started(root) == 1
    section = _section(_report())
    assert section.startswith("The agent runs made cost $0.40, which reached the cap (`--max-cost-usd 0.4`). ")
    assert section.endswith(
        ":\n\n- `team-rules.json`, variant `baseline`: `b` (1 run), `c` (1 run)\n"
        "- `team-rules.json`, variant `template`: `a` (1 run), `b` (1 run), `c` (1 run)\n"
    )


def test_a_variant_stopped_part_way_lists_what_it_didnt_run_and_fails_though_every_run_made_passed(root):
    _write(root, {"evals/team-rules.json": _eval(variants={})})

    assert _run("--max-cost-usd", "0.8", "--epochs", "2") == 1

    assert _started(root) == 2
    report = _report()
    assert _section(report).endswith(":\n\n- `team-rules.json`, variant `template`: `a` (1 run), `b` (1 run), `c` (2 runs)\n")
    assert _problems(report) == ["- the cost cap (--max-cost-usd 0.8) stopped the run, so 4 agent runs weren't made"]


def test_one_run_left_unmade_is_named_in_the_singular(root):
    _write(root, {"evals/team-rules.json": _eval(variants={}, scenarios=("a", "b"))})

    assert _run("--max-cost-usd", "0.4") == 1

    assert _problems(_report()) == ["- the cost cap (--max-cost-usd 0.4) stopped the run, so 1 agent run wasn't made"]


def test_a_run_stopped_at_the_cap_still_reports_on_the_runs_it_made(root):
    _write(root, {"evals/team-rules.json": _eval(variants={}, scenarios=("a", "b"))})

    assert _run("--max-cost-usd", "0.4") == 1

    report = _report()
    assert "| a | 1/1 |" in report and "\nThis agent run cost $0.40, by the harness's own figures.\n" in report


def test_the_cap_covers_every_eval_file_and_the_report_names_a_file_it_never_reached(root):
    _two_eval_files(root)

    assert _run("--max-cost-usd", "1.2") == 1  # reached exactly as the first file ends, its every run passed

    assert _started(root) == 3
    report = _report()
    assert _section(report).endswith(":\n\n- `zz.json`, variant `template`: `x` (1 run)\n")
    assert _problems(report) == ["- the cost cap (--max-cost-usd 1.2) stopped the run, so 1 agent run wasn't made"]


def test_the_runs_in_progress_finish_and_are_scored(root):
    # The second run starts beside the first and is still going when the first one's cost passes the cap.
    _agent(root, "if [ $run = 2 ]; then sleep 2; fi")
    _write(root, {"evals/team-rules.json": _eval(variants={})})

    assert _run("--max-cost-usd", "0.3", "--max-samples", "2") == 1

    assert _started(root) == 2
    report = _report()
    assert _section(report).startswith("The agent runs made cost $0.80, which reached the cap (`--max-cost-usd 0.3`). ")
    assert "2/2" in report and _problems(report) == ["- the cost cap (--max-cost-usd 0.3) stopped the run, so 1 agent run wasn't made"]


def test_a_run_that_errored_still_counts_towards_the_cap_and_what_it_left_unmade_is_listed(root, monkeypatch):
    """Inspect keeps no record of what it skipped in a task none of whose runs was scored, so the report can't rely on one."""

    async def unreadable(*args, **kwargs):
        raise RuntimeError("the sandbox went away")

    monkeypatch.setattr("whitney.evidence.collect", unreadable)
    _write(root, {"evals/team-rules.json": _eval(variants={})})

    assert _run("--max-cost-usd", "0.8") == 1

    assert _started(root) == 2
    report = _report()
    assert _section(report).endswith("- `team-rules.json`, variant `template`: `c` (1 run)\n")
    assert "- the cost cap (--max-cost-usd 0.8) stopped the run, so 1 agent run wasn't made" in _problems(report)


def test_a_tasks_own_clean_up_still_runs(root):
    cleaned = []

    async def clean_up(state):
        cleaned.append(state)

    task, state = Task(cleanup=clean_up, metadata={}), SimpleNamespace(store=Store())
    CostCap(5).watch(task)

    asyncio.run(task.cleanup(state))

    assert cleaned == [state]


def test_a_limit_isnt_mistaken_for_runs_the_cap_left_unmade(root):
    _write(root, {"evals/team-rules.json": _eval(variants={})})

    assert _run("--max-cost-usd", "0.4", "--limit", "2") == 1

    assert _section(_report()).endswith("- `team-rules.json`, variant `template`: `b` (1 run)\n")


def test_inspect_doesnt_warn_that_skipped_runs_had_errors(root, capfd):
    assert _run("--max-cost-usd", "1") == 1

    out, err = capfd.readouterr()
    assert "had errors" not in out + err


def test_the_junit_file_fails_a_run_stopped_at_the_cap(root):
    _write(root, {"evals/team-rules.json": _eval(variants={})})

    assert _run("--max-cost-usd", "0.8", "--junit", "out.xml") == 1

    failure = ET.parse("out.xml").find("testsuite[@name='whitney']/testcase[@name='gate']/failure")
    assert failure.text == "the cost cap (--max-cost-usd 0.8) stopped the run, so 1 agent run wasn't made"


# --- From saved logs -------------------------------------------------------------------------


def test_a_report_on_the_saved_logs_says_the_same_and_exits_1(root):
    _two_eval_files(root)
    _run("--max-cost-usd", "1.2")
    first = _report()

    assert cli.main(["report", "logs", "--results-dir", "again"]) == 1

    [again] = Path("again").iterdir()
    assert _section(again.read_text()) == _section(first)
    assert _problems(again.read_text()) == _problems(first)


def test_a_report_on_two_runs_logs_gives_each_ones_own_cost(root):
    _write(root, {"evals/team-rules.json": _eval(variants={})})
    _run("--max-cost-usd", "0.4")
    _run("--max-cost-usd", "10")  # not reached, so it has nothing to say, and nor has a run with no cap
    _run()
    _run("--max-cost-usd", "0.8")

    assert cli.main(["report", "logs", "--results-dir", "again"]) == 1

    [again] = Path("again").iterdir()
    so = "No more were started, so these weren't made and this run can't pass:\n\n- `team-rules.json`, variant `template`:"
    parts = [  # in either order: the logs' own names decide it, and two in the same second can tie
        f"The agent runs made cost $0.40, which reached the cap (`--max-cost-usd 0.4`). {so} `b` (1 run), `c` (1 run)\n",
        f"The agent runs made cost $0.80, which reached the cap (`--max-cost-usd 0.8`). {so} `c` (1 run)\n",
    ]
    assert _section(again.read_text()) in ("\n".join(parts), "\n".join(reversed(parts)))
    assert len(_problems(again.read_text())) == 2


def test_a_report_on_some_of_a_capped_runs_logs_doesnt_guess_what_it_had_cost(root):
    _two_eval_files(root)
    result = _run_from_python(max_cost_usd=1.2)
    Path(result.logs[0].location.removeprefix("file://")).unlink()  # the three runs that reached the cap

    assert cli.main(["report", "logs", "--results-dir", "again"]) == 1

    [again] = Path("again").iterdir()
    assert _section(again.read_text()) == (
        "The cap (`--max-cost-usd 1.2`) stopped this run. Some of its logs aren't here, so this report can't say what it had cost. "
        "No more were started, so these weren't made and this run can't pass:\n\n- `zz.json`, variant `template`: `x` (1 run)\n"
    )


@pytest.mark.parametrize("cut_short", [{"status": "cancelled"}, {"status": "error", "error": EvalError(message="x", traceback="", traceback_ansi="")}],
                         ids=["interrupted", "task-failed"])
def test_runs_something_else_left_unmade_arent_put_down_to_the_cap(root, cut_short):
    _write(root, {"evals/team-rules.json": _eval(variants={}, scenarios=("a",))})
    [log] = _run_from_python(max_cost_usd=5).logs
    log.samples = []
    for name, value in cut_short.items():
        setattr(log, name, value)

    report, problems = cli.render_report(
        [log], target="claude-code", model=MODEL, evals_path=None, min_rates={}, min_conclusive=0.5, expected=["team_rules"],
    )

    assert SECTION not in report
    assert problems == [f"team_rules_template: {log.status}", "team_rules: no conclusive runs: no log of its runs was read"]


# --- A cap that can't be applied ---------------------------------------------------------------


@pytest.mark.parametrize("script", [NO_COST, FAILS], ids=["no-price", "every-run-fails"])
def test_a_run_whose_first_three_agent_runs_record_no_cost_stops_and_says_the_cap_couldnt_be_applied(root, script):
    _agent(root, script)

    assert _run("--max-cost-usd", "5") == 1

    assert _started(root) == 3
    report = _report()
    assert _section(report) == (
        "None of the first 3 agent runs to finish recorded a cost, so the cap (`--max-cost-usd 5`) couldn't be applied: "
        "the runs failed or timed out, or the harness has no price for this model. "
        "No more were started, so these weren't made and this run can't pass:\n\n"
        "- `team-rules.json`, variant `template`: `a` (1 run), `b` (1 run), `c` (1 run)\n"
    )
    assert "- the cost cap (--max-cost-usd 5) stopped the run, so 3 agent runs weren't made" in _problems(report)


@pytest.mark.parametrize("line", [
    '{"type":"result","total_cost_usd":1' + "0" * 400 + "}",  # more than a float can hold
    '{"type":"result","total_cost_usd":1' + "0" * 5000 + "}",  # more than Python reads
    "[" * 100_000,
], ids=["too big", "too long", "too deep"])
def test_a_run_whose_cost_cant_be_read_stops_the_rest(line):
    """Counted as nothing, it would let the rest go on past the cap."""

    async def clean_up(state):
        """Nothing: each of Whitney's own tasks has one."""

    cap, task = CostCap(5), Task(cleanup=clean_up, metadata={})
    cap.watch(task)

    def finish(events: str) -> bool:
        finished = Store()
        finished.set(RUN_STORE_KEY, {"events": events})
        asyncio.run(task.cleanup(SimpleNamespace(store=finished)))
        return cap.stopped

    paid = '{"type":"result","total_cost_usd":0.1}'
    assert not finish(paid)
    assert finish(f"{paid}\n{line}")


@pytest.mark.parametrize("line", [
    r"""printf '{"type":"result","total_cost_usd":1%0400d}\n' 0""",
    r"""printf '{"type":"result","total_cost_usd":1%05000d}\n' 0""",
    """echo '{"type":"result","total_cost_usd":1e13}'""",
    r"""printf '{"type":"step_finish","part":{"tokens":{"input":1e308}}}\n'""",
    """head -c 100000 /dev/zero | tr '\\0' '['; echo""",
], ids=["too big", "too long", "too big to be true", "too many tokens", "too deep"])
def test_an_agent_that_prints_a_line_nothing_can_read_stops_at_the_cap_and_is_still_reported(root, line):
    _agent(root, line)

    assert _run("--max-cost-usd", "5") == 1

    assert _started(root) == 1
    report = _report()
    assert _section(report).startswith(
        "An agent run's output has a line in it that can't be read, so what it cost isn't known and the cap (`--max-cost-usd 5`) couldn't be applied. "
        "No more were started,"
    )
    assert "## Errored" not in report


def test_a_line_that_cant_be_read_is_why_the_cap_stopped_a_run_that_had_recorded_a_cost_before_it(root):
    _agent(root, """[ "$run" != 2 ] || echo '{"type":"result","total_cost_usd":1e13}'""")

    assert _run("--max-cost-usd", "5") == 1

    assert _started(root) == 2
    assert _section(_report()).startswith("An agent run's output has a line in it that can't be read, so what it cost isn't known")


def test_a_run_whose_cost_cant_be_read_takes_none_of_the_others_out_of_the_report(root):
    _agent(root, r"""[ "$run" != 2 ] || printf '{"type":"result","total_cost_usd":1%0400d}\n' 0""")

    assert _run() == 0

    report = _report()
    assert "These 6 agent runs cost at least $2.00, about $0.400 for each of the 5 that recorded a cost" in report
    assert "used a subagent" not in report


def test_a_run_that_errored_before_its_agent_started_isnt_one_of_the_three(root, monkeypatch):
    async def broken(*args, **kwargs):
        raise RuntimeError("the project couldn't be copied")

    monkeypatch.setattr("whitney.claude_code._run", broken)

    assert _run("--max-cost-usd", "5") == 1  # every run errored

    report = _report()
    assert report.count("the project couldn't be copied") == 6 and SECTION not in report


def test_a_run_that_broke_after_its_agent_started_is_one_of_the_three(root, monkeypatch):
    """As in Docker, where Inspect's bridge can stop part way: what the agent had spent isn't known."""

    async def broken(*args, **kwargs):
        store().set(RUN_STORE_KEY, STARTED)
        raise RuntimeError("the bridge stopped")

    monkeypatch.setattr("whitney.claude_code._run", broken)

    assert _run("--max-cost-usd", "5") == 1

    report = _report()
    assert report.count("the bridge stopped") == 3
    assert _section(report).startswith("None of the first 3 agent runs to finish recorded a cost, so the cap (`--max-cost-usd 5`) couldn't be applied")


def test_one_run_with_a_cost_is_enough_to_go_on(root):
    _agent(root, f"if [ $run != 3 ]; then {NO_COST}; fi")

    assert _run("--max-cost-usd", "5") == 0

    assert _started(root) == 6


# --- A cap that isn't reached, or isn't given -------------------------------------------------


def test_a_cap_that_isnt_reached_changes_neither_the_report_nor_the_exit_code(root):
    def report_of(*options: str) -> str:
        assert _run("--results-dir", "-".join(["results", *options]), *options) == 0
        [report] = Path("-".join(["results", *options])).iterdir()
        return report.read_text()

    assert report_of("--max-cost-usd", "10") == report_of()
    assert _started(root) == 12


def test_a_cap_reached_by_the_last_run_left_nothing_unmade_so_the_run_can_pass(root):
    assert _run("--max-cost-usd", "2.4") == 0

    assert _started(root) == 6
    assert SECTION not in _report()


# --- The option ------------------------------------------------------------------------------


def test_the_help_says_the_option_takes_an_amount_in_us_dollars(capsys):
    assert cli.main(["run", "--help"]) == 0

    assert "--max-cost-usd USD" in capsys.readouterr().out


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "-inf", "five", ""])
def test_a_cap_that_isnt_a_number_above_0_exits_2_before_any_run(root, capsys, value):
    assert _run(f"--max-cost-usd={value}") == 2

    assert f"argument --max-cost-usd: needs a number of US dollars above 0, got {value!r}" in capsys.readouterr().err
    assert _started(root) == 0


def _run_from_python(**options) -> whitney.RunResult:
    return whitney.run(target="claude-code", model=MODEL, project_path="project", evals_path="evals", epochs=1, max_samples=1, **options)


def test_the_python_api_takes_the_same_cap(root):
    result = _run_from_python(max_cost_usd=1)

    assert _started(root) == 3
    assert (result.exit_code, result.error) == (1, None)
    assert "the cost cap (--max-cost-usd 1) stopped the run, so 3 agent runs weren't made" in result.gate_failures
    assert SECTION in result.report


@pytest.mark.parametrize("value", [0, -1, float("nan"), float("inf")])
def test_the_python_api_refuses_a_cap_that_isnt_above_0(root, value):
    result = _run_from_python(max_cost_usd=value)

    assert (result.exit_code, result.error) == (2, f"max_cost_usd needs a number of US dollars above 0, got {value!r}")
    assert _started(root) == 0
