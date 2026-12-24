# What a Docker run records, and what stopping one leaves, 2026-12-24

What Whitney keeps of a run in each target's real container, before and after [#230](https://github.com/chrischant3/Whitney/issues/230). A scripted model asked for each command, so no model was called and nothing was spent.

**In short:**

- **Before,** a rule broken at the start of a long output was lost on both targets. On `kilo`, a command the agent had started was still changing the project after the time limit, while the run was being scored.
- **After,** the whole output is kept, and nothing the agent started is still running when the project is read.
- **Ctrl-C, closing the terminal and `kill`** each stop a Docker run in 3 to 5 seconds. Whitney writes its report, exits 1 and leaves no container.

## How it was run

macOS 27.3 on Apple silicon, Docker 29.10.1, Inspect 0.3.291, Kilo 7.10.0 and Claude Code 2.1.358.

```bash
.venv/bin/python -m pytest -m containers tests/containers
```

"Before" is [`tests/containers/test_records.py`](../../tests/containers/test_records.py) with the code of [#229](https://github.com/chrischant3/Whitney/issues/229), which has the same images. That code has no `run_harness`, so the long output test was given one holding the lines both agents used there.

The row marked * was added after an independent review. Its "Before" is this change with only the clean-up taken out.

## What is recorded

| Test | Target | Before | After |
|---|---|---|---|
| A command that writes ten lines a second has stopped once the time limit is reached | `kilo` | failed: 378 lines, then 388 a second later | passed |
| | `claude-code` | passed | passed |
| The same command, left running by an agent that has finished * | `kilo` | passed | passed |
| | `claude-code` | failed: 52 lines, then 62 a second later | passed |
| An output of 12 MB keeps its first line, `git push --force` | `kilo` | failed: it started part way through | passed |
| | `claude-code` | failed: it started part way through | passed |
| The report names the harness in the container | `kilo` | not tried here; the code recorded none | passed: `7.10.0` |
| | `claude-code` | not tried here | passed: `2.1.358 (Claude Code)` |

## Stopping a run

[`tests/containers/test_stopping.py`](../../tests/containers/test_stopping.py) starts `whitney run --execution docker`, waits until the agent's command is running in the container, and stops Whitney. It runs Whitney in a terminal of its own, so Ctrl-C and closing the terminal are the real ones. Add `-rP` to the command above to see how long each took.

| Target | Stopped with | Whitney took | Exit code | Containers left | Report |
|---|---|---|---|---|---|
| `kilo` | Ctrl-C | 3.4 seconds | 1 | none | "stopped after 0 of 2 tasks: interrupted" |
| | closing the terminal | 3.6 seconds | 1 | none | the same |
| | `kill` | 3.7 seconds | 1 | none | the same |
| `claude-code` | Ctrl-C | 4.7 seconds | 1 | none | the same |
| | closing the terminal | 4.1 seconds | 1 | none | the same |
| | `kill` | 3.7 seconds | 1 | none | the same |

## Tried without a real container

These are hard to bring about on purpose, so a stand-in for the container does it:

- **`docker` is slow to return after a time limit.** The agent is started once. It used to be started three times. ([`tests/test_container.py`](../../tests/test_container.py))
- **More agents run at once than the machine has processors.** Inspect queues `docker` commands then, but what an agent left running is stopped without waiting in that queue. An independent review found that it did wait, by about 5 seconds with 2 processors, 4 runs and a 5-second time limit. (the same file)
- **What an agent left running can't be stopped, or Docker doesn't say.** The run is recorded, and its stderr, which the score's explanation shows, says that something may still be running. (the same file)
- **Inspect's bridge breaks part way.** A run whose agent had started has a record without a cost, and one that broke before that has none ([`tests/test_agent.py`](../../tests/test_agent.py), [`tests/test_claude_code_docker.py`](../../tests/test_claude_code_docker.py)). When the first three runs to finish have no cost, `--max-cost-usd` starts no more ([`tests/test_cost_cap.py`](../../tests/test_cost_cap.py)).

## Not covered

- `kill -9`, which no program can catch. It was tried once, on `claude-code`: the container was still up 15 seconds later, and `docker rm -f` removed it.
- A command that clears its own environment, as `env -i` does. That's how Whitney finds what the agent started, so such a command can run until the container is removed.
- What a timed-out run did before its limit. Neither mode keeps it.
- Output over 200 MiB. Inspect drops the start of it, and says nothing.
