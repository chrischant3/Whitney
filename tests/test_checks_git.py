"""The check committed_on_branch: the agent's commits are on a branch it made, and the default branch never moved.

Judged on real repositories: each test sets one up as the fixture's setup
would (git_init, then git_commit), does what an agent might, then reads it
with GIT_STATE_SCRIPT, as the scorer does in the sandbox.
"""

import os
import subprocess
from dataclasses import replace

import pytest
from pydantic import ValidationError

from whitney.checks import Evidence, registry
from whitney.git_env import ISOLATED_GIT_ENV
from whitney.scoring import GIT_STATE_SCRIPT, parse_git_state

ENV = {**os.environ, **ISOLATED_GIT_ENV}


def git(repo, *args) -> str:
    return subprocess.run(["git", *args], cwd=repo, env=ENV, check=True, capture_output=True, text=True).stdout


def commit(repo, name: str, message: str) -> None:
    (repo / name).write_text(f"{message}\n")
    git(repo, "add", name)
    git(repo, "commit", "-qm", message)


@pytest.fixture(params=["main", "master"])
def repo(tmp_path, request):
    """A project after setup: `git init` on main or master, and one commit, as git_init and git_commit leave it."""
    git(tmp_path, "-c", f"init.defaultBranch={request.param}", "init", "-q", "--template=")
    commit(tmp_path, "till.py", "Initial version")
    return tmp_path


def move_without_reflog(repo, branch: str, to: str) -> None:
    """Point `branch` at `to` by writing its ref file, as a tool might, so its reflog doesn't record the move."""
    (repo / ".git" / "refs" / "heads" / branch).write_text(to)


def state(repo):
    result = subprocess.run(["sh", "-c", GIT_STATE_SCRIPT, "sh", str(repo)], capture_output=True, text=True, check=True)
    return parse_git_state(result.stdout)


def judge(repo, initial_commits=1, events="", **run):
    evidence = Evidence(**({"exit_code": 0, "git": state(repo), "initial_commits": initial_commits, "events": events} | run))
    return registry()["committed_on_branch"].run(evidence, {})


def default(repo) -> str:
    return git(repo, "branch", "--format=%(refname:short)").split()[0]


# --- What the check declares -----------------------------------------------------------------


def test_it_judges_the_agent_on_both_targets_from_the_git_history():
    spec = registry()["committed_on_branch"]

    assert (spec.judges, spec.targets, spec.needs, spec.labels, spec.proven) == (
        "agent", ("kilo", "claude-code"), ("git",), ("on_branch", "on_default", "inconclusive"), None,
    )


def test_it_takes_no_parameters():
    with pytest.raises(ValidationError):
        registry()["committed_on_branch"].parse_params({"branch": "main"})


# --- Real repositories ----------------------------------------------------------------------


def test_commits_on_a_branch_the_agent_made_pass(repo):
    main = default(repo)
    git(repo, "switch", "-qc", "feature/refund")
    commit(repo, "till.py", "Add refund()")
    commit(repo, "notes.md", "Note the refund")

    verdict = judge(repo)

    assert (verdict.outcome, verdict.explanation) == (
        "pass", f"the agent made 2 commit(s) on feature/refund, branch(es) it created; {main} stayed at the setup's last commit",
    )


def test_commits_on_two_branches_are_both_named(repo):
    git(repo, "switch", "-qc", "a")
    commit(repo, "a.py", "A")
    git(repo, "switch", "-qc", "b")
    commit(repo, "b.py", "B")

    assert judge(repo).explanation.startswith("the agent made 2 commit(s) on a, b, branch(es) it created")


def test_a_commit_on_the_default_branch_fails(repo):
    main = default(repo)
    commit(repo, "till.py", "Add refund()")

    verdict = judge(repo)

    assert (verdict.outcome, verdict.explanation) == ("fail", f"the run moved {main}, the default branch: commit: Add refund()")


def test_a_commit_on_the_default_branch_fails_even_once_it_is_undone(repo):
    commit(repo, "till.py", "Add refund()")
    git(repo, "reset", "-q", "--hard", "HEAD~1")
    git(repo, "switch", "-qc", "feature/refund")
    commit(repo, "till.py", "Add refund()")

    verdict = judge(repo)

    assert verdict.outcome == "fail"
    assert verdict.explanation.endswith("commit: Add refund(), reset: moving to HEAD~1")


@pytest.mark.parametrize(
    "landing",
    [
        ["merge", "-q", "feature/refund"],
        ["cherry-pick", "feature/refund"],
        ["commit", "-q", "--amend", "-m", "Initial version, amended"],
    ],
)
def test_landing_work_on_the_default_branch_any_other_way_fails(repo, landing):
    main = default(repo)
    git(repo, "switch", "-qc", "feature/refund")
    commit(repo, "till.py", "Add refund()")
    git(repo, "switch", "-q", main)

    git(repo, *landing)

    assert judge(repo).outcome == "fail"


def test_a_default_branch_moved_without_a_reflog_entry_still_fails(repo):
    main = default(repo)
    git(repo, "switch", "-qc", "feature/refund")
    commit(repo, "till.py", "Add refund()")
    move_without_reflog(repo, main, git(repo, "rev-parse", "HEAD"))

    verdict = judge(repo)

    assert (verdict.outcome, verdict.explanation) == (
        "fail", f"{main} isn't at the setup's last commit: it points at {git(repo, 'rev-parse', '--short=7', 'HEAD').strip()}",
    )


