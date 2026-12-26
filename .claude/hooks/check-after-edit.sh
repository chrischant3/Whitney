#!/usr/bin/env bash
# PostToolUse hook for Edit and Write: runs `scripts/check.py fast` (floor guard and gitleaks,
# the cheap stage) after Claude edits a project .py, .json, .yml, .yaml or .md file, so a floor
# or secrets failure reaches Claude at the edit rather than at `check.py task` or in CI.
#
# Files of other types, and files outside the project's repository (scratch files, commit
# messages), are left alone. The check judges the worktree's whole diff against origin/main, not
# just the edited file, so a failure it reports may come from an earlier edit.
#
# Exit 2 sends stderr to Claude; the edit has already happened, so nothing is blocked. Any other
# non-zero exit would only be shown to the user, so every failure path here exits 2.

set -uo pipefail

trap 'rc=$?; if [ "$rc" -ne 0 ] && [ "$rc" -ne 2 ]; then echo "check-after-edit: internal error (exit $rc); check.py fast did not run." >&2; exit 2; fi' EXIT

report() {
  printf 'check-after-edit: %s\n' "$1" >&2
  exit 2
}

command -v jq >/dev/null 2>&1 || report "jq is required by this hook and was not found on PATH."
input=$(cat) || report "could not read hook input."
file=$(printf '%s' "$input" | jq -r '.tool_input.file_path // empty') || report "could not parse hook input."
cwd=$(printf '%s' "$input" | jq -r '.cwd // empty') || report "could not parse hook input."
[ -n "$file" ] || exit 0

case "$file" in
  *.py | *.json | *.yml | *.yaml | *.md) ;;
  *) exit 0 ;;
esac

# Claude Code sends an absolute path; a relative one is read against the session's folder.
[[ "$file" == /* ]] || file="${cwd:-$PWD}/$file"

# A file counts when it is in the project's repository, in any of its worktrees: agents edit in
# worktrees beside the project or inside it, while CLAUDE_PROJECT_DIR stays where the session
# started. The check runs in the worktree that holds the file, since that is the diff to judge.
# Paths are compared physically, so a symlinked route (macOS /tmp is /private/tmp) counts.
shared_git_dir() { (cd "$1" 2>/dev/null && common=$(git rev-parse --git-common-dir 2>/dev/null) && cd "$common" && pwd -P); }

project=$(shared_git_dir "${CLAUDE_PROJECT_DIR:-${cwd:-$PWD}}") || exit 0
folder=$(cd "$(dirname "$file")" 2>/dev/null && pwd -P) || exit 0
[ "$(shared_git_dir "$folder")" == "$project" ] || exit 0
worktree=$(cd "$folder" && git rev-parse --show-toplevel 2>/dev/null) || exit 0

python="$worktree/.venv/bin/python"
[ -x "$python" ] || python=python3

# What runs is the worktree's own check.py and Python, which can be a branch someone else wrote, so it
# gets none of the session's keys. It still runs as you, with your files and other processes in reach:
# read such a branch before you let Claude edit files in it.
without_keys=(env -u ANTHROPIC_API_KEY -u ANTHROPIC_AUTH_TOKEN -u CLAUDE_CODE_OAUTH_TOKEN
  -u GH_TOKEN -u GITHUB_TOKEN -u KILO_API_KEY -u OPENAI_API_KEY)
output=$(cd "$worktree" && "${without_keys[@]}" "$python" scripts/check.py fast 2>&1) && exit 0
printf '%s\n' "$output" >&2
exit 2
