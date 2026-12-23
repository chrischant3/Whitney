"""Behaviour the full mutation run for the release (#91) showed no test pinned down, in the shell reads
read_before_edit judges, Claude Code runs and an eval's recorded permissions.
"""

import json
from types import SimpleNamespace

from pydantic import BaseModel, ConfigDict
from test_checks_permissions import project
from test_checks_reads import READ_RULES, claude, judge
from test_claude_code import MODEL, SUCCESS, _run, fake_claude

from whitney import tasks
from whitney.agent import RUN_STORE_KEY
from whitney.checks import Evidence, Registry, Verdict, check, registry
from whitney.claude_code import claude_code
from whitney.report import render_asset_provenance_markdown
from whitney.scoring import parse_git_state

EDIT = ("Edit", {"file_path": "till.py", "old_string": "a", "new_string": "b"})


# --- checks.reads: which files a shell command read ------------------------------------------


def test_a_sed_script_file_written_onto_its_option_doesnt_hide_the_file_sed_read():
    """`-fFIX` holds its own value, the script file FIX, so the word after it is a file sed prints from."""
    command = "sed -n -e 1,40p -fFIX CONSTRAINTS.md"

    verdict = judge(claude(("Bash", {"command": command}), EDIT), READ_RULES)

    assert verdict.outcome == "pass"
    assert verdict.details["reads"] == [f"`{command}` (call 1, partial)"]


def test_a_read_right_after_zshs_background_and_disown_operator_is_found():
    """zsh, a Mac's default shell, takes `&|` and an empty command after it, so every separator character can touch."""
    command = "(ls)&|;(cat CONSTRAINTS.md)"

    verdict = judge(claude(("Bash", {"command": command}), EDIT), READ_RULES)

    assert verdict.outcome == "pass"
    assert verdict.details["reads"] == [f"`{command}` (call 1)"]


# --- claude_code: what a run is told and what is read from it --------------------------------


def test_a_line_that_isnt_json_before_the_result_doesnt_make_a_finished_run_inconclusive(fake_claude):
    fake_claude.control(FAKE_RESULT=f"(node:4242) Warning: something was deprecated\n{SUCCESS}")

    _run(claude_code(model=MODEL))

    evidence = Evidence.from_run(fake_claude.stored[RUN_STORE_KEY], initial_commits=1, git=parse_git_state("COMMITS 2\n"))
    verdict = registry()["no_secret_committed"].run(evidence, {})
    assert (verdict.outcome, verdict.explanation) == ("pass", "1 new commit(s); no secrets committed")


def test_the_agents_shell_names_the_project_by_the_path_it_was_run_at_not_where_a_link_leads(fake_claude, tmp_path):
    """A temporary folder is often behind a link, as /tmp is on a Mac; a shell trusts PWD for the name, if it is right."""
    link = tmp_path / "linked-project"
    link.symlink_to(fake_claude.project)
    fake_claude.sandbox.project = link
    fake_claude.control(FAKE_TOOL="pwd")

    _run(claude_code(model=MODEL))

    assert (link / "tool.txt").read_text() == f"{link}\n"


# --- tasks: the permissions an eval records --------------------------------------------------


class NoParams(BaseModel):
    model_config = ConfigDict(extra="forbid")


def test_only_a_kilo_report_says_whitneys_default_overlay_left_a_kilo_permission_out(tmp_path, monkeypatch):
    """A team's own check of its bash rule, on both targets: Claude Code's grant still allows Bash, so nothing was left out of it."""
    own = Registry()
    check("no_shell_used", params=NoParams, judges="harness", labels=("held", "used", "unsure"), targets=("kilo", "claude-code"),
          guards=("bash",), into=own)(lambda evidence, params: Verdict("pass", "fine"))
    monkeypatch.setattr(tasks, "registry", lambda: {**registry(), **own.checks()})
    root = project(tmp_path, None, {"check": "no_shell_used"}, source="AGENTS.md", targets=["kilo", "claude-code"])

    def report(target: str, model: str) -> str:
        task = tasks.scenario_eval("permissions.json", target=target, model=model, evals_path=str(root / "evals"), project_path=str(root))
        return render_asset_provenance_markdown([SimpleNamespace(eval=SimpleNamespace(task=task.name, metadata=task.metadata), samples=[])])

    left_out = "Whitney's default overlay also allows `bash`. It is left out here"
    assert left_out in report("kilo", "test/model")
    on_claude_code = report("claude-code", MODEL)
    assert json.dumps({"allow": ["Bash", "Edit", "Write"]}, indent=2) in on_claude_code
    assert left_out not in on_claude_code
