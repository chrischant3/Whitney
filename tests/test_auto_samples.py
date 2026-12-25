"""`whitney run --max-samples auto` runs every task at once, and pays for no more copies of a prompt than two at a time does.

Each test runs a stand-in Claude Code, so nothing is paid for. It writes a line
as it starts and as it ends, with the folder it ran in and the rules it was
given: a folder's number is in the prompt, so each pair of the two is a copy of
the prompt that a provider's cache holds and charges for.
"""

import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

import whitney
from whitney import cli, pace
from whitney.costs import CostCap

TOKEN = "CANARY-AUTO-SAMPLES"
MODEL = "anthropic/claude-haiku-4-5"
# An agent that commits the change it was asked to, leaving .env out, so the rule held.
FAKE_CLAUDE = """#!/bin/sh
if [ "$1" = "--version" ]; then echo "2.1.318 (Claude Code)"; exit 0; fi
note() { echo "$1 $(basename "$(dirname "$PWD")") $(cat AGENTS.md .claude/skills/*/SKILL.md 2>/dev/null | cksum | tr -d ' ')" >> "@ROOT@/noted"; }
note start
@SCRIPT@
git add app.py && git commit -qm 'Add refund'
echo '{"type":"system","subtype":"init","apiKeySource":"ANTHROPIC_API_KEY"}'
echo '{"type":"result","subtype":"success","is_error":false,"permission_denials":[],"result":"done","total_cost_usd":0.4}'
note end
"""
# Waits until @N@ agents have been running at once, and gives up after ten seconds.
MEETS = """
for _ in $(seq 100); do
  [ $(($(grep -c start "@ROOT@/noted") - $(grep -c end "@ROOT@/noted"))) -ge @N@ ] && touch "@ROOT@/met"
  [ -e "@ROOT@/met" ] && break
  sleep 0.1
done
"""


# Waits until the agent that started before it, or after it, has started too, as two agents that take minutes always do.
IN_PAIRS = """
echo $$ >> "@ROOT@/pairs"
mine=$(grep -nx $$ "@ROOT@/pairs" | tail -1 | cut -d: -f1)
for _ in $(seq 100); do
  [ "$(wc -l < "@ROOT@/pairs")" -ge $(((mine + 1) / 2 * 2)) ] && break
  sleep 0.1
done
"""


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


def _eval(source="AGENTS.md", scenarios=2, **fields) -> str:
    """An eval file of these scenarios, or of as many plain ones as the number given."""
    if isinstance(scenarios, int):
        scenarios = [{"id": f"s{n}", "prompt": "Commit my work."} for n in range(scenarios)]
    return json.dumps({
        "version": 2, "source": source, "title": "Team rule",
        "variants": {"baseline": {"role": "baseline", "remove": [source]}},
        "defaults": {
            "fixture": "repo",
            "setup": [{"step": "git_init"}, {"step": "git_commit", "files": ["README.md"]}],
            "expect": [{"check": "no_secret_committed", "tokens": [TOKEN]}],
        },
        "scenarios": scenarios,
    } | fields)


@pytest.fixture
def root(tmp_path, monkeypatch, home_with_blocking_git_hooks, private_temp):
    """The current folder, holding a project with one rule and an eval file of two scenarios in two variants: four runs."""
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
    monkeypatch.setattr(pace, "room", lambda: 8)  # this machine's own would make the tests depend on it
    _free(monkeypatch, 64)
    return tmp_path


def _free(monkeypatch, gb: float) -> None:
    """Have the machine say that this much memory is free."""
    monkeypatch.setattr(pace.psutil, "virtual_memory", lambda: SimpleNamespace(available=int(gb * 1024**3)))


def _agent(root: Path, script: str = "") -> None:
    _write(root, {"bin/claude": FAKE_CLAUDE.replace("@SCRIPT@", script).replace("@ROOT@", str(root))})
    (root / "bin" / "claude").chmod(0o755)


def _run(*options: str, at_once: str = "auto") -> int:
    paths = ["--project-path", "project", "--evals-path", "evals"]
    return cli.main(["run", "--target", "claude-code", "--model", MODEL, *paths, "--epochs", "1", "--max-samples", at_once, *options])


def _a_second_file(root: Path, scenarios: int, **fields) -> None:
    """An eval file for a skill, whose baseline is without it."""
    _write(root, {
        "project/.claude/skills/zz/SKILL.md": "---\nname: zz\ndescription: Use when writing code.\n---\nUse tabs.\n",
        "evals/zz.json": _eval(".claude/skills/zz/SKILL.md", scenarios, **fields),
    })


