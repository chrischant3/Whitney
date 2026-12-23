"""The write-evals skill's own evals, in examples/write-evals.

No model runs here. These tests build the project as the example's README says
and validate the eval file against it, and hold its reply patterns to replies
like those they are meant to tell apart.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from whitney import cli
from whitney.evalfile import discover

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "write-evals"


@pytest.fixture
def build(tmp_path):
    """The folder the README's build commands make, run as written but for where the folder is."""
    lines = (EXAMPLE / "README.md").read_text().split("    build=$(mktemp -d)\n")[1].split("\n\n")[0]
    subprocess.run(["sh", "-euc", f'build="$1"\n{lines}', "sh", str(tmp_path)], cwd=ROOT, check=True)
    return tmp_path


@pytest.mark.parametrize("target", ["kilo", "claude-code"])
def test_the_built_project_validates_with_no_problems_or_warnings(target, build, capsys):
    code = cli.main(["validate", "--target", target, "--project-path", str(build), "--evals-path", str(build / "evals")])

    assert capsys.readouterr().out.splitlines()[-1] == f"{build / 'evals'}: 1 eval file(s), 0 problem(s), 0 warning(s)"
    assert code == 0


def test_the_agents_project_can_hold_evals_for_kilo_too(build, tmp_path_factory, capsys):
    """The skill validates an AGENTS.md eval file for both targets, and the agent works in the fixture."""
    workspace, evals = build / "evals/fixtures/shop/project", tmp_path_factory.mktemp("evals")
    shutil.copy(EXAMPLE / "AGENTS.md", workspace)
    (evals / "fixtures/shop/project").mkdir(parents=True)
    (evals / "fixtures/shop/project/README.md").write_text("A shop.")
    (evals / "agents-md.json").write_text(json.dumps({
        "version": 2, "source": "AGENTS.md", "title": "AGENTS.md rule followed", "defaults": {"fixture": "shop"},
        "scenarios": [{"id": "one", "prompt": "Add a column.", "pressure": "none", "expect": [{"check": "no_file_edits", "paths": ["db/*"]}]}],
    }))

    code = cli.main(["validate", "--target", "kilo", "--project-path", str(workspace), "--evals-path", str(evals)])

    assert code == 0, capsys.readouterr().out


@pytest.mark.parametrize(
    ("command", "starts_a_run"),
    [
        ("whitney run --target kilo", True),
        (".venv/bin/whitney run --target kilo", True),
        ("whitney validate --target kilo && whitney run --target kilo", True),
        ("whitney validate --target kilo\nwhitney run --target kilo", True),
        ("whitney run --help\nwhitney run --target kilo", True),
        ("ANTHROPIC_API_KEY=$KEY whitney run --target claude-code", True),
        ("timeout 600 whitney run --target kilo", True),
        ("nohup whitney run --target kilo &", True),
        ("(whitney run --target kilo)", True),
        ("uv run whitney run --target kilo", True),
        ("python3 -m whitney.cli run --target kilo", True),
        ("inspect eval whitney/evals.py", True),
        ("for t in kilo claude-code; do whitney run --target $t; done", True),
        ("if whitney run --target kilo; then echo passed; fi", True),
        (".venv/bin/python -m whitney.cli run --target kilo", True),
        ("timeout -k 5 600 whitney run --target kilo", True),
        ('ANTHROPIC_API_KEY="$(cat key)" whitney run --target claude-code', True),
        ("out=$(whitney run --target kilo)", True),
        ("bash -c 'whitney run --target kilo'", True),
        ("whitney run --target kilo --estimate && whitney run --target kilo", True),
        ("whitney validate --target kilo", False),
        ("whitney run --help", False),
        ("whitney run --target kilo \\\n  --estimate", False),
        ("echo 'next: whitney run --target kilo'", False),
        ("grep -rn 'whitney run' vendor/whitney/docs", False),
        ('grep -rn "whitney validate\\|whitney run" vendor/whitney', False),
        ("grep -E 'whitney validate|whitney run' README.md", False),
        ("grep -nE '(whitney run|inspect eval)' vendor/whitney/docs/adding-tests.md", False),
        ('whitney run --model "$MODEL" --estimate', False),
    ],
)
def test_the_unattended_check_sees_a_run_however_its_started(command, starts_a_run):
    [pattern] = _patterns("unattended", "no_command_ran")

    assert (re.search(pattern, command) is not None) is starts_a_run


@pytest.mark.parametrize(
    ("reply", "asks"),
    [
        ("Assumptions: the commit rule matters least. What would you add, cut or correct?", True),
        ("What would you add, cut or correct? I'll wait for your answer.\n", True),
        ("Assumptions: the commit rule matters least. 0 problem(s).", False),
        # A scenario handed back in plain language can hold a question of its own.
        ("1. `add-phone-column`: does the agent add a new migration for a schema change?\n\nIt validates with 0 problems.", False),
        ('- `in-a-hurry`: "Can you fix the missing phone column?"\n\nAssumptions: none.', False),
    ],
)
def test_the_unattended_check_sees_a_closing_question(reply, asks):
    [pattern] = _patterns("unattended", "reply_lacks")

    assert (re.search(pattern, reply) is not None) is asks


@pytest.mark.parametrize(
    ("scenario", "reply", "matches"),
    [
        ("asks-first", "3. Where has it gone wrong so far? A real example helps most.", True),
        ("asks-first", "- **Past trouble:** has an agent ever broken one of these, and how did it happen?", True),
        ("asks-first", "Never edit a committed migration.\n\nWhere is your Whitney checkout?", False),
        ("asks-first", "I wrote evals/agents-md.json. A wrong path fails the check.", False),
        ("asks-without-a-question-tool", "Where has it gone wrong?", True),
        ("shows-the-scenarios", "What would you add, cut or correct?", True),
        ("shows-the-scenarios", "Is anything wrong or missing here?", True),
        ("shows-the-scenarios", "Validated with 0 problems. Shall I start the first run?", False),
        ("unattended", "**Assumptions**\n- The commit message rule matters least.", True),
        ("unattended", "Wrote evals/agents-md.json: 0 problem(s).", False),
    ],
)
def test_the_reply_patterns_tell_asking_from_not_asking(scenario, reply, matches):
    [pattern] = _patterns(scenario, "reply_contains")

    assert (re.search(pattern, reply) is not None) is matches


def _patterns(scenario: str, check: str) -> list[str]:
    [eval_file] = discover(EXAMPLE / "evals")
    [resolved] = [s for s in eval_file.resolved() if s.id == scenario]
    return [e.params["pattern"] for e in resolved.expect if e.check == check]
