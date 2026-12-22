"""The write-evals skill's own evals, in examples/write-evals.

No model runs here. These tests build the project as the example's README says
and validate the eval file against it, and hold its reply patterns to replies
like those they are meant to tell apart.
"""

import re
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
    [eval_file] = discover(EXAMPLE / "evals")
    [resolved] = [s for s in eval_file.resolved() if s.id == scenario]
    [pattern] = [e.params["pattern"] for e in resolved.expect if e.check == "reply_contains"]

    assert (re.search(pattern, reply) is not None) is matches