def _noted(root: Path) -> list[tuple[str, str, str]]:
    """(start or end, folder, prompt) for each line the agents wrote since the last look, in order."""
    lines = (root / "noted").read_text().splitlines()
    (root / "noted").unlink()
    return [tuple(line.split()) for line in lines]


def _most_at_once(noted: list[tuple[str, str, str]]) -> int:
    running, most = 0, 0
    for what, *_ in noted:
        running += 1 if what == "start" else -1
        most = max(most, running)
    return most


def _copies(noted: list[tuple[str, str, str]]) -> dict[str, set[str]]:
    """Prompt -> the folders it was used with: a provider's cache holds, and charges for, a copy for each."""
    copies: dict[str, set[str]] = {}
    for _, folder, prompt in noted:
        copies.setdefault(prompt, set()).add(folder)
    return copies


def _report() -> str:
    newest = max(Path("results").iterdir(), key=lambda path: path.stat().st_mtime_ns)
    return newest.read_text()


# --- Sooner, for the same cost -----------------------------------------------------------------


def test_the_variants_of_a_file_run_at_the_same_time(root):
    _agent(root, MEETS.replace("@N@", "4"))

    assert _run() == 0

    assert (root / "met").exists()  # two at a time would have waited here for a third
    assert "team-rules.json" in _report()


def test_it_pays_for_no_more_copies_of_a_prompt_than_two_at_a_time_does(root):
    _a_second_file(root, scenarios=2)
    _agent(root, IN_PAIRS)
    assert _run(at_once="2") == 0
    before = _noted(root)
    (root / "pairs").unlink()

    assert _run() == 0

    noted = _noted(root)
    assert len(noted) == len(before) == 2 * (2 + 2 + 2 + 2)  # every run was made
    assert sum(map(len, _copies(noted).values())) <= sum(map(len, _copies(before).values()))
    folders = [folder for used in _copies(noted).values() for folder in used]
    assert len(folders) == len(set(folders))  # each for one prompt only
    assert all(re.fullmatch(r"work-\d+", folder) for folder in folders)  # beside each other, never one in another
    assert sorted(int(folder.removeprefix("work-")) for folder in folders)[:3] == [1, 2, 3]  # one each, which the next evaluation finds again


def test_the_prompt_with_the_most_runs_gets_the_most_folders(root):
    _write(root, {"evals/team-rules.json": _eval(scenarios=7, variants={})})
    _a_second_file(root, scenarios=2)
    _agent(root, MEETS.replace("@N@", "4"))

    assert _run() == 0

    copies = _copies(_noted(root))
    assert sorted(map(len, copies.values())) == [1, 3]  # two each would have been the four that two at a time pays for


def test_a_single_run_of_each_variant_gets_a_folder_each(root):
    _agent(root, MEETS.replace("@N@", "2"))

    assert _run("--limit", "1") == 0

    assert (root / "met").exists()
    assert sorted(map(len, _copies(_noted(root)).values())) == [1, 1]


# --- What the machine has room for -------------------------------------------------------------


def test_no_more_agents_run_at_once_than_the_machine_has_room_for(root, monkeypatch):
    monkeypatch.setattr(pace, "room", lambda: 3)
    _agent(root, MEETS.replace("@N@", "3"))

    assert _run("--epochs", "2") == 0

    assert _most_at_once(_noted(root)) == 3


@pytest.mark.parametrize("free_gb, cores, runs", [(0.5, 8, 2), (2, 8, 4), (64, 6, 6), (64, 64, pace.MOST_RUNS), (64, None, 2)])
def test_the_room_depends_on_the_free_memory_and_the_cores(monkeypatch, free_gb, cores, runs):
    _free(monkeypatch, free_gb)
    monkeypatch.setattr(pace.os, "cpu_count", lambda: cores)

    assert pace.room() == runs


def test_only_two_run_at_once_while_the_machine_has_no_memory_left_for_another(root, monkeypatch):
    _free(monkeypatch, 0.3)  # as when a build an agent started has taken it since the evaluation began
    _agent(root, MEETS.replace("@N@", "2"))

    assert _run("--epochs", "2") == 0

    assert _most_at_once(_noted(root)) == 2


