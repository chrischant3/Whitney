# Whitney for evaluating skills: an assessment, 2026-12-21

The maintainer asked what Whitney can do today for someone who writes skills, against three uses, and for those uses to be documented:

1. Evaluate a skill and get a report on what can be improved (the priority).
2. Use the [eval-driven-development skill](https://github.com/chrischant3/Skills/blob/main/eval-driven-development/SKILL.md) to build a skill from scratch, and to improve one that exists.
3. Once a skill has evals, run them in a CI/CD pipeline.

This page says what was found, with what was run. The guide written from it is [Evaluating skills](../evaluating-skills.md).

**No real model was called.** The API key in the environment the assessment ran in was refused by the Anthropic API (401), and `whitney run` stopped with exit 2 before any agent run, as it is meant to. Every run below used a stand-in `claude` that calls no model and does what the skill's text says. So this shows what Whitney's commands, gate and report do with a skill. It shows nothing new about how a model behaves with one; for that, the recorded real runs are [2026-11-10](2026-11-10-skills-agents.md), [2026-11-11](2026-11-11-claude-code-skills-agents.md) and [2026-11-12](2026-11-12-improvement-report-runs.md).

Whitney at `9d58f89` (main), Python 3.13, Linux.

## Verdict

| Use | Works today? | Main limits |
|---|---|---|
| 1. Evaluate a skill, report what to improve | **Partly.** Loading, behaviour a pattern or file can show, the skill's effect against a baseline, and a rule-based list of things to try all work | No judge of the quality of what a skill writes. The improvement advice is text rules, little of it proven on real runs. It doesn't say why a scenario failed |
| 2a. Build a skill from scratch with eval-driven development | **Yes, for the loop.** Stub, see it fail, write, gate all work with documented commands | No per-scenario pass mark, no cost figure or ceiling, one scenario at a time needs `inspect eval` |
| 2b. The eval-driven-development skill drives it | **No.** The skill's own text says "Whitney: planned" and has no Whitney reference file, so an agent using it is never sent to Whitney | A change in the Skills repository, not this one |
| 3. CI/CD | **Yes.** Exit codes, `--junit`, a report rebuilt from logs | The latest release, `v0.2.0`, lacks skills on `claude-code` and `--junit`, so CI must pin a commit until 0.3.0 ([#91](https://github.com/chrischant3/Whitney/issues/91)). No worked CI example for a skill existed |

Since this was written, [chrischant3/Skills#46](https://github.com/chrischant3/Skills/pull/46) added the Whitney reference file, which changes row 2b and gap 3 below.

## What was run

### The loop, on a new skill

A scratch project holding `.claude/skills/handover-note/SKILL.md` as a stub (name and description only), a three-file fixture, and an eval file with two scenarios (`file_added` and `file_contains` on `HANDOVER.md`), two positive trigger prompts and one negative. These are now [`examples/skill-from-scratch`](../../examples/skill-from-scratch/), with a second negative prompt added.

```bash
whitney validate --target claude-code --project-path proj --evals-path evals
# evals: 1 eval file(s), 0 problem(s), 0 warning(s)      exit 0

whitney run --target claude-code --model anthropic/claude-haiku-4-5 --api-key-env WHITNEY_ANTHROPIC_API_KEY \
    --project-path proj --evals-path evals --only skills/handover-note.json --epochs 1
# whitney: error: the Anthropic API refused the key in WHITNEY_ANTHROPIC_API_KEY (401 Unauthorized); ...      exit 2
```

Then, with the stand-in `claude` first on `PATH` and the key check pointed at a closed local port (as `tests/conftest.py` does), three epochs each time:

| Step | Skill | Exit | Scenarios (baseline, template) | Positive triggers (template, control) | What the report said |
|---|---|---|---|---|---|
| See it fail | stub | 1 | 0/6, 0/6 | 6/6, 0/6 | `template scenarios 0% is below the minimum 80%`; "the skill `handover-note` was loaded in 6"; each failing scenario with its pressure and the check's words |
| Gate | finished | 0 | 0/6, 6/6 (Δ +100%) | 6/6, 0/6 | "Nothing to change: the template held in all 15 conclusive runs and `baseline` failed 6 of 6, so the file is doing its job." |

`whitney report logs/full --evals-path evals --junit junit-again.xml` then rebuilt the report from the logs and exited 0. `xmllint --noout --schema tests/data/junit/JUnit.xsd` accepted the JUnit file of each run: a case per check (`file_added`, `file_contains`, `skill_loaded`, `skill_not_loaded`) and one for the gate, with `<failure type="below minimum">` on `file_contains` in the stub run and none in the finished one.

`tests/test_example_skill_from_scratch.py` now repeats this on every run of the test suite.

### A skill kept in a repository of skills

The eval-driven-development skill itself, from the root of the Skills repository, copied into `project/.claude/skills/` without its `tests/`:

```bash
cp -R skills/eval-driven-development project/.claude/skills/
rm -rf project/.claude/skills/eval-driven-development/evals project/.claude/skills/eval-driven-development/tests
whitney validate --target claude-code --project-path project --evals-path evals
```

- With an eval file holding trigger prompts and no scenarios: `error: ... scenarios: List should have at least 1 item after validation, not 0`, exit 1.
- With one scenario checked by `reply_contains`: `1 eval file(s), 0 problem(s), 0 warning(s)`, exit 0.

## Findings

### What works

- **Both questions a skill raises are asked apart, and gated apart:** whether it loads (trigger tests, with a control that must fail) and whether it's followed (scenarios, with a baseline). The report's load line ties the two together.
- **The see-it-fail step needs nothing special.** A stub skill validates, and one command shows "fails now" and "fails without the skill".
- **The report says when there is nothing to change,** and holds its text advice back when the runs show the file working.
- **CI has what it needs:** three exit codes, a pre-flight that stops before any spend on a bad key or eval file, JUnit a CI system can read, and a report that can be rebuilt from logs.
- **`write-evals` drafts the eval file** and stops before any model call.

### Documentation defects found, and fixed in the same change

| Where | What was wrong | Fix |
|---|---|---|
| `docs/eval-driven-development.md` | Said no check reads the agent's reply, in three places, and pointed at a pull request "in review". `reply_contains` and `reply_lacks` shipped (#129 and #143 are closed) | Rewritten; a table of process checks added |
| `.claude/skills/write-evals/SKILL.md` | Told the agent that a rule about the order of actions can't be tested. `ran_before` and `read_before_edit` test two such orders, and neither was in its table | Both added to the table; the "can't test" bullet narrowed to the orders that still can't be |
| README, `docs/` | No page started from "I have a skill". The parts were spread over the README, `adding-tests.md`, the eval-driven-development mapping and a reference file inside `write-evals` | [Evaluating skills](../evaluating-skills.md) |
| `docs/` | Where to put a skill that isn't in a project was written down only inside the `write-evals` skill | A section of the new guide, with commands |
| README, "Running it in CI" | The one CI example is for `kilo` on `v0.2.0`, which can't run a skill's evals on `claude-code` | A workflow for a skill in the new guide, pinned to a commit, with what to know before using it. Not run as written, and labelled so |

### Gaps in what Whitney does (not fixed here)

In rough order of how much each limits the priority use, a report on what can be improved:

1. **Nothing judges the quality of a skill's output.** Every check is a pattern, a file or a tool call. For a skill whose output is a review, a report or advice, the evals show that it loads and what it mustn't do, and little else. A spike on a model-graded check is specified ([spec](../specs/model-graded-check-spike.md)) and not yet run.
2. **The improvement section is a list of things to try.** Its text rules match words. One piece of advice has been followed through on a real run, within noise. It quotes the failing check and doesn't diagnose the failure. A skill with an empty body draws "The text rules found nothing to change".
3. **The eval-driven-development skill doesn't know Whitney is a runner.** It needs a `references/whitney.md` and a changed line in `SKILL.md`, in the Skills repository.
4. **No spend figure and no ceiling** ([#95](https://github.com/chrischant3/Whitney/issues/95)). Claude Code's own `result` event carries `total_cost_usd`, which Whitney's saved event fixtures show, so a per-run cost in the report looks cheap to add for `claude-code`.
5. **One pass mark per eval file, and one eval file per skill** ([#95](https://github.com/chrischant3/Whitney/issues/95)). The skill asks for 1.0 on safety cases. A second eval file for them was tried and refused: `source: ... is also the source of evals/skills/handover-note-safety.json; one eval file per file under test`. So a must-never scenario is checked by reading its row.
6. **No release with any of this in it** ([#91](https://github.com/chrischant3/Whitney/issues/91)). CI users pin a commit.
7. **No option takes a bare skill folder.** A repository of skills must build a project for each run, and keep Whitney's eval files apart from any other runner's.
8. **`whitney run` can't run one scenario.** Iterating on one needs `inspect eval ... --sample-id`.
9. **No table across models, and no comparison of two runs** ([#89](https://github.com/chrischant3/Whitney/issues/89)).
10. **One prompt per run:** no skill load order, no hand-over between skills, no conversation ([#127](https://github.com/chrischant3/Whitney/issues/127)).
11. **An eval file needs a scenario,** so a skill's triggers can't be gated alone.

### Not assessed

- A real model's behaviour with any skill, for want of a working key.
- The `kilo` target beyond `whitney validate`.
- The GitHub Actions workflow in the guide, which hasn't been run.
- `--execution docker` for a skill.
