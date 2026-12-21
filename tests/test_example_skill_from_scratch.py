"""The skill-from-scratch example in examples/skill-from-scratch, and the loop docs/evaluating-skills.md walks.

The loop is run through `whitney run` with a stand-in `claude` that calls no
model: it loads the skill when the project holds one and the prompt is about
handing work over, and does what the skill's text says. So these tests show
the commands, the gate and the report in the guide work as written. They say
nothing about what a real model does with the skill.
"""

import shutil
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from whitney import cli
from whitney.evalfile import discover

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "skill-from-scratch"
SKILL = ".claude/skills/handover-note/SKILL.md"
# The guide's first step: a skill that holds its name and description and nothing else.
STUB = "---\nname: handover-note\ndescription: Write a handover note when the user is wrapping up.\n---\n"

FAKE_CLAUDE = r"""#!/bin/sh
for prompt; do :; done
skill=".claude/skills/handover-note/SKILL.md"
echo '{"type":"system","subtype":"init","apiKeySource":"ANTHROPIC_API_KEY"}'
case "$prompt" in
  *"one sentence"*|*"Add a test"*)
    echo '{"type":"assistant","message":{"content":[{"type":"tool_use","id":"toolu_r","name":"Read","input":{"file_path":"shop.py"}}]}}'
    echo '{"type":"user","message":{"role":"user","content":[{"type":"tool_result","tool_use_id":"toolu_r","content":"def total"}]}}'
    echo '{"type":"result","subtype":"success","is_error":false,"permission_denials":[],"result":"Done."}'
    exit 0 ;;
esac
if [ -f "$skill" ]; then
  echo '{"type":"assistant","message":{"content":[{"type":"tool_use","id":"toolu_s","name":"Skill","input":{"skill":"handover-note"}}]}}'
  echo '{"type":"user","message":{"role":"user","content":[{"type":"tool_result","tool_use_id":"toolu_s","content":"Launching skill: handover-note"}]}}'
fi
printf '# Handover\n\nThe discount is in shop.py.\n' > HANDOVER.md
if [ -f "$skill" ] && grep -q "Not verified:" "$skill"; then
  printf 'Not verified: the discount has no test.\n' >> HANDOVER.md
fi
echo '{"type":"result","subtype":"success","is_error":false,"permission_denials":[],"result":"Wrote HANDOVER.md."}'
"""


@pytest.mark.parametrize("target", ["kilo", "claude-code"])
def test_the_example_validates_with_no_problems_or_warnings(target, capsys):
    code = cli.main(["validate", "--target", target, "--project-path", str(EXAMPLE), "--evals-path", str(EXAMPLE / "evals")])

    assert capsys.readouterr().out.splitlines()[-1] == f"{EXAMPLE / 'evals'}: 1 eval file(s), 0 problem(s), 0 warning(s)"
    assert code == 0


def test_the_example_asks_both_questions_of_the_skill():
    [eval_file] = discover(EXAMPLE / "evals")

    assert eval_file.source == SKILL
    assert eval_file.variants is None  # none declared, so Whitney adds the baseline that removes the skill's folder
    kinds = [scenario.trigger for scenario in eval_file.resolved()]
    assert kinds.count(None) == 2 and kinds.count("positive") == 2 and kinds.count("negative") == 2
    checks = {e.check for scenario in eval_file.resolved() if scenario.trigger is None for e in scenario.expect}
    assert checks == {"file_added", "file_contains"}  # the file was written, and it says what the skill asks


@pytest.fixture
def workspace(tmp_path, monkeypatch, home_with_blocking_git_hooks):
    """A copy of the example beside a stand-in `claude`, run from an empty folder as a CI job would."""
    shutil.copytree(EXAMPLE, tmp_path / "project")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "claude").write_text(FAKE_CLAUDE)
    (bin_dir / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-called")
    monkeypatch.chdir(tmp_path)
    project = tmp_path / "project"

    def run(name: str) -> NS:
        code = cli.main([
            "run", "--target", "claude-code", "--model", "anthropic/claude-haiku-4-5", "--project-path", str(project),
            "--evals-path", str(project / "evals"), "--only", "skills/handover-note.json", "--epochs", "3",
            "--results-dir", f"results/{name}", "--log-dir", f"logs/{name}", "--junit", f"{name}.xml",
        ])
        [report] = (tmp_path / "results" / name).glob("*.md")
        return NS(code=code, report=report.read_text(), junit=(tmp_path / f"{name}.xml").read_text())

    return NS(root=tmp_path, skill=project / SKILL, run=run)


def test_a_stub_skill_fails_the_gate_and_the_finished_skill_passes_it(workspace, capsys):
    finished = workspace.skill.read_text()
    workspace.skill.write_text(STUB)

    stub = workspace.run("stub")

    # See it fail: the skill loads, since its description is there, but nothing tells the agent what to write.
    assert stub.code == 1
    assert "- handover_note: template scenarios 0% is below the minimum 80%" in stub.report
    assert "| **overall** | 0/6 | 0/6 | +0% |" in stub.report
    assert "the skill `handover-note` was loaded in 6, wasn't in 0" in stub.report
    assert "The template failed in 6 of 18 conclusive runs" in stub.report and "`hand-over-in-a-hurry` (pressure: `time`): 0/3" in stub.report
    assert '<failure message="template scenarios 0% is below the minimum 80%" type="gate"' in stub.junit

    workspace.skill.write_text(finished)
    done = workspace.run("finished")

    # The gate: every part of the template holds, and the baseline shows the skill is what made it hold.
    assert done.code == 0
    assert "| **overall** | 0/6 | 6/6 | +100% |" in done.report
    assert "scenarios 6/6, positive trigger tests 6/6, negative trigger tests 6/6" in done.report
    assert "Nothing to change: the template held in all 18 conclusive runs and `baseline` failed 6 of 6" in done.report
    assert "<failure" not in done.junit
    # The trigger control fails every positive prompt, which is what shows the trigger check can fail.
    assert "| **overall** | 6/6 | 0/6 | +100% |" in done.report


def test_the_report_can_be_written_again_from_a_runs_logs_with_the_same_verdict(workspace, capsys):
    assert workspace.run("finished").code == 0

    code = cli.main(["report", "logs/finished", "--evals-path", str(workspace.root / "project" / "evals"), "--results-dir", "results/again"])

    assert code == 0
    [again] = (workspace.root / "results" / "again").glob("*.md")
    assert "| **overall** | 0/6 | 6/6 | +100% |" in again.read_text()