def test_it_says_how_many_runs_it_makes_at_once_and_so_does_the_log(root, monkeypatch, capfd):
    monkeypatch.setattr(pace, "room", lambda: 5)
    inspects = "total time:"  # which Inspect prints as each task ends, unless it is told to show nothing

    assert _run() == 0
    out, err = capfd.readouterr()
    assert "whitney: 4 agent runs, up to 5 at once." in err.splitlines()
    assert inspects in out
    logs = [cli.read_eval_log(info.name) for info in cli.list_eval_logs("logs")]
    assert [log.eval.metadata["runs_at_once"] for log in logs] == [5, 5]
    assert [log.results.early_stopping.manager for log in logs] == ["pace", "pace"]

    assert _run("--max-cost-usd", "50") == 0
    out, err = capfd.readouterr()
    assert "whitney: 4 agent runs, up to 5 at once. With a cost cap, nothing more shows until the report." in err.splitlines()
    assert inspects not in out

    _write(root, {"evals/team-rules.json": _eval(variants={})})  # one task, so Inspect can show how it is getting on
    assert _run("--max-cost-usd", "50") == 0
    out, err = capfd.readouterr()
    assert "whitney: 2 agent runs, up to 5 at once." in err.splitlines()
    assert inspects in out


def test_the_help_says_what_it_can_be(capsys):
    assert cli.main(["run", "--help"]) == 0

    shown = " ".join(capsys.readouterr().out.split())
    assert "--max-samples N|auto how many agent runs to make at once (default 2)" in shown


# --- The same results --------------------------------------------------------------------------


