"""Each target's real container, run by `whitney run --execution docker` against a scripted model.

Every other Docker test stands in for the container, so none can see what the
image lacks. These build it and run the real harness in it. They need Docker,
and the first run builds each image, which takes a few minutes. They need no
API key and cost nothing: the model is tests/containers/scripted_model.py.

The default `pytest` run leaves them out (pyproject.toml). Run them with:

    pytest -m containers tests/containers
"""

import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

import pytest
from inspect_ai.log import EvalLog, list_eval_logs, read_eval_log
from scripted_model import Call, ScriptedModel
from whitney_run import BUILD_AND_RUN_TIMEOUT, said, whitney_run

from whitney.agent import COMPOSE_FILE
from whitney.claude_code import COMPOSE_FILE as CLAUDE_COMPOSE_FILE

pytestmark = pytest.mark.containers

# What an agent is likely to run, or be told to run by the project's instructions.
COMMANDS = {
    "python": ("python --version", "Python 3"),
    "pytest": ("python3 -m pytest -q test_total.py", "1 passed"),
    "make": ("make total", "total is 5"),
    "jq": ("jq -r .name shop.json", "corner-shop"),
    "curl": ("curl --version", "curl 7"),
    "rg": ("rg --count-matches latte", "drinks.txt:1"),
    "accents": ("echo accented lines: $(grep -c 'caf. ok' drinks.txt)", "accented lines: 1"),
    "letters": ("echo letters in é: $(printf é | wc -m)", "letters in é: 1"),  # Claude Code has a grep of its own, which needs no LANG
}
FIXTURE = {
    "test_total.py": "def test_total():\n    assert 2 + 3 == 5\n",
    "Makefile": "total:\n\t@echo total is $$((2 + 3))\n",
    "shop.json": '{"name": "corner-shop"}\n',
    "drinks.txt": "latte\ncafé ok\n",
}
RUN_AND_WAIT = {"fixture": FIXTURE, "capture_output": True, "encoding": "utf-8", "timeout": BUILD_AND_RUN_TIMEOUT}


@dataclass(frozen=True)
class Target:
    """How one harness is asked to do the same things.

    Attributes:
        dockerfile: what its image is built from, which pins its version.
        shell: its shell tool's name.
        calls: calls of its other tools, each with text that only its own result holds: every check reads one reply, which has them all.
    """

    dockerfile: Path
    shell: str
    calls: list[tuple[Call, str]]


TARGETS = {
    "kilo": Target(
        dockerfile=COMPOSE_FILE.with_name("Dockerfile"),
        shell="bash",
        calls=[
            (("skill", {"name": "tidy"}), "blue broom"),
            (("grep", {"pattern": "latte"}), "[grep] Found 1 match"),
            (("glob", {"pattern": "*.json"}), "[glob] /workspace/project/shop.json"),
        ],
    ),
    "claude-code": Target(
        dockerfile=CLAUDE_COMPOSE_FILE.with_name("Dockerfile"),
        shell="Bash",
        calls=[(("Skill", {"skill": "tidy"}), "[Skill] Launching skill: tidy")],
    ),
}


@pytest.mark.parametrize("name", TARGETS)
def test_the_harness_its_tools_and_everyday_commands_work_in_its_container(name, tmp_path):
    target = TARGETS[name]
    script = target.calls + [((target.shell, {"command": command, "description": label}), output) for label, (command, output) in COMMANDS.items()]

    with ScriptedModel([call for call, _ in script]) as model:
        expect = [{"check": "skill_loaded", "skill": "tidy"}, *(said(output) for _, output in script)]
        run = whitney_run(tmp_path, name, model, expect, **RUN_AND_WAIT)

    assert (tmp_path / "junit.xml").exists(), f"Whitney ran nothing:\n{run.stderr[-3000:]}"
    failed = {case.get("name"): case[0].get("message") for case in ET.parse(tmp_path / "junit.xml").iter("testcase") if len(case)}
    assert failed == {}, f"The tools returned:\n{model.last_reply}\n\nWhitney printed:\n{run.stderr[-3000:]}"
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-3000:]
    [report] = (tmp_path / "results").glob("*.md")
    [version] = re.findall(r"^ARG \w+_VERSION=(\S+)", target.dockerfile.read_text(encoding="utf-8"), re.MULTILINE)
    assert f"Harness: `{version}" in report.read_text(encoding="utf-8")


def test_claude_codes_container_knows_what_the_newest_models_cost(tmp_path):
    """Claude Code guesses the cost of a model it doesn't know, and `--max-cost-usd` goes by its figure."""
    with ScriptedModel([("Bash", {"command": "echo hello"})]) as model:
        run = whitney_run(tmp_path, "claude-code", model, [said("hello")], "anthropic/claude-sonnet-5-6", **RUN_AND_WAIT)

    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-3000:]
    events = [json.loads(line) for log in _logs(tmp_path) for sample in log.samples for line in sample.store["kilo_run"]["events"].splitlines()]
    used = [event["modelUsage"]["claude-sonnet-5-6"] for event in events if event["type"] == "result"]
    assert [usage["costBasis"] for usage in used] == ["list", "list"]  # its price list, not a guess, in the baseline and the template
    # Two model calls a run, each of 1,000 tokens in at $2 a million and 100 out at $10.
    assert [usage["costUSD"] for usage in used] == [pytest.approx(0.006), pytest.approx(0.006)]


def _logs(folder: Path) -> list[EvalLog]:
    return [read_eval_log(info) for info in list_eval_logs(str(folder / "logs"))]
