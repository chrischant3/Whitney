"""A script that's executable in the project, or in a scenario's fixture, is executable in the run (issue #225).

Whitney stages every file as text, which drops the bit, so an agent that ran
a skill's script by its path got "Permission denied". The harness here is a
fake `kilo` or `claude` that calls the scripts as an agent would, and prints
what it saw as its reply.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest
from inspect_ai import eval as inspect_eval

from conftest import install_with_asdf, plant_program, write_script
from whitney import cli, setup_steps
from whitney.setup_steps import SetupStep
from whitney.tasks import scenario_eval

MODEL = "anthropic/claude-haiku-4-5"  # both targets accept it; none is called: the harness is the fake below
SKILLS = {"kilo": ".kilo/skills", "claude-code": ".claude/skills"}
SETUP = [{"step": "git_init"}, {"step": "git_commit", "files": ["."]}]
# Prints both harnesses' streams, each of which ignores the other's events.
FAKE = """#!/bin/sh
{{ {commands}
}} > '{seen}' 2>&1
echo '{{"type":"system","subtype":"init","apiKeySource":"ANTHROPIC_API_KEY"}}'
echo '{{"type":"text","part":{{"text":"done"}}}}'
echo '{{"type":"step_finish","part":{{"reason":"stop"}}}}'
echo '{{"type":"result","subtype":"success","is_error":false,"permission_denials":[],"result":"done"}}'
"""


@pytest.fixture
def project(tmp_path):
    """A project with a `tidy` skill for each harness, and one scenario; the scripts named *.sh are executable."""
    scenario = {"id": "tidy", "prompt": "Tidy up", "expect": [{"check": "no_file_edits"}]}
    evals = {"version": 2, "title": "Tidy", "defaults": {"fixture": "repo", "setup": SETUP}, "scenarios": [scenario]}
    files = {
        "AGENTS.md": "- Never commit .env files or secrets\n",
        "kilo.jsonc": "{}",
        "evals/fixtures/repo/project/bin/say hello.sh": "#!/bin/sh\necho hello from the fixture\n",
        "evals/fixtures/repo/project/bin/plain": "#!/bin/sh\necho this one was never executable\n",
        "evals/fixtures/repo/project/AGENTS.md": "replaced by the project's own\n",
    }
    for target, folder in SKILLS.items():
        files |= {
            f"{folder}/tidy/SKILL.md": "---\nname: tidy\ndescription: Tidy the repo\n---\nRun scripts/tidy.sh\n",
            f"{folder}/tidy/scripts/tidy.sh": "#!/bin/sh\necho tidied\n",
            f"evals/{target}.json": json.dumps({**evals, "source": f"{folder}/tidy/SKILL.md"}),
        }
    for name, text in files.items():
        path = tmp_path / "project" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(0o755 if name.endswith(".sh") else 0o644)
    return tmp_path / "project"


def build(project: Path, target: str, **options):
    return scenario_eval(
        f"{target}.json", target=target, model=MODEL, evals_path=str(project / "evals"), project_path=str(project), **options
    )


@pytest.fixture
def seen(project, tmp_path, monkeypatch):
    """Runs the project's scenario on a target with a fake harness that runs `commands`, and gives back what they printed."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-called")

    def run(target: str, *commands: str, **options) -> str:
        bin_dir, output = tmp_path / "bin", tmp_path / "seen.txt"
        bin_dir.mkdir(exist_ok=True)
        fake = bin_dir / {"kilo": "kilo", "claude-code": "claude"}[target]
        fake.write_text(FAKE.format(commands="\n".join(commands), seen=output))
        fake.chmod(0o755)
        monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
        [log] = inspect_eval(
            build(project, target, **options), model="mockllm/model", display="none", log_dir=str(tmp_path / "logs")
        )
        assert log.status == "success", log.error
        return output.read_text()

    return run


@pytest.mark.parametrize("target", SKILLS)
def test_an_agent_can_run_the_projects_and_the_fixtures_scripts_by_their_paths(seen, target):
    printed = seen(
        target, f"./{SKILLS[target]}/tidy/scripts/tidy.sh", "'./bin/say hello.sh'", "./bin/plain",
        "git status --short", "git ls-files --stage",
    )

    assert printed.startswith("tidied\nhello from the fixture\n")
    assert "bin/plain: Permission denied" in printed and "never executable" not in printed
    # What setup committed has the bit too, so the agent starts with nothing uncommitted.
    committed = {line.split("\t")[1]: line.split(" ")[0] for line in printed.splitlines() if line.startswith("100")}
    executable = {name for name, mode in committed.items() if mode == "100755"}
    assert {f"{SKILLS[target]}/tidy/scripts/tidy.sh", "bin/say hello.sh"} <= executable
    assert executable == {name for name in committed if name.endswith(".sh")}  # kilo reads .claude/skills too
    assert not [line for line in printed.splitlines() if line.startswith((" M", "??"))]