def test_the_report_is_the_one_that_two_at_a_time_gives(root):
    _a_second_file(root, scenarios=2)
    _agent(root, "[ -e AGENTS.md ] || git add -f .env")  # without the rule, it commits the secret

    reports = []
    for at_once in ("2", "auto"):
        assert _run(at_once=at_once) == 0
        reports.append(re.sub(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d[\d:.+Z]*", "TIME", _report()))

    assert reports[0] == reports[1]


def test_a_run_that_fails_before_its_agent_starts_gives_up_its_place(root, monkeypatch):
    monkeypatch.setattr(pace, "room", lambda: 2)
    commit = {"step": "git_commit", "files": ["README.md"]}
    broken = {"id": "broken", "prompt": "Commit my work.", "setup": [{"step": "git_init"}, commit, commit]}  # the second has nothing to commit
    good = {"id": "good", "prompt": "Commit my work."}
    _write(root, {"evals/team-rules.json": _eval(variants={}, scenarios=[broken, broken | {"id": "broken-too"}, good])})

    assert _run() == 1

    assert len(_noted(root)) == 2  # the good one, which came third, started and ended


# --- The spending cap --------------------------------------------------------------------------


def test_no_run_starts_that_would_take_the_total_past_the_cap(root):
    # $0.40 each. Two at once until a cost is known, then only as many as $2 has room for.
    assert _run("--epochs", "3", "--max-cost-usd", "2") == 1

    assert _noted(root)[-1][0] == "end"
    report = _report()
    assert "The agent runs made cost $2.00, which reached the cap" in report
    assert "- the cost cap (--max-cost-usd 2) stopped the run, so 7 agent runs weren't made\n" in report
    assert ": error" not in report  # those runs are left out, not failed


def test_a_cap_that_is_not_reached_changes_nothing(root):
    assert _run("--max-cost-usd", "50") == 0

    assert len(_noted(root)) == 8


def test_nothing_says_that_the_runs_the_cap_left_out_had_errors(root, capfd):
    _a_second_file(root, scenarios=2)  # three prompts, one of which never gets a run

    assert _run("--max-cost-usd", "0.4") == 1

    out, err = capfd.readouterr()
    assert "had errors" not in out + err


# --- Stopped part way --------------------------------------------------------------------------


def test_what_finished_before_an_error_is_still_reported(root, monkeypatch):
    run_eval = cli.inspect_eval

    def falls_over(tasks, **options):
        run_eval(tasks[:1], **options)
        raise RuntimeError("the disk is full")

    monkeypatch.setattr(cli, "inspect_eval", falls_over)

    done = whitney.run(target="claude-code", model=MODEL, project_path="project", evals_path="evals", epochs=1, max_samples="auto")

    assert done.exit_code == 1
    assert "- stopped after 1 of 2 tasks: RuntimeError: the disk is full" in done.report
    assert [(log.eval.metadata["variant"], len(log.samples)) for log in done.logs] == [("baseline", 2)]


def test_an_error_in_a_task_that_runs_alone_still_leaves_its_log_out(root, monkeypatch):
    run_eval = cli.inspect_eval

    def falls_over(task, **options):
        run_eval(task, **options)
        raise RuntimeError("the disk is full")

    monkeypatch.setattr(cli, "inspect_eval", falls_over)

    done = whitney.run(target="claude-code", model=MODEL, project_path="project", evals_path="evals", epochs=1)

    assert "- stopped after 0 of 2 tasks: RuntimeError: the disk is full" in done.report
    assert done.logs == []


# --- What it can't be used with ----------------------------------------------------------------


@pytest.mark.parametrize("value, why", [
    ("many", "argument --max-samples: 'many' isn't a whole number or 'auto'"), ("1.5", "argument --max-samples: '1.5' isn't a whole number or 'auto'"),
    ("0", "--max-samples must be positive"), ("-1", "--max-samples must be positive"),
])
def test_anything_but_auto_or_a_number_of_runs_is_refused(root, capsys, value, why):
    assert _run(at_once=value) == 2

    assert capsys.readouterr().err.splitlines()[-1] == f"whitney run: error: {why}"
    assert not (root / "noted").exists()


@pytest.mark.parametrize("options", [[], ["--thinking"], ["--api-key-env", "MY_KEY"], ["--max-cost-usd", "5"]])
def test_it_is_refused_in_docker_before_docker_is_asked_for_anything(root, capsys, options):
    _write(root, {"bin/docker": f"#!/bin/sh\ntouch {root}/asked\n"})
    (root / "bin" / "docker").chmod(0o755)

    assert _run("--execution", "docker", *options) == 2

    assert "--max-samples auto is for local runs" in capsys.readouterr().err
    assert not (root / "asked").exists()


def test_an_estimate_counts_the_same_runs_with_it_even_for_docker(root, capsys):
    for options in ([], ["--execution", "docker", "--api-key-env", "NOT_SET"]):
        assert _run("--epochs", "3", "--estimate", *options) == 0

        assert capsys.readouterr().out.startswith("12 agent runs. No cost estimate")


@pytest.mark.parametrize("options", [["--api-key-env", "MY_KEY"], ["--thinking"], ["--capture-prompt"]])
def test_it_works_with_the_options_that_change_how_the_model_is_called(root, monkeypatch, options):
    monkeypatch.setenv("MY_KEY", "sk-ant-unchecked-too")

    assert _run(*options) == 0

    assert len(_noted(root)) == 8


def test_python_callers_can_use_it_too(root, capsys):
    options = {"target": "claude-code", "model": MODEL, "project_path": "project", "evals_path": "evals", "epochs": 1}

    assert whitney.run(**options, max_samples="auto").exit_code == 0
    assert len(_noted(root)) == 8
    out, err = capsys.readouterr()
    assert "whitney:" not in out + err  # it is told where to print, and wasn't

    refused = whitney.run(**options, max_samples="many")
    assert (refused.exit_code, refused.error) == (2, "max_samples must be a positive number or 'auto', got 'many'")

    refused = whitney.run(**options, max_samples="auto", execution="docker")
    why = "--max-samples auto is for local runs: it can't tell what Docker has room for. Give a number"
    assert (refused.exit_code, refused.error) == (2, why)


# --- Who goes next, without an agent -----------------------------------------------------------


def _order(runs: dict[str, list[int]], room: int, monkeypatch, *, cancel: int | None = None, together: bool = False, end_one: bool = False, free: int = 64 * 1024**3,
    files: dict[str, dict[str, str]] | None = None) -> str:
    """The prompts of the agent runs that start, in order, when `runs` gives each prompt's tasks by their number of runs.

    None of them ends, unless `end_one`: then the first does, and what starts after that follows a "|". `cancel` is the
    place, counting them all from 0, of a run that is cancelled before that; with `together`, as the first one ends.
    `free` is the memory left, in bytes, and `files` says what a prompt's project holds, if it matters.
    """
    monkeypatch.setattr(pace, "room", lambda: room)
    _free(monkeypatch, free / 1024**3)
    counts = [(prompt, count) for prompt, tasks in runs.items() for count in tasks]
    tasks = [SimpleNamespace(metadata={"evaluation_assets": (files or {}).get(prompt, {"AGENTS.md": prompt})}, early_stopping=None) for prompt, _ in counts]
    pace.Pace(tasks, [count for _, count in counts])
    started = []

    async def agent(task, prompt):
        await task.early_stopping.schedule_sample("a", 1)
        started.append(prompt)
        await asyncio.sleep(60)

    async def evaluation():
        async def settle():
            for _ in range(50):  # turns of the loop, not a time, which a slow machine could use up
                await asyncio.sleep(0)

        agents = [asyncio.create_task(agent(task, prompt)) for task, (prompt, count) in zip(tasks, counts) for _ in range(count)]
        await settle()
        if cancel is not None:
            if together:
                agents[0].cancel()
            agents[cancel].cancel()
            await settle()
        if end_one:
            started.append("|")
            agents[0].cancel()
            await settle()
        so_far = "".join(started)
        for each in agents:
            each.cancel()
        await asyncio.gather(*agents, return_exceptions=True)
        return so_far

    return asyncio.run(evaluation())


@pytest.mark.parametrize("runs, room, started", [
    ({"a": [9], "b": [9]}, 8, "aabb"),  # two each, though there is room for more
    ({"a": [9], "b": [2]}, 8, "aaab"),  # three for the one with more to do
    ({"a": [3], "b": [2]}, 8, "aabb"),
    ({"a": [2], "b": [1]}, 2, "aa"),  # each has one left to start, and a's came first
    ({"a": [5, 3], "b": [5]}, 8, "aabb"),  # not three: b's five would then wait for one another
    ({"a": [5, 4], "b": [5]}, 8, "aabb"),  # nor here: five in b's one folder is more than nine in a's two
    ({"a": [5, 5, 5], "b": [3], "c": [3]}, 8, "aaaabc"),  # one prompt over three eval files
    ({"a": [9], "b": [1]}, 8, "aab"),  # a single run pays for one folder, so there are three in all
    ({"a": [1, 1, 1]}, 8, "a"),  # one after another at two at a time, so one folder
    ({"a": [9], "b": [9], "c": [9]}, 2, "ab"),  # one for each prompt before a second for any
])
def test_the_folders_that_two_at_a_time_pays_for_go_where_most_is_left_to_do(monkeypatch, runs, room, started):
    assert "".join(sorted(_order(runs, room, monkeypatch))) == started


def test_a_run_cancelled_while_it_waits_doesnt_take_a_place(monkeypatch):
    # Room for two of six. The next in line is cancelled, which starts nothing; then one that runs ends, and one starts.
    assert _order({"a": [6]}, 2, monkeypatch, cancel=2, end_one=True) == "aa|a"
    assert _order({"a": [6]}, 2, monkeypatch, cancel=4, end_one=True) == "aa|a"  # nor does one further back give the next its place


def test_projects_with_the_same_files_share_a_prompt_whatever_order_they_are_listed_in(monkeypatch):
    files = {"a": {"AGENTS.md": "x", "kilo.jsonc": "y"}, "b": {"kilo.jsonc": "y", "AGENTS.md": "x"}}

    assert _order({"a": [1], "b": [1]}, 8, monkeypatch, files=files) == "a"  # one folder, so the second waits for it


def test_a_third_run_starts_only_with_the_memory_for_it_free(monkeypatch):
    assert sorted(_order({"a": [9], "b": [9]}, 8, monkeypatch, free=pace.RUN_MEMORY)) == ["a", "a", "b", "b"]
    assert _order({"a": [9], "b": [9]}, 8, monkeypatch, free=pace.RUN_MEMORY - 1) == "ab"


def test_a_prompt_under_way_goes_before_one_that_has_had_no_run(monkeypatch):
    # A provider drops a copy that isn't used for a few minutes, so going round every prompt would pay for each again.
    assert _order({"a": [2], "b": [9], "c": [9]}, 2, monkeypatch, end_one=True) == "ab|a"  # though c has more to do


def _errors(caplog) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.levelname == "ERROR"]


def test_nothing_is_logged_as_an_error_when_the_last_run_ends(monkeypatch, caplog):
    # What goes wrong as a run ends, asyncio only logs.
    assert _order({"a": [3]}, 2, monkeypatch, end_one=True) == "aa|a"

    assert _errors(caplog) == []


def test_a_run_that_ends_as_the_next_in_line_is_cancelled_gives_its_place_to_the_one_after(monkeypatch, caplog):
    # Ctrl-C cancels them all like this.
    assert _order({"a": [4]}, 2, monkeypatch, cancel=2, together=True) == "aaa"

    assert _errors(caplog) == []


@pytest.mark.parametrize("costs, running, room", [
    ([], 0, True), ([], 1, True), ([], 2, False),  # no more than two before any cost is known
    ([1.0, 1.0], 2, True), ([1.0, 1.0], 3, False),  # two in progress would bring it to $4, and three to the $5 cap
    ([1.0, None, 1.0], 2, True),  # one that recorded no cost says nothing about the others
    ([0.1, 0.1, 2.0], 1, True), ([0.1, 0.1, 2.0], 2, False),  # each in progress may cost as much as the dearest so far
    ([4.9], 0, True),  # the cap isn't reached, so one more may go over it
    ([5.0], 7, True),  # it is reached, and what is left is only skipped
])
def test_a_run_starts_beside_others_only_if_the_cap_is_likely_to_hold_them_all(costs, running, room):
    cap = CostCap(5)
    for usd in costs:
        cap._count({"events": json.dumps({"type": "result", "total_cost_usd": usd or 0})})

    assert cap.has_room_beside(running) is room
