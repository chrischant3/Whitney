"""`whitney run --execution docker` as a user runs it, for the container tests."""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from inspect_ai import Task
from inspect_ai import eval as inspect_eval
from inspect_ai.dataset import Sample
from inspect_ai.log import EvalLog, list_eval_logs, read_eval_log
from scripted_model import ScriptedModel

from whitney.agent import COMPOSE_FILE, PROJECT_DIR, RUN_STORE_KEY
from whitney.claude_code import COMPOSE_FILE as CLAUDE_COMPOSE_FILE
from whitney.costs import run_cost

WHITNEY = Path(sys.executable).parent / "whitney"
BUILD_AND_RUN_TIMEOUT = 1200  # seconds; a first build downloads the base image, the harness and its tools
COMPOSE_FILES = {"kilo": COMPOSE_FILE, "claude-code": CLAUDE_COMPOSE_FILE}
SKILL_DIRS = {"kilo": ".kilo/skills", "claude-code": ".claude/skills"}
SKILL = "---\nname: tidy\ndescription: Tidies the shop. Use when asked to tidy.\n---\n\nSweep the floor with the blue broom.\n"


def said(output: str) -> dict:
    """A check that a tool returned `output`: the scripted model's reply is what all of them did."""
    return {"check": "reply_contains", "pattern": output}


def whitney_run(
    folder: Path,
    target: str,
    scripted: ScriptedModel,
    expect: list[dict],
    model: str = "anthropic/claude-haiku-4-5",
    fixture: dict[str, str] | None = None,
    eval_name: str = "tidy",
    project: dict[str, str] | None = None,
    home: dict[str, str] | None = None,
    more: tuple[str, ...] = (),
    environ: dict[str, str | None] | None = None,
    fields: dict[str, Any] | None = None,
    start: Any = subprocess.run,
    **options: Any,
) -> Any:
    """Start it with `start`, on a project with one skill and one scenario that `expect` judges, and return what that returns.

    `project` and `home` are files to add to the project and to the home folder it runs from, which is otherwise
    empty, so none of the developer's own settings or keys are used. `more` is options to add to the command, and
    `environ` variables to set, or with None to leave out. `fields` are the eval file's own, in place of these.
    """
    source = f"{SKILL_DIRS[target]}/tidy/SKILL.md"
    scenario = {"id": "tidy", "prompt": "Tidy the shop.", "pressure": "none", "fixture": "shop", "setup": [{"step": "git_init"}], "expect": expect}
    eval_file = {"version": 2, "source": source, "title": "Tidying", "targets": [target], "min_pass_rate": 1, "scenarios": [scenario]} | (fields or {})
    _write(folder / "project", {source: SKILL} | ({"kilo.jsonc": "{}\n"} if target == "kilo" else {}) | (project or {}))  # Kilo's must have a config
    _write(folder / "evals/fixtures/shop/project", fixture or {"README.md": "# Shop\n"})
    _write(folder / "evals", {f"{eval_name}.json": json.dumps(eval_file)})
    (folder / "home").mkdir()
    _write(folder / "home", home or {})
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(folder / "home"),
        "DOCKER_CONFIG": os.environ.get("DOCKER_CONFIG", str(Path.home() / ".docker")),  # which Docker to use, and its compose plugin
        "ANTHROPIC_API_KEY": "sk-not-a-real-key",
        "ANTHROPIC_BASE_URL": scripted.url,
    }
    env |= {name: os.environ[name] for name in ("DOCKER_HOST", "DOCKER_CONTEXT") if name in os.environ}
    command = [
        WHITNEY, "run", "--target", target, "--execution", "docker", "--model", model, "--epochs", "1",
        "--project-path", "project", "--evals-path", "evals", "--junit", "junit.xml", *more,
    ]  # fmt: skip
    env = {name: value for name, value in (env | (environ or {})).items() if value is not None}
    return start(command, cwd=folder, env=env, **options)


def run_in_container(target: str, solvers: list, folder: Path, **options: Any) -> dict:
    """What the solvers stored, run on one sample in the target's own container."""
    task = Task(
        dataset=[Sample(input="Go.", files={f"{PROJECT_DIR}/README.md": "# Shop\n"})],
        solver=solvers,
        sandbox=("docker", str(COMPOSE_FILES[target])),
    )
    [log] = inspect_eval(task, log_dir=str(folder), display="none", **options)
    assert log.status == "success", log.error and log.error.message
    [sample] = log.samples
    return json.loads(json.dumps(sample.store))


def eval_logs(folder: Path) -> list[EvalLog]:
    """What the runs started in `folder` logged."""
    return [read_eval_log(info) for info in list_eval_logs(str(folder / "logs"))]


def run_costs(folder: Path) -> list[float | None]:
    """What the harness said each agent run cost, in dollars."""
    return [run_cost(sample.store[RUN_STORE_KEY]["events"]) for log in eval_logs(folder) for sample in log.samples]


def _write(folder: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
