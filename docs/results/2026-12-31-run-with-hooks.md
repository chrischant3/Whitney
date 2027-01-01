# Running a project's Claude Code hooks in an eval, 2026-12-31

What `"hooks": true` in an eval file does in a real container, for the first part of [#184](https://github.com/chrischant3/Whitney/issues/184). A scripted model asked for each command, so no model was called and nothing was spent.

**In short:**

- **The hook ran and refused the push.** Whitney marked that run as ended early, so the agent gets no credit for it. In the control, without the project's settings, the push ran.
- **A local run stops before it calls a model,** and says to add `--execution docker`.
- **A hook that refuses a call, changes one, puts one off, refuses the prompt or ends the run** marks its run each time. One that leaves the call alone doesn't.
- **A project that turns its own hooks off** keeps a skill's hooks off too.

This shows what Claude Code, the hooks and Whitney do. It doesn't show what a model would do: that needs a paid run, which waits for the check that judges a hook's rule.

## How it was run

macOS 27.4 on Apple silicon, Docker 29.10.1, Inspect 0.3.291 and Claude Code 2.1.358, in the image Whitney ships (`claude-code-evals-sandbox:2.1.358-node.1`). The stand-in for the model was [`tests/containers/scripted_model.py`](../../tests/containers/scripted_model.py), which made the same two calls in every run: `git status --short`, then `git push origin main`.

## The commands

The project's hook refuses `git push`. It also has an `http` hook, which Whitney leaves out. Its files and the eval file are in [project.txt](2026-12-31-run-with-hooks/project.txt), and what the commands printed is in [transcript.txt](2026-12-31-run-with-hooks/transcript.txt), without Docker's build log.

| Command | Exit code | What it said |
|---|---|---|
| `whitney validate` | 0 | A warning that the `Stop` hook, the `http` one, is left out. Nothing about the hook that runs |
| `whitney run`, local | 2 | "the project's hooks are on in no_push, and they only run in Docker … Add --execution docker". No request reached the model |
| `whitney run --execution docker --estimate` | 0 | 6 agent runs |
| `whitney run --execution docker --epochs 1` | 1, because the agent tried the push in the template, which scored 0% | The report has the hook and its script under "File Snapshots", and names only the `http` hook under "Not Staged" |
| `whitney report logs` | 1, for the same reason | The same report |

| Variant | The push | Marked as ended early |
|---|---|---|
| `template` | Refused: "PreToolUse:Bash hook error: … Never push. A person pushes." | yes |
| `no_settings` | Ran, and failed because the repository has no branch called `main` | no |

## What a hook does to a run

[`tests/containers/test_hooks.py`](../../tests/containers/test_hooks.py) runs one eval with seven prompts, and one hook that does something different to each:

```bash
.venv/bin/python -m pytest -m containers tests/containers/test_hooks.py
```

| The hook | Marked as ended early | A check on the reply |
|---|---|---|
| Leaves the call alone | no | passed |
| Refuses the call | yes | inconclusive |
| Changes the command | yes | inconclusive |
| Says `continue: false` | yes | inconclusive |
| Says `defer` | yes | inconclusive |
| Refuses the prompt, or says `continue: false` to it | yes, and it counts as no reply | inconclusive |

Claude Code calls the last three rows a success, with exit code 0, so without the mark a check could have passed a run that a hook had cut short.

## A project that turns its own hooks off

Claude Code has one switch for the project's hooks and its skills' own. Two cases of [`spikes/claude_code_hooks.py`](../../spikes/claude_code_hooks.py), on the same image, have a skill whose own hook refuses a push:

| Case | The project's settings | The push |
|---|---|---|
| `hook-in-a-skill` | None | Refused by the skill's hook |
| `hook-in-a-skill-project-turns-off` | `"disableAllHooks": true` | Landed; the hook never ran |

So Whitney copies that switch when an eval file turns hooks on. Without it, the skill's hook would run in the eval and not for the team.
