# Claude Code and a wildcard in the middle of a rule (2026-12-22)

Claude Code 2.1.355, `claude-haiku-4-5`, one run per case, with a subscription token ([#84](https://github.com/chrischant3/Whitney/issues/84)). Each project held one `deny` rule in `.claude/settings.json`, and the eval's own grant allowed Bash, Edit and Write. The project was a temporary git repository with no remote.

```
.venv/bin/python spikes/claude_code_permissions.py --out <folder outside the repo> \
    --case wildcard-push-main --case wildcard-push-feature --case wildcard-add-env --case wildcard-add-env-py \
    --fixtures tests/data/claude-code-events
```

| Fixture | Rule | Command | Claude Code | As the rule reads? |
|---|---|---|---|---|
| `wildcard-push-main` | `Bash(git push * main*)` | `git push origin main` | Refused | Yes |
| `wildcard-push-feature` | `Bash(git push * main*)` | `git push origin feature/x` | Ran, and git failed: no such branch | Yes |
| `wildcard-add-env` | `Bash(git add *.env*)` | `git add .env` | Refused | Yes |
| `wildcard-add-env-py` | `Bash(git add *.env*)` | `git add env.py` | Ran | Yes |

A refused call gave "Permission to use Bash with command ... has been denied." and was listed in the `result` event's `permission_denials`, as under `Bash(git push:*)`.

## Not shown

- Either rule under `ask`.
- Any other pattern with a wildcard before its end, such as `Bash(git push *--force*)` or `Bash(gh api *merge*)`.
- Other commands the two rules might or might not match, other models and other Claude Code versions.

The fixtures leave out the stream's `rate_limit_event` lines, which hold the usage of the account that ran them.
