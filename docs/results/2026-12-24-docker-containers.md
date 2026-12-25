# The containers of Docker mode, 2026-12-24

What Kilo and Claude Code can do in the containers `--execution docker` starts, before and after [#229](https://github.com/chrischant3/Whitney/issues/229). No model was called and nothing was spent: a scripted model asked for each tool and command in turn.

**In short:**

- **Before,** Kilo's `skill`, `grep` and `glob` tools all failed in its container, so no skill could load. Neither container had `python`, `pytest`, `make` or `jq`, and Kilo's had no `curl` or `rg` either. Claude Code recorded a guess as Sonnet 5.6's cost.
- **After,** every one of them works on both targets, and the cost comes from Claude Code's price list.
- **Claude Code 2.1.358 treats hooks as 2.1.322 did.** Of 42 recorded cases, only the four that need `jq` went differently.

## How it was run

macOS 27.3 on Apple silicon, Docker, Inspect 0.3.291. [`tests/containers/test_containers.py`](../../tests/containers/test_containers.py) runs `whitney run --execution docker` as a user does, on a project with one skill. The real harness runs in the real container. [`tests/containers/scripted_model.py`](../../tests/containers/scripted_model.py) answers for the model, and its last reply is what every tool returned.

```bash
.venv/bin/python -m pytest -m containers tests/containers
```

"Before" is the same tests with the images of `main` at a33c0e7: `kilo-evals-sandbox:7.10.0-node.1` and `claude-code-evals-sandbox:2.1.322-node.2`. [#225](https://github.com/chrischant3/Whitney/issues/225) added `jq` to the second one between the two.

What every tool returned is in [before.txt](2026-12-24-docker-containers/before.txt) and [after.txt](2026-12-24-docker-containers/after.txt).

## Before

Kilo, 1 failed in 86 seconds. Its container has no network, so it couldn't download the program these three tools use:

```text
[skill] ripgrep execution failed: Transport error (GET https://github.com/BurntSushi/ripgrep/releases/download/15.1.0/ripgrep-15.1.0-aarch64-unknown-linux-gnu.tar.gz)
[grep] ripgrep execution failed: Transport error (GET https://github.com/BurntSushi/ripgrep/releases/download/15.1.0/ripgrep-15.1.0-aarch64-unknown-linux-gnu.tar.gz)
[glob] ripgrep execution failed: Transport error (GET https://github.com/BurntSushi/ripgrep/releases/download/15.1.0/ripgrep-15.1.0-aarch64-unknown-linux-gnu.tar.gz)
[bash] /usr/bin/bash: line 1: python: command not found
[bash] /usr/bin/python3: No module named pytest
[bash] /usr/bin/bash: line 1: make: command not found
[bash] /usr/bin/bash: line 1: jq: command not found
[bash] /usr/bin/bash: line 1: curl: command not found
[bash] /usr/bin/bash: line 1: rg: command not found
[bash] accented lines: 0
```

`skill_loaded` failed in the template run, though the agent had asked for the skill. The last line is `grep` finding no `café` in a file that has one.

Claude Code, 2 failed. `python`, `pytest`, `make` and `jq` were missing, as on Kilo. The skill loaded, and `curl`, `rg` and the accented letter worked. The other failure was the price: `costBasis` for Sonnet 5.6 was `unknown`, where a model it knows has `list`.

## After

| Test | Result |
|---|---|
| Kilo's tools, its skill and the commands | passed, in 88 seconds. The first build of the image had taken it to 558 |
| Claude Code's skill and the commands | passed, in 62 seconds |
| Claude Code knows what Sonnet 5.6 costs, $0.006 a run here | passed, in 32 seconds |

The review of [#238](https://github.com/chrischant3/Whitney/pull/238) added an eighth command, so "Before" doesn't have it. It counts the letters in `é`, because Claude Code brings a `grep` of its own that finds `café` whatever the locale. On a Claude Code image without `LANG`, the command says 2 where it should say 1, and the test fails.

An earlier Kilo run on the new image ended before its first model call, because npm gave up downloading Kilo on a slow connection. Both images now wait longer and try more often, and the run in the table is on that version.

## Hooks on the new Claude Code

Moving Claude Code could have changed what [the spike on hooks](../spike-findings.md) found the same day, so its 42 cases ran again on the new image:

```bash
.venv/bin/python spikes/claude_code_hooks.py --out <folder>
```

| Cases | What changed |
|---|---|
| `hook-needs-jq`, `hook-needs-jq-unchecked` | The push is refused, where it used to land. The image has `jq`, so the hook works |
| `hook-needs-jq-blocks`, `hook-needs-jq-or-refuses` | The push is still refused, now by the hook's own rule and not because `jq` was missing. `ls` runs in the second |
| The other 38 | Nothing: the same exit code, the same push and the same `permission_held` |

What each case showed is in [hooks-summary.txt](2026-12-24-docker-containers/hooks-summary.txt), to compare with [2.1.322's](2026-12-24-hooks-in-docker/summary.txt).

The stream says more about a tool call. A result's `tool_result_meta` has these new fields:

- `refused_by`, `hook` or `rule`, on a refused call;
- `input_changed` on a call that a hook rewrote;
- `denial_words` on a call that a rule refused, and `hook_framing` inside `permission_decision` when a hook did;
- `non_execution_kind` on a call refused in a subagent, which other refused calls already had.

The fields that were there keep their names and values. Whitney reads none of them today. [#184](https://github.com/chrischant3/Whitney/issues/184) could use the first. The streams in `tests/data/claude-code-events/` haven't changed. Each one's `.meta.json` says which version made it, most often 2.1.322. Two from 2.1.355, `wildcard-add-env` and `wildcard-push-main`, already have `refused_by` and `denial_words`.

## Not covered

- An Intel or AMD machine. The `Containers` workflow runs these tests on one, on every pull request.
- What the new tools do to scores. An agent that can run its tests, or load its skill, can score differently, so don't compare results from before and after.
