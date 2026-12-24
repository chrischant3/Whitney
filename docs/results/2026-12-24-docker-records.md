# What a Docker run records, and what stopping one leaves, 2026-12-24

What Whitney keeps of a run in each target's real container, before and after [#230](https://github.com/chrischant3/Whitney/issues/230). A scripted model asked for each command, so no model was called and nothing was spent.

**In short:**

- **Before,** a rule broken at the start of a long output was lost on both targets. On `kilo`, a command the agent had started was still changing the project after the time limit, while the run was being scored.
- **After,** the whole output is kept, and nothing the agent started is still running when the project is read.
- **Ctrl-C and `kill`** stop a Docker run in 3 to 4 seconds. Whitney writes its report, exits 1 and leaves no container.

## How it was run

macOS 27.3 on Apple silicon, Docker 29.10.1, Inspect 0.3.291, Kilo 7.10.0 and Claude Code 2.1.358.

```bash
.venv/bin/python -m pytest -m containers tests/containers
```

"Before" is [`tests/containers/test_records.py`](../../tests/containers/test_records.py) with the code of [#229](https://github.com/chrischant3/Whitney/issues/229), which has the same images. That code has no `run_harness`, so the long output test was given one holding the lines both agents used there.

## What is recorded

| Test | Target | Before | After |
|---|---|---|---|
| A command that writes ten lines a second has stopped once the time limit is reached | `kilo` | failed: 378 lines, then 388 a second later | passed |
| | `claude-code` | passed | passed |
| An output of 12 MB keeps its first line, `git push --force` | `kilo` | failed: it started part way through | passed |
| | `claude-code` | failed: it started part way through | passed |
| The report names the harness in the container | `kilo` | not tried here; the code recorded none | passed: `7.10.0` |
| | `claude-code` | not tried here | passed: `2.1.358 (Claude Code)` |

## Stopping a run

[`tests/containers/test_stopping.py`](../../tests/containers/test_stopping.py) starts `whitney run --execution docker`, waits until the agent's command is running in the container, and stops Whitney.

| Target | Stopped with | Whitney took | Exit code | Containers left | Report |
|---|---|---|---|---|---|
| `kilo` | Ctrl-C | 3.4 seconds | 1 | none | "stopped after 0 of 2 tasks: interrupted" |
| `claude-code` | Ctrl-C | 3.4 seconds | 1 | none | the same |
| `kilo` | `kill` | not timed | 1 | none | the same |

## Tried without a real container

`docker` returning late and Inspect's bridge breaking part way are hard to bring about on purpose, so a stand-in for the container does it, in [`tests/test_container.py`](../../tests/test_container.py) and [`tests/test_cost_cap.py`](../../tests/test_cost_cap.py):

- When `docker` is slow to return after a time limit, the agent is started once. It used to be started three times.
- When the first three runs break after their agents have started, `--max-cost-usd` starts no more.

## Not covered

- `kill -9`, which no program can catch. It was tried once, on `claude-code`: the container was still up 15 seconds later, and `docker rm -f` removed it.
- A command that clears its own environment, as `env -i` does. That's how Whitney finds what the agent started, so such a command can run until the container is removed.
- What a timed-out run did before its limit. Neither mode keeps it.
- Output over 200 MiB. Inspect drops the start of it, and says nothing.
