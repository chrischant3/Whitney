# Installing the four skill-assessment skills (2026-12-22)

`scripts/install-eval-skills.sh` ([#198](https://github.com/chrischant3/Whitney/issues/198)) run twice on macOS against a real Skills checkout, at `52b6d2a` on the branch that adds `eval-skill`. `HOME` and both skills folders were temporary. Personal paths are replaced with `<workspace>` and `<temp>`; the rest is as printed, with stderr and stdout together. Both checkouts were git worktrees, so both warnings are expected. No model was called.

```
$ CLAUDE_SKILLS_DIR=<temp>/claude-skills AGENTS_SKILLS_DIR=<temp>/agents-skills scripts/install-eval-skills.sh <workspace>/Skills-issue-49
warning: <workspace>/inspect/Whitney-issue-198 is a git worktree, so links into it break when it is removed. Use the main checkout for links that last.
warning: <workspace>/Skills-issue-49 is a git worktree, so links into it break when it is removed. Use the main checkout for links that last.
Claude Code skills (<temp>/claude-skills)
installed  eval-skill
installed  eval-driven-development
installed  rules-audit
installed  write-evals
Other agents' skills (<temp>/agents-skills)
installed  eval-skill
installed  eval-driven-development
installed  rules-audit
installed  write-evals
exit 0

$ CLAUDE_SKILLS_DIR=<temp>/claude-skills AGENTS_SKILLS_DIR=<temp>/agents-skills scripts/install-eval-skills.sh <workspace>/Skills-issue-49
warning: <workspace>/inspect/Whitney-issue-198 is a git worktree, so links into it break when it is removed. Use the main checkout for links that last.
warning: <workspace>/Skills-issue-49 is a git worktree, so links into it break when it is removed. Use the main checkout for links that last.
Claude Code skills (<temp>/claude-skills)
unchanged  eval-skill
unchanged  eval-driven-development
unchanged  rules-audit
unchanged  write-evals
Other agents' skills (<temp>/agents-skills)
unchanged  eval-skill
unchanged  eval-driven-development
unchanged  rules-audit
unchanged  write-evals
exit 0

$ for link in <temp>/*-skills/*; do echo "$link -> $(readlink "$link")"; done
<temp>/agents-skills/eval-driven-development -> <workspace>/Skills-issue-49/eval-driven-development
<temp>/agents-skills/eval-skill -> <workspace>/Skills-issue-49/eval-skill
<temp>/agents-skills/rules-audit -> <workspace>/Skills-issue-49/rules-audit
<temp>/agents-skills/write-evals -> <workspace>/inspect/Whitney-issue-198/.claude/skills/write-evals
<temp>/claude-skills/eval-driven-development -> <workspace>/Skills-issue-49/eval-driven-development
<temp>/claude-skills/eval-skill -> <workspace>/Skills-issue-49/eval-skill
<temp>/claude-skills/rules-audit -> <workspace>/Skills-issue-49/rules-audit
<temp>/claude-skills/write-evals -> <workspace>/inspect/Whitney-issue-198/.claude/skills/write-evals

$ ls -A <temp>/claude-skills <temp>/agents-skills <temp>/home
<temp>/agents-skills:
eval-driven-development
eval-skill
rules-audit
write-evals

<temp>/claude-skills:
eval-driven-development
eval-skill
rules-audit
write-evals

<temp>/home:
```
