#!/bin/sh
# Link the four skills for assessing a skill into the folders agents load skills from:
# write-evals from this checkout, the other three from a clone of the Skills repository.
#
# Based on scripts/install-local.sh in the Skills repository, itself based on the script of that name
# in testobsessed/exploratory-testing-skills (MIT). That one removes links listed in its manifest, so
# this one makes the same links to the same paths and never writes the manifest: either can run first.

set -eu

REPO_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
CLAUDE_SKILLS=${CLAUDE_SKILLS_DIR:-"$HOME/.claude/skills"}
AGENTS_SKILLS=${AGENTS_SKILLS_DIR:-"$HOME/.agents/skills"}
SKILLS_URL=${SKILLS_REPO_URL:-https://github.com/chrischant3/Skills}

confirm() {
  printf '%s [y/N] ' "$1"
  answer=
  read -r answer || true
  [ "$answer" = y ] || [ "$answer" = Y ]
}

# The folder's path with every symlink resolved, or nothing if it isn't there.
real_path() {
  (CDPATH= cd -P -- "$1" 2>/dev/null && pwd -P) || true
}

source_of() {
  case $1 in
    write-evals) printf '%s\n' "$REPO_DIR/.claude/skills/$1" ;;
    *) printf '%s\n' "$CLONE/$1" ;;
  esac
}

find_or_make_clone() {
  CLONE=$(dirname -- "$REPO_DIR")/Skills
  if [ -e "$CLONE/.git" ] && [ -f "$CLONE/eval-driven-development/SKILL.md" ]; then
    printf 'Using the clone already at %s\n' "$CLONE"
  elif [ -e "$CLONE" ] || [ -L "$CLONE" ]; then
    printf "%s exists but isn't a Skills clone. Clone %s somewhere else and give its path.\n" "$CLONE" "$SKILLS_URL" >&2
    exit 1
  elif confirm "Clone $SKILLS_URL to $CLONE?"; then
    git clone -- "$SKILLS_URL" "$CLONE"
  else
    printf 'Nothing was cloned or linked. To use a clone you have, give its path.\n' >&2
    exit 1
  fi
}

warn_if_worktree() {
  if [ -f "$1/.git" ] && grep -q '/worktrees/' "$1/.git"; then
    printf 'warning: %s is a git worktree, so links into it break when it is removed. Use the main checkout for links that last.\n' "$1" >&2
  fi
}

link_one() {
  name=$1 target=$2 link=$3

  if [ -L "$link" ]; then
    existing=$(readlink "$link")
    if [ "$existing" = "$target" ] || [ "$(real_path "$link")" = "$(real_path "$target")" ]; then
      printf 'unchanged  %s\n' "$name"
    elif confirm "$name points to $existing
Repoint it to $target?"; then
      ln -sfn "$target" "$link"
      printf 'repointed  %s\n' "$name"
    else
      printf 'conflict   %s (left pointing to %s)\n' "$name" "$existing" >&2
    fi
  elif [ -e "$link" ]; then
    printf 'conflict   %s (a real file or folder, left untouched; remove it and run again to link it)\n' "$name" >&2
  else
    ln -s "$target" "$link"
    printf 'installed  %s\n' "$name"
  fi
}

install_to() {
  printf '%s (%s)\n' "$1" "$2"
  for skill in $found; do
    link_one "$skill" "$(source_of "$skill")" "$2/$skill"
  done
}

if [ $# -eq 0 ]; then
  find_or_make_clone
elif [ $# -eq 1 ] && [ -d "$1" ]; then
  CLONE=$(CDPATH= cd -- "$1" && pwd)
else
  printf 'Usage: %s [path to a clone of %s]\n' "$0" "$SKILLS_URL" >&2
  exit 2
fi
warn_if_worktree "$REPO_DIR"
warn_if_worktree "$CLONE"

found=
missing=0
for skill in eval-skill eval-driven-development rules-audit write-evals; do
  if [ -f "$(source_of "$skill")/SKILL.md" ]; then
    found="$found $skill"
  else
    printf 'missing    %s (no %s/SKILL.md; run git pull in that clone and try again)\n' "$skill" "$(source_of "$skill")" >&2
    missing=1
  fi
done

mkdir -p "$CLAUDE_SKILLS" "$AGENTS_SKILLS"
install_to "Claude Code skills" "$CLAUDE_SKILLS"
if [ "$(real_path "$AGENTS_SKILLS")" = "$(real_path "$CLAUDE_SKILLS")" ]; then
  printf 'Other agents use the same folder; skipped.\n'
else
  install_to "Other agents' skills" "$AGENTS_SKILLS"
fi
exit "$missing"
