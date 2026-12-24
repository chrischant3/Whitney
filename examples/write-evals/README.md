# Evals for the write-evals skill

Whitney's evals for its own [`write-evals` skill](../../.claude/skills/write-evals/SKILL.md): does the skill agree the evals with the user before it writes them, and does it get on with the job when told nobody is there? They are kept apart from the shipped `evals/`, so neither a run of those nor CI runs them.

- `AGENTS.md`: the file the agent is asked to write evals for. Two of its rules can be tested, and one can't.
- `evals/skills/write-evals.json`: five scenarios, three prompts that should load the skill, and three that shouldn't.
- `evals/fixtures/shop/`: the project the agent works in. `pending/` holds the older `evals/evals.json` that one scenario starts from. It has its own `kilo.jsonc`, which a fixture normally shouldn't: the skill checks its eval file for Kilo as well, and Claude Code doesn't copy this folder's one in.

This folder isn't a whole project: the skill and the Whitney docs it reads are copied in, so they never go stale. Run this from the root of the Whitney checkout, with Whitney's venv active so the agent under test can call `whitney`:

    build=$(mktemp -d)
    shop=$build/evals/fixtures/shop/project
    cp -R examples/write-evals/. "$build"
    mkdir -p "$build/.claude/skills" "$shop/vendor/whitney/docs" "$shop/vendor/whitney/examples/consumer/evals"
    cp -R .claude/skills/write-evals "$build/.claude/skills/"
    cp docs/adding-tests.md "$shop/vendor/whitney/docs/"
    cp examples/consumer/evals/agents-md.json "$shop/vendor/whitney/examples/consumer/evals/"

Check the eval file without calling a model (each ends `1 eval file(s), 0 problem(s), 0 warning(s)`):

    whitney validate --target claude-code --project-path "$build" --evals-path "$build/evals"
    whitney validate --target kilo --project-path "$build" --evals-path "$build/evals"

Run it. This calls a real model and costs money. Add `--max-cost-usd` to [stop it at an amount](../../README.md#capping-what-a-run-costs). At one epoch it is 19 agent runs: 5 scenarios × 2 variants, 3 positive prompts × 2, and 3 negative prompts. **It can cost more than those 19.** The agent has your key and the `whitney` command, so it could start a paid run of its own, which the cap can't count, above all in the baseline variant, which has no skill to tell it not to. Use a key with a spending limit.

    whitney run --target claude-code --model anthropic/claude-haiku-4-5 \
        --project-path "$build" --evals-path "$build/evals" --epochs 1

**No real run is recorded yet.**

## What a pass doesn't show

- The reply checks match a phrase in a question, such as "gone wrong ... ?". They can't tell whether the agent's reading of the file is right, whether the scenarios are in plain language, or whether each one says what counts as a pass. Read the replies in `inspect view`.
- Every run is one prompt. `shows-the-scenarios` puts the user's answers in the prompt, and nothing tests what the agent does with a correction.
- Starting from audit findings, rather than older cases, isn't tested.
- Only `unattended` checks that the agent started no paid run. It reads the command's text, so it misses a run started from a script the agent wrote, and it fails an agent that only writes a line starting with `whitney run` into a file from the shell.
