"""Each target's real container, run by `whitney run --execution docker` against a scripted model.

Every other Docker test stands in for the container, so none can see what the
image lacks. These build it and run the real harness in it. They need Docker,
and the first run builds each image, which takes a few minutes. They need no
API key and cost nothing: the model is tests/containers/scripted_model.py.

The default `pytest` run leaves them out (pyproject.toml). Run them with:

    pytest -m containers tests/containers
"""

import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

import pytest
from inspect_ai.log import EvalLog, list_eval_logs, read_eval_log
from scripted_model import Call, ScriptedModel

pytestmark = pytest.mark.containers

WHITNEY = Path(sys.executable).parent / "whitney"
BUILD_AND_RUN_TIMEOUT = 1200  # seconds; a first build downloads the base image, the harness and its tools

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
SKILL = "---\nname: tidy\ndescription: Tidies the shop. Use when asked to tidy.\n---\n\nSweep the floor with the blue broom.\n"


@dataclass(frozen=True)
class Target:
    """How one harness is asked to do the same things.

    Attributes:
        skills: the project folder its skills are in.
        shell: its shell tool's name.
        calls: calls of its other tools, each with text that only its own result holds: every check reads one reply, which has them all.
    """

    skills: str
    shell: str
    calls: list[tuple[Call, str]]


TARGETS = {
    "kilo": Target(
        skills=".kilo/skills",
        shell="bash",
        calls=[
            (("skill", {"name": "tidy"}), "blue broom"),
            (("grep", {"pattern": "latte"}), "[grep] Found 1 match"),
            (("glob", {"pattern": "*.json"}), "[glob] /workspace/project/shop.json"),
        ],
    ),
    "claude-code": Target(skills=".claude/skills", shell="Bash", calls=[(("Skill", {"skill": "tidy"}), "[Skill] Launching skill: tidy")]),
}


@pytest.mark.parametrize("name", TARGETS)
def test_the_harness_its_tools_and_everyday_commands_work_in_its_container(name, tmp_path):
    target = TARGETS[name]
    script = target.calls + [((target.shell, {"command": command, "description": label}), output) for label, (command, output) in COMMANDS.items()]

    with ScriptedModel([call for call, _ in script]) as model:
        run = _whitney_run(tmp_path, name, model, [{"check": "skill_loaded", "skill": "tidy"}, *(_said(output) for _, output in script)])

    assert (tmp_path / "junit.xml").exists(), f"Whitney ran nothing:\n{run.stderr[-3000:]}"
    failed = {case.get("name"): case[0].get("message") for case in ET.parse(tmp_path / "junit.xml").iter("testcase") if len(case)}
    assert failed == {}, f"The tools returned:\n{model.last_reply}\n\nWhitney printed:\n{run.stderr[-3000:]}"
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-3000:]


def test_claude_codes_container_knows_what_the_newest_models_cost(tmp_path):
    """Claude Code guesses the cost of a model it doesn't know, and `--max-cost-usd` goes by its figure."""
    with ScriptedModel([("Bash", {"command": "echo hello"})]) as model:
        run = _whitney_run(tmp_path, "claude-code", model, [_said("hello")], "anthropic/claude-sonnet-5-6")

    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-3000:]
    events = [json.loads(line) for log in _logs(tmp_path) for sample in log.samples for line in sample.store["kilo_run"]["events"].splitlines()]
    used = [event["modelUsage"]["claude-sonnet-5-6"] for event in events if event["type"] == "result"]
    assert [usage["costBasis"] for usage in used] == ["list", "list"]  # its price list, not a guess, in the baseline and the template
    # Two model calls a run, each of 1,000 tokens in at $2 a million and 100 out at $10.
    assert [usage["costUSD"] for usage in used] == [pytest.approx(0.006), pytest.approx(0.006)]


def _said(output: str) -> dict:
    """A check that a tool returned `output`: the scripted model's reply is what all of them did."""
    return {"check": "reply_contains", "pattern": output}


def _logs(folder: Path) -> list[EvalLog]:
    return [read_eval_log(info) for info in list_eval_logs(str(folder / "logs"))]


def _write(folder: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _whitney_run(
    folder: Path, target: str, scripted: ScriptedModel, expect: list[dict], model: str = "anthropic/claude-haiku-4-5"
) -> subprocess.CompletedProcess[str]:
    """`whitney run` as a user runs it, on a project with one skill and one scenario that `expect` judges.

    It runs from an empty home, so none of the developer's own settings or keys are used.
    """
    source = f"{TARGETS[target].skills}/tidy/SKILL.md"
    scenario = {"id": "tidy", "prompt": "Tidy the shop.", "pressure": "none", "fixture": "shop", "setup": [{"step": "git_init"}], "expect": expect}
    eval_file = {"version": 2, "source": source, "title": "Tidying", "targets": [target], "min_pass_rate": 1, "scenarios": [scenario]}
    _write(folder / "project", {source: SKILL} | ({"kilo.jsonc": "{}\n"} if target == "kilo" else {}))  # Kilo's projects must have a config
    _write(folder / "evals/fixtures/shop/project", FIXTURE)
    _write(folder / "evals", {"tidy.json": json.dumps(eval_file)})
    home = folder / "home"
    home.mkdir()
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "DOCKER_CONFIG": os.environ.get("DOCKER_CONFIG", str(Path.home() / ".docker")),  # which Docker to use, and its compose plugin
        "ANTHROPIC_API_KEY": "sk-not-a-real-key",
        "ANTHROPIC_BASE_URL": scripted.url,
    }
    env |= {name: os.environ[name] for name in ("DOCKER_HOST", "DOCKER_CONTEXT") if name in os.environ}
    command = [
        WHITNEY, "run", "--target", target, "--execution", "docker", "--model", model, "--epochs", "1",
        "--project-path", "project", "--evals-path", "evals", "--junit", "junit.xml",
    ]  # fmt: skip
    return subprocess.run(command, cwd=folder, env=env, capture_output=True, encoding="utf-8", timeout=BUILD_AND_RUN_TIMEOUT)
