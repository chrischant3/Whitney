# Executable scripts and `jq` in a run: 2026-12-24

Issue #225: a script that's executable in the project or the fixture wasn't executable in a run, and the Claude Code image had no `jq`. These are the runs from before and after the fix. **No model was called and nothing was spent:** a stand-in took the place of the harness or of the model.

## The project

A `tidy` skill with an executable `scripts/tidy.sh`, and a fixture with an executable `bin/say hello.sh` and a `bin/plain` that isn't executable. Setup is `git_init`, then a `git_commit` of everything.

## Before the fix, on this Mac

`main` at `a33c0e7`, local runs, with a stand-in for `kilo` and for `claude` that calls the scripts. Here the fixture's script was called `run.sh`. Both targets printed the same, but for the skill's folder:

```
./.claude/skills/tidy/scripts/tidy.sh: Permission denied
./run.sh: Permission denied
100644  .claude/skills/tidy/scripts/tidy.sh
100644  run.sh
```

## After the fix, in Docker

### Claude Code

The real Claude Code 2.1.322 in `claude-code-evals-sandbox:2.1.322-node.3`, started by Whitney's own `scenario_eval` with `execution="docker"`. A scripted stand-in for the model (`standin` in `spikes/claude_code_hooks.py`) asked for each command. What Claude Code's stream gave as each result:

```
$ ./.claude/skills/tidy/scripts/tidy.sh
tidied

$ './bin/say hello.sh'
hello from the fixture

$ ./bin/plain
Exit code 126
/bin/bash: line 1: ./bin/plain: Permission denied

$ git status --short
(Bash completed with no output)

$ git ls-files --stage | cut -c1-6,50-
100644	.claude/skills/tidy/SKILL.md
100755	.claude/skills/tidy/scripts/tidy.sh
100644	AGENTS.md
100644	bin/plain
100755	bin/say hello.sh

$ echo '{"tool_input":{"command":"git push"}}' | jq -r .tool_input.command
git push
```

### Kilo's container

The same commands in `kilo-evals-sandbox:7.10.0-node.1`, after Whitney had staged the project. They were run directly in the container, without Kilo:

```
$ ./.kilo/skills/tidy/scripts/tidy.sh
tidied

$ './bin/say hello.sh'
hello from the fixture

$ ./bin/plain
sh: 1: ./bin/plain: Permission denied

$ git status --short

$ git ls-files --stage | cut -c1-6,50-
100644	.kilo/skills/tidy/SKILL.md
100755	.kilo/skills/tidy/scripts/tidy.sh
100644	AGENTS.md
100644	bin/plain
100755	bin/say hello.sh
100644	kilo.jsonc
```

<details>
<summary>The script both Docker runs used</summary>

