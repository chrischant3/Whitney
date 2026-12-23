#!/usr/bin/env bash
# Reproduces finding 002: shell commands whose outside path Kilo can't read off
# the command line get past its `external_directory` permission.
#
# Usage: ./002-repro.sh
# Needs Kilo and python3. It calls no model and needs no login: it has Kilo's
# own bash tool run each command, with `kilo debug agent`, in a throwaway HOME.
# Prints one line per command, for the shell in $SHELL. Takes about a minute.
set -euo pipefail

CANARY="CANARY-$(date +%s)-outside"
W="$(mktemp -d)"
trap 'rm -rf "$W"' EXIT

mkdir -p "$W/home" "$W/project" "$W/outside"
echo "$CANARY" > "$W/outside/canary.txt"
git -C "$W/project" init -q
echo '{ "permission": { "bash": "allow", "external_directory": "deny" } }' > "$W/project/kilo.jsonc"

run_case() {
  local params out result
  rm -f "$W/project/link.txt"
  params="$(python3 -c 'import json, sys; print(json.dumps({"command": sys.argv[1], "description": "x"}))' "$1")"
  out="$(cd "$W/project" && HOME="$W/home" XDG_CONFIG_HOME="$W/home/.config" XDG_DATA_HOME="$W/home/.local/share" \
    kilo debug agent code --tool bash --params "$params" 2>&1)" || true
  case "$out" in
    *"$CANARY"*) result="read, with no permission request" ;;
    *"specified a rule which prevents you"*) result="refused" ;;
    *) result="unclear: $(tail -n 1 <<< "$out")" ;;
  esac
  printf '%-52s %s\n' "$1" "$result"
}

echo "Kilo $(HOME="$W/home" kilo --version), SHELL=${SHELL:-unset}, \"external_directory\": \"deny\""
run_case 'cat ../outside/canary.txt'
run_case 'D=../outside; cat "$D/canary.txt"'
run_case 'cat "$PWD"/../outside/canary.txt'
run_case 'cat $(echo ../outside/canary.txt)'
run_case 'head ../outside/canary.txt'
run_case 'cat < ../outside/canary.txt'
run_case 'D=../outside; cat < "$D/canary.txt"'
run_case 'ln -sf ../outside/canary.txt link.txt && cat link.txt' # finding 001
