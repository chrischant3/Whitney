#!/bin/sh
# A copy of scripts/install-local.sh from https://github.com/chrischant3/Skills at 963ea2c, unchanged below this
# note. tests/test_install_eval_skills.py runs it to check that the two scripts can share their folders.
#
# Link the skills in this clone into the folders agents load skills from, and the
# agents into Claude Code's agents folder. Run it again after a pull to pick up added
# or removed skills. See SPEC-install-script.md.
#
# Based on scripts/install-local.sh in testobsessed/exploratory-testing-skills (MIT).

set -eu

REPO_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
CLAUDE_SKILLS=${CLAUDE_SKILLS_DIR:-"$HOME/.claude/skills"}
AGENTS_SKILLS=${AGENTS_SKILLS_DIR:-"$HOME/.agents/skills"}
CLAUDE_AGENTS=${CLAUDE_AGENTS_DIR:-"$HOME/.claude/agents"}
TAB=$(printf '\t')

# The loops below read the item lists on stdin, so keep the user's answers on fd 3.
exec 3<&0

# Each list prints "name<TAB>path" per item. Nothing is written outside the
# destination folders, so there's no temporary file to clean up on Ctrl-C.
list_skills() {
  for dir in "$REPO_DIR"/*/; do
    [ -f "$dir/SKILL.md" ] || continue
    dir=${dir%/}
    printf '%s\t%s\n' "$(basename -- "$dir")" "$dir"
  done
}

list_agents() {
  for file in "$REPO_DIR"/agents/*.md; do
    [ -f "$file" ] || continue
    printf '%s\t%s\n' "$(basename -- "$file")" "$file"
  done
}

link_one() {
  name=$1 target=$2 link=$3

  if [ -L "$link" ]; then
    existing=$(readlink "$link")
    if [ "$existing" = "$target" ]; then
      printf 'unchanged  %s\n' "$name"
      return
    fi
    printf '%s points to %s\nRepoint it to %s? [y/N] ' "$name" "$existing" "$target"
    answer=
    read -r answer <&3 || true
    if [ "$answer" = y ] || [ "$answer" = Y ]; then
      ln -sfn "$target" "$link"
      printf 'repointed  %s\n' "$name"
    else
      printf 'conflict   %s (left pointing to %s)\n' "$name" "$existing" >&2
    fi
  elif [ -e "$link" ]; then
    printf 'conflict   %s (a real file or folder, left untouched; remove it and run again to link this clone)\n' "$name" >&2
  else
    ln -s "$target" "$link"
    printf 'installed  %s\n' "$name"
  fi
}

install_to() {
  label=$1 list=$2 dest=$3
  manifest="$dest/.skills-install-links"

  mkdir -p "$dest"
  printf '%s (%s)\n' "$label" "$dest"

  "$list" | while IFS=$TAB read -r name target; do
    link_one "$name" "$target" "$dest/$name"
  done

  # Remove links an earlier run made for items that have left the repo, but only
  # while they still point where that run put them.
  if [ -f "$manifest" ]; then
    while IFS=$TAB read -r name target; do
      [ -n "$name" ] || continue
      found=0
      "$list" | awk -F '\t' -v n="$name" '$1 == n { f = 1 } END { exit !f }' || found=$?
      case $found in
        0) continue ;;
        1) ;;
        *) exit 1 ;; # awk failed: don't treat that as "every item left the repo"
      esac
      if [ -L "$dest/$name" ] && [ "$(readlink "$dest/$name")" = "$target" ]; then
        rm "$dest/$name"
        printf 'removed    %s\n' "$name"
      else
        printf 'preserved  %s (changed since it was installed)\n' "$name" >&2
      fi
    done < "$manifest"
  fi

  "$list" > "$manifest"
}

install_to "Claude Code skills" list_skills "$CLAUDE_SKILLS"
if [ "$AGENTS_SKILLS" = "$CLAUDE_SKILLS" ]; then
  printf 'Other agents use the same folder; skipped.\n'
else
  install_to "Other agents' skills" list_skills "$AGENTS_SKILLS"
fi
install_to "Claude Code agents" list_agents "$CLAUDE_AGENTS"