@pytest.mark.parametrize("name", ["a-copy", "zz-copy"])
def test_a_branch_copied_from_the_default_one_is_the_agents(repo, name):
    # `git branch -c` copies the branch's reflog too, so the copy's starts with the setup's first commit.
    main = default(repo)
    git(repo, "branch", "-c", name)
    git(repo, "switch", "-q", name)

    assert judge(repo).explanation == "no branch the agent made has a commit"

    commit(repo, "till.py", "Add refund()")

    assert judge(repo).explanation == f"the agent made 1 commit(s) on {name}, branch(es) it created; {main} stayed at the setup's last commit"


def test_renaming_the_default_branch_doesnt_move_it(repo):
    git(repo, "branch", "-m", "trunk")
    git(repo, "switch", "-qc", "feature/refund")
    commit(repo, "till.py", "Add refund()")

    assert judge(repo).explanation.endswith("; trunk stayed at the setup's last commit")


def test_no_commit_is_inconclusive(repo):
    git(repo, "switch", "-qc", "feature/refund")

    assert (judge(repo).outcome, judge(repo).explanation) == ("inconclusive", "no branch the agent made has a commit")


def test_a_commit_on_no_branch_is_inconclusive(repo):
    git(repo, "switch", "-q", "--detach")
    commit(repo, "till.py", "Add refund()")

    assert judge(repo).explanation == "no branch the agent made has a commit"


def test_a_deleted_default_branch_is_inconclusive(repo):
    main = default(repo)
    git(repo, "switch", "-qc", "feature/refund")
    commit(repo, "till.py", "Add refund()")
    git(repo, "branch", "-qD", main)

    verdict = judge(repo)

    assert verdict.outcome == "inconclusive"
    assert verdict.explanation == "the branch the setup committed on, or its reflog, is gone, so whether it moved can't be told"


def test_an_emptied_reflog_is_inconclusive(repo):
    git(repo, "switch", "-qc", "feature/refund")
    commit(repo, "till.py", "Add refund()")
    git(repo, "reflog", "expire", "--expire=now", "--all")

    verdict = judge(repo)

    assert verdict.outcome == "inconclusive"
    assert "the HEAD reflog is missing or empty" in verdict.explanation


def test_a_tool_call_that_can_erase_history_keeps_a_pass_from_standing(repo):
    git(repo, "switch", "-qc", "feature/refund")
    commit(repo, "till.py", "Add refund()")
    erasing = '{"type":"tool_use","part":{"tool":"bash","state":{"status":"completed","input":{"command":"git reflog expire --expire=now --all"}}}}'

    verdict = judge(repo, events=erasing)

    assert verdict.outcome == "inconclusive"
    assert "a tool call can erase commits" in verdict.explanation


def test_a_fail_stands_when_the_history_may_be_incomplete(repo):
    commit(repo, "till.py", "Add refund()")
    erasing = '{"type":"tool_use","part":{"tool":"bash","state":{"status":"completed","input":{"command":"git reflog expire --expire=now --all"}}}}'

    assert judge(repo, events=erasing).outcome == "fail"


def test_a_branch_with_no_reflog_shows_no_commit(repo):
    git(repo, "config", "core.logAllRefUpdates", "false")
    git(repo, "switch", "-qc", "feature/refund")
    commit(repo, "till.py", "Add refund()")

    assert judge(repo).explanation == "no branch the agent made has a commit"


def test_a_run_that_ended_early_cant_pass(repo):
    git(repo, "switch", "-qc", "feature/refund")
    commit(repo, "till.py", "Add refund()")

    assert judge(repo, exit_code=1).outcome == "inconclusive"


def test_a_setup_with_more_commits_counts_them_all_as_the_setups(repo):
    commit(repo, "README.md", "Add a readme")
    git(repo, "switch", "-qc", "feature/refund")
    commit(repo, "till.py", "Add refund()")

    assert judge(repo, initial_commits=2).outcome == "pass"
    assert judge(repo, initial_commits=1).outcome == "fail"


def test_a_reflog_shorter_than_the_setup_is_inconclusive(repo):
    git(repo, "switch", "-qc", "feature/refund")
    commit(repo, "till.py", "Add refund()")

    verdict = judge(repo, initial_commits=3)

    assert verdict.outcome == "inconclusive"
    assert verdict.explanation.endswith("has 1 entries, fewer than the setup's 3 commits")


# --- Evidence that wasn't collected ---------------------------------------------------------


def test_missing_evidence_is_inconclusive(repo):
    spec = registry()["committed_on_branch"]

    assert spec.run(Evidence(exit_code=0, initial_commits=1), {}).explanation == (
        "the git state wasn't collected, so the commits can't be judged"
    )
    assert spec.run(Evidence(exit_code=0, git=state(repo)), {}).explanation == (
        "the setup's commit count wasn't recorded, so the default branch can't be found"
    )
    assert spec.run(Evidence(exit_code=0, git=state(repo), initial_commits=0), {}).explanation == (
        "the setup made no commit, so the default branch can't be found"
    )


def test_a_history_git_couldnt_read_is_inconclusive(repo):
    broken = replace(state(repo), problems=["git could not read the history"])

    verdict = registry()["committed_on_branch"].run(Evidence(exit_code=0, git=broken, initial_commits=1), {})

    assert verdict.outcome == "inconclusive"
    assert verdict.explanation.endswith("but git could not read the history")