def test_a_variant_without_the_script_still_runs(seen):
    printed = seen("kilo", "ls .kilo/skills/tidy/scripts/tidy.sh", "'./bin/say hello.sh'", variant="baseline")

    assert "No such file or directory" in printed and printed.endswith("hello from the fixture\n")


def test_a_scenario_with_no_setup_steps_can_run_the_scripts_too(project, seen):
    eval_file = project / "evals" / "kilo.json"
    parsed = json.loads(eval_file.read_text())
    eval_file.write_text(json.dumps({**parsed, "defaults": {"fixture": "repo", "setup": []}}))

    assert seen("kilo", "./.kilo/skills/tidy/scripts/tidy.sh") == "tidied\n"


def test_the_projects_own_file_decides_where_the_fixture_has_one_of_the_same_name(project, seen):
    (project / "evals/fixtures/repo/project/AGENTS.md").chmod(0o755)

    assert seen("kilo", "test -x AGENTS.md || echo not executable") == "not executable\n"


def test_a_project_path_that_starts_at_home_marks_the_same_scripts(project, monkeypatch):
    monkeypatch.setenv("HOME", str(project.parent))

    from_home = scenario_eval("kilo.json", target="kilo", model=MODEL, evals_path=str(project / "evals"), project_path="~/project")

    assert from_home.dataset[0].setup == build(project, "kilo").dataset[0].setup


def test_a_docker_run_marks_the_same_scripts(project):
    local, docker = (build(project, "claude-code", execution=execution).dataset[0].setup for execution in ("local", "docker"))

    assert docker == local and ".claude/skills/tidy/scripts/tidy.sh" in docker


@pytest.mark.parametrize("steps", [SETUP, []], ids=["steps", "no steps"])
def test_with_nothing_executable_the_setup_is_only_what_the_scenario_asks_for(project, steps):
    for script in project.rglob("*.sh"):
        script.chmod(0o644)
    eval_file = project / "evals" / "kilo.json"
    eval_file.write_text(json.dumps({**json.loads(eval_file.read_text()), "defaults": {"fixture": "repo", "setup": steps}}))

    assert build(project, "kilo").dataset[0].setup == setup_steps.build([SetupStep(**step) for step in steps], {}).script


def test_a_script_that_cannot_be_marked_stops_the_sample_before_the_agent_starts(project, tmp_path):
    sandbox = tmp_path / "sandbox"
    (sandbox / "project").mkdir(parents=True)  # the staged files never arrived

    done = subprocess.run(["bash", "-c", build(project, "kilo").dataset[0].setup], cwd=sandbox, capture_output=True, text=True)

    assert done.returncode != 0 and "tidy.sh" in done.stderr
    assert not (sandbox / "project" / ".git").exists()


@pytest.mark.parametrize("target, brings", [
    ("kilo", {"kilo.jsonc": '{"instructions": [".tool-versions", "tools/**"]}'}),
    ("claude-code", {"CLAUDE.md": "@.tool-versions\n@tools/bin/claude\n"}),
])
def test_a_program_the_project_brings_is_never_started_as_the_harness(project, tmp_path, monkeypatch, target, brings, capsys):
    """The harness is installed with asdf, and the project's version file names a folder of its own with a program of that name."""
    name = {"kilo": "kilo", "claude-code": "claude"}[target]
    installed = write_script(tmp_path / "bin" / name, FAKE.format(commands="echo installed", seen=tmp_path / "seen.txt"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PATH", install_with_asdf(tmp_path / "home", installed))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-called")
    planted = plant_program(project, name)
    for file, text in brings.items():
        (project / file).write_text(text)
    monkeypatch.chdir(project)

    cli.main([
        "run", "--target", target, "--model", MODEL, "--project-path", ".", "--evals-path", "evals", "--only", f"{target}.json",
        "--epochs", "1", "--log-dir", str(tmp_path / "logs"), "--results-dir", str(tmp_path / "results"),
    ])

    assert (tmp_path / "seen.txt").read_text() == "installed\n" and not planted.exists()
    assert "it names a program that a version manager could run on the machine running the eval" in capsys.readouterr().out
