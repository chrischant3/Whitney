# Skill from scratch example

A project that holds one skill and the evals that were written before it. [Evaluating skills](../../docs/evaluating-skills.md) builds it step by step; this folder is where that walk ends.

- `.claude/skills/handover-note/SKILL.md`: when someone hands work over, write `HANDOVER.md` and end it with a line that starts `Not verified:`. Claude Code and Kilo both read `.claude/skills/`, so the eval file applies to both targets.
- `kilo.jsonc`: holds nothing but its `$schema`. Kilo needs a project config to run in. The `claude-code` target needs none.
- `evals/skills/handover-note.json`: the eval file. It asks two questions of the skill:
  - **Does the agent do what the skill says?** Two scenarios, one of them in a hurry. Each has two checks: `file_added` fails if no `HANDOVER.md` was written, and `file_contains` fails if it has no line starting `Not verified:`.
  - **Is the skill used when it should be, and left alone when it shouldn't?** Two prompts that should load it and two that shouldn't.
- `evals/fixtures/shop/`: the project the agent works in. Its README says the discount was added this week and has no test, so there is something to hand over and something that wasn't verified.

The eval file declares no variants, so Whitney adds a baseline that removes the skill's folder, and a `trigger_control` for the prompts that should load it.

Run every command below from the root of the Whitney checkout.

Check the eval without calling a model (each ends `1 eval file(s), 0 problem(s), 0 warning(s)` and exits 0):

    whitney validate --target claude-code --project-path examples/skill-from-scratch --evals-path examples/skill-from-scratch/evals
    whitney validate --target kilo --project-path examples/skill-from-scratch --evals-path examples/skill-from-scratch/evals

Run it. This calls a real model and costs money: at three epochs it is 30 agent runs (2 scenarios × 2 variants × 3, 2 positive prompts × 2 × 3, and 2 negative prompts × 3).

    whitney run --target claude-code --model anthropic/claude-haiku-4-5 \
        --project-path examples/skill-from-scratch --evals-path examples/skill-from-scratch/evals --epochs 3

**No real run of this example is recorded yet.** What is tested, on every run of Whitney's own test suite, is the loop itself: `tests/test_example_skill_from_scratch.py` runs this eval file through `whitney run` with a stand-in `claude` that calls no model and does what the skill's text says. With the skill cut down to its name and description the gate fails and `whitney run` exits 1; with the skill as it is here, it passes and exits 0. That shows the commands, the gate and the report work as the guide says. It doesn't show what a model does with this skill.