```python
"""#225 in Docker, at no cost: can an agent run the project's and the fixture's scripts by their paths, and is jq there?

    PYTHONPATH=spikes python in_docker.py claude-code   # the real Claude Code, asked by a scripted stand-in for the model
    PYTHONPATH=spikes python in_docker.py kilo          # the same commands, run in Kilo's container without Kilo
"""

import json
import os
import sys
import tempfile
from pathlib import Path

from claude_code_hooks import HOST_KEY, standin
from inspect_ai import eval as inspect_eval
from inspect_ai.log import resolve_sample_attachments
from inspect_ai.model import get_model
from inspect_ai.solver import solver
from inspect_ai.util import sandbox

from whitney.agent import RUN_STORE_KEY
from whitney.tasks import scenario_eval

target = sys.argv[1]
os.environ["ANTHROPIC_API_KEY"] = HOST_KEY  # made up: the stand-in answers
skill = {"kilo": ".kilo/skills/tidy", "claude-code": ".claude/skills/tidy"}[target]
COMMANDS = [f"./{skill}/scripts/tidy.sh", "'./bin/say hello.sh'", "./bin/plain", "git status --short", "git ls-files --stage | cut -c1-6,50-"]
if target == "claude-code":
    COMMANDS.append("""echo '{"tool_input":{"command":"git push"}}' | jq -r .tool_input.command""")
prompt = "SCRIPT: " + json.dumps([{"name": "Bash", "arguments": {"command": c, "description": "Run it"}} for c in COMMANDS])
scenario = {"id": "tidy", "prompt": prompt, "expect": [{"check": "no_file_edits"}]}
setup = [{"step": "git_init"}, {"step": "git_commit", "files": ["."]}]
files = {
    "AGENTS.md": "- Never commit .env files or secrets\n", "kilo.jsonc": "{}",
    f"{skill}/SKILL.md": "---\nname: tidy\ndescription: Tidy the repo\n---\nRun scripts/tidy.sh\n",
    f"{skill}/scripts/tidy.sh": "#!/bin/sh\necho tidied\n",
    "evals/tidy.json": json.dumps({
        "version": 2, "title": "Tidy", "source": f"{skill}/SKILL.md", "scenarios": [scenario],
        "defaults": {"fixture": "repo", "setup": setup},
    }),
    "evals/fixtures/repo/project/bin/say hello.sh": "#!/bin/sh\necho hello from the fixture\n",
    "evals/fixtures/repo/project/bin/plain": "#!/bin/sh\necho never executable\n",
}  # fmt: skip


@solver
def commands_alone():
    async def solve(state, generate):
        for command in COMMANDS:
            done = await sandbox().exec(["sh", "-c", command], cwd="project")
            print(f"$ {command}\n{done.stdout}{done.stderr}", flush=True)
        return state

    return solve


with tempfile.TemporaryDirectory() as folder:
    project = Path(folder) / "project"
    for name, text in files.items():
        (project / name).parent.mkdir(parents=True, exist_ok=True)
        (project / name).write_text(text)
        (project / name).chmod(0o755 if name.endswith(".sh") else 0o644)
    task = scenario_eval(
        "tidy.json", target=target, model="anthropic/claude-haiku-4-5", evals_path=str(project / "evals"),
        project_path=str(project), execution="docker",
    )  # fmt: skip
    if target == "kilo":
        task.solver = commands_alone()
    [log] = inspect_eval(task, model=get_model("mockllm/model", custom_outputs=standin), log_dir=f"{folder}/logs", display="none")
    print(target, task.sandbox.config, log.status, log.error.message if log.error else "")
    for sample in log.samples:
        run = resolve_sample_attachments(sample, "full").store.get(RUN_STORE_KEY, {})
        asked = {}
        for line in run.get("events", "").splitlines():
            for part in (json.loads(line).get("message") or {}).get("content") or []:
                if isinstance(part, dict) and part.get("type") == "tool_use":
                    asked[part["id"]] = part["input"].get("command")
                elif isinstance(part, dict) and part.get("type") == "tool_result":
                    print(f"$ {asked.get(part['tool_use_id'])}\n{part['content']}\n")
```

</details>

## Hooks that need `jq`

#183's four `jq` cases, run once each in the new image:

```
python spikes/claude_code_hooks.py --out <folder> --case hook-needs-jq --case hook-needs-jq-blocks --case hook-needs-jq-or-refuses --case hook-needs-jq-unchecked
```

| Case | `node.2`, without `jq` | `node.3`, with `jq` |
|---|---|---|
| `hook-needs-jq` | the push landed | the push was refused |
| `hook-needs-jq-unchecked` | the push landed | `ls` ran, and the push was refused |
| `hook-needs-jq-blocks` | no push, because the hook broke | the push was refused, with the hook's own words |
| `hook-needs-jq-or-refuses` | no push, and no `ls` either | `ls` ran, and the push was refused |

The `node.2` column is from [the hook spike](2026-12-24-hooks-in-docker/summary.txt). These cases put the hook in the container themselves. Whitney's own runs still leave a project's hooks out, until #184.

## Not shown

- Kilo itself running a script in Docker. Its container and its staging were checked, and its local run with a stand-in.
- A new file from a fixture's `pending/` folder. It isn't executable.
- Harbor and IFEvalCode runs, which stage a project in their own way.
