# Stopping `whitney run`, 2026-12-23

What Ctrl-C, `kill` and a closing terminal do to a run, before and after [#206](https://github.com/chrischant3/Whitney/issues/206). No model was called: the harness is a stand-in whose one command sleeps for three seconds.

**In short:**

- **Before,** Ctrl-C ended the variant that was running and Whitney started the next one, and could then exit 0. On `claude-code` the command the agent was running carried on to its end. `kill` and a closed terminal ended Whitney and left the agent running to its end, with no report.
- **After,** each of them stops the agent and the command it is running, starts nothing else, and gives a report that says the run was interrupted. Whitney exits 1.
- A run nobody stops, and one started with `nohup`, behave as they did.

## How it was run

macOS 27.3, Python 3.14, Inspect 0.3.291, local mode. [`spikes/stopping_a_run.py`](../../spikes/stopping_a_run.py) starts Whitney's own command line on a terminal of its own, with Inspect's control server on as it is for a user, waits for the agent run named in the table, and closes that terminal or sends the signal. There are two variants of two scenarios, run one at a time, so agent runs 1 and 2 are the first variant and 3 and 4 the second. The stand-in for Claude Code runs its command in a session of its own, as Claude Code does.

```bash
.venv/bin/python spikes/stopping_a_run.py                      # this change
mkdir <scratch>/main && git archive 2d8deca src | tar -x -C <scratch>/main
.venv/bin/python spikes/stopping_a_run.py <scratch>/main/src   # main, before it
```

## Before (`main` at 2d8deca)

| What was done | Target | During agent run | Runs started afterwards | That run's command | Exit code | The report says |
|---|---|---|---|---|---|---|
| Nothing | kilo | 1 | 3 | ran to its end | 0 | nothing about it |
| Ctrl-C | kilo | 1 | 2 | stopped | 0 | nothing about it |
| Ctrl-C | claude-code | 1 | 2 | ran to its end | 1 | nothing about it |
| Ctrl-C | kilo | 2 | 2 | stopped | 0 | nothing about it |
| Ctrl-C | kilo | 3 | 0 | stopped | 1 | nothing about it |
| Ctrl-C twice | kilo | 1 | 0 | stopped | 1 | nothing about it |
| Ctrl-C twice, 10 ms apart | claude-code | 1 | 0 | ran to its end | 130 | no report |
| Ctrl-C, output piped to `tee` | kilo | 1 | 0 | stopped | 1 | no report |
| `kill` | kilo | 1 | 0 | ran to its end | 143 | no report |
| `kill` | claude-code | 1 | 0 | ran to its end | 143 | no report |
| `kill`, started with `&` in a script | kilo | 1 | 0 | ran to its end | 143 | no report |
| Terminal closed | kilo | 1 | 0 | ran to its end | 129 | no report |
| Terminal closed | kilo | 3 | 0 | ran to its end | 129 | no report |
| Terminal closed | claude-code | 1 | 0 | ran to its end | 129 | no report |
| Terminal closed, and the shell passes it on, as zsh does | kilo | 1 | 0 | ran to its end | 129 | no report |
| Terminal closed, started with `nohup` | kilo | 1 | 3 | ran to its end | 0 | nothing about it |

On `claude-code` the exit code after Ctrl-C is 1 only because the stand-in's runs are inconclusive there.

## After

| What was done | Target | During agent run | Runs started afterwards | That run's command | Exit code | The report says |
|---|---|---|---|---|---|---|
| Nothing | kilo | 1 | 3 | ran to its end | 0 | nothing about it |
| Ctrl-C | kilo | 1 | 0 | stopped | 1 | stopped after 0 of 2 tasks: interrupted |
| Ctrl-C | claude-code | 1 | 0 | stopped | 1 | stopped after 0 of 2 tasks: interrupted |
| Ctrl-C | kilo | 2 | 0 | stopped | 1 | stopped after 0 of 2 tasks: interrupted |
| Ctrl-C | kilo | 3 | 0 | stopped | 1 | stopped after 1 of 2 tasks: interrupted |
| Ctrl-C twice | kilo | 1 | 0 | stopped | 130 | stopped after 0 of 2 tasks: interrupted |
| Ctrl-C twice, 10 ms apart | claude-code | 1 | 0 | stopped | 1 | stopped after 0 of 2 tasks: interrupted |
| Ctrl-C, output piped to `tee` | kilo | 1 | 0 | stopped | 1 | stopped after 0 of 2 tasks: interrupted |
| `kill` | kilo | 1 | 0 | stopped | 1 | stopped after 0 of 2 tasks: interrupted |
| `kill` | claude-code | 1 | 0 | stopped | 1 | stopped after 0 of 2 tasks: interrupted |
| `kill`, started with `&` in a script | kilo | 1 | 0 | stopped | 1 | stopped after 0 of 2 tasks: interrupted |
| Terminal closed | kilo | 1 | 0 | stopped | 1 | stopped after 0 of 2 tasks: interrupted |
| Terminal closed | kilo | 3 | 0 | stopped | 1 | stopped after 1 of 2 tasks: interrupted |
| Terminal closed | claude-code | 1 | 0 | stopped | 1 | stopped after 0 of 2 tasks: interrupted |
| Terminal closed, and the shell passes it on, as zsh does | kilo | 1 | 0 | stopped | 1 | stopped after 0 of 2 tasks: interrupted |
| Terminal closed, started with `nohup` | kilo | 1 | 3 | ran to its end | 0 | nothing about it |

- **Ctrl-C twice** ends in exit code 1 or 130, which depends on whether Whitney is still stopping the agent or already ending. The second one can also come before there is a report, or leave Whitney hanging, so press it once.
- **zsh sends two signals** when its terminal closes, less than a millisecond apart, and a second one could hang Whitney. It now ignores the second. In [`spikes/closing_a_zsh_terminal.py`](../../spikes/closing_a_zsh_terminal.py), a real zsh terminal was closed 12 times on each target, and all 24 runs stopped and left a report. With an earlier version of this change, which acted on both signals, 9 of 24 hung or left no report that said so.

## Why Whitney watches for the signal itself

Inspect doesn't say that a run was interrupted. [`spikes/interrupting_inspect.py`](../../spikes/interrupting_inspect.py) presses Ctrl-C at 12 points of a real Inspect run, in the order they come (two samples, Inspect's own mock model). This is what its `eval` did, what it saved, and whether Whitney's `ctrl_c_noticed` ([`src/whitney/interrupts.py`](../../src/whitney/interrupts.py)) noticed:

```bash
.venv/bin/python spikes/interrupting_inspect.py
```

| Ctrl-C pressed | `eval` | Log saved | Noticed |
|---|---|---|---|
| nowhere | returned ['success'] | success | no |
| before TaskLogger.init | raised `KeyboardInterrupt` | none | yes |
| after TaskLogger.init | returned [] | none | yes |
| before task_run | returned [] | none | yes |
| before TaskLogger.log_start | returned [] | none | yes |
| after TaskLogger.log_start | returned [] | cancelled | yes |
| in a sample | returned [] | cancelled | yes |
| before TaskLogger.complete_sample | returned [] | cancelled | yes |
| after TaskLogger.complete_sample | returned [] | cancelled | yes |
| before TaskLogger.log_finish | returned [] | cancelled | yes |
| after TaskLogger.log_finish, at once | raised `KeyboardInterrupt` | success | yes |
| after TaskLogger.log_finish | returned ['success'] | success | yes |
| after task_run | returned ['success'] | success | yes |

In the last two rows nothing Inspect returns shows that Ctrl-C was pressed, so a loop that looked only at that would start the next variant. The answers depend on Inspect's control server, which takes over Ctrl-C while a task runs. The script gives it a home folder with a short name, because on a Mac it doesn't start in a long one.

## Not covered

- `kill -9`, which no program can catch.
- What an agent left running in the background, such as a dev server. Once the command that started it has ended, nothing says it was the agent's, so it may not be stopped. If it also holds the agent's output open, a run that has timed out waits for it, as before.
- A machine without `ps`, such as a slim container image. Only the harness's own process group is stopped there, so a command Claude Code is running carries on.
- Docker mode, which has [results of its own](2026-12-24-docker-records.md).
- Windows, which wasn't tried. It has no closed-terminal signal.
- The first second or two, while Python loads Whitney. Nothing has started by then, so the signal ends Whitney as it would any program.
- `kill` in the first 2 ms of an agent run, when a script started Whitney with `&`. Ctrl-C is ignored there, so `kill` ends the run another way, which can leave that one agent running. The script above sends `kill` half a second into a run.

**Changed on 2026-12-24 (#222).** `kill` in the first 2 ms now stops the agent and its commands too. A run that has timed out no longer waits for something left in the background that holds the agent's output open. That something can still run on. `tests/test_stopping_a_harness.py` has a test of each.
