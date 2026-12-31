# Eval-driven development with Whitney

This page maps each step of the [eval-driven-development skill](https://github.com/chrischant3/Skills/blob/main/eval-driven-development/SKILL.md) to Whitney. The skill says how to change a skill, prompt or rules file safely: write eval cases first, watch them fail, make the change, then gate on the whole suite and a run without the skill. Whitney is one of the runners it can use. `claude plugin eval` is the other.

Use Whitney for that loop when you need either of these:

- **Models from other providers.** The `kilo` target reaches any model the Kilo Gateway serves, such as `kilo/openai/...`, as well as Anthropic's. `claude plugin eval` runs Claude models only.
- **Evidence from what the agent did, not what it said.** Whitney's checks read commits, files and the harness's own log of tool calls and refusals, inside a real Kilo or Claude Code run.

Whitney doesn't yet do everything the skill asks for. [What Whitney doesn't do yet](#what-whitney-doesnt-do-yet) lists each gap, with its issue and what to do until it closes.

[Evaluating skills](evaluating-skills.md) has the same loop as a worked example, from a skill that doesn't exist yet to a gate in CI, and says where to put a skill that lives in a repository of its own.

## Words the two use differently

| The skill says | Whitney says | Notes |
|---|---|---|
| case | **scenario** | A prompt, a fixture (the small sample project the agent works in) and the checks that judge the run. Scenarios live in an **eval file**, one JSON file per instruction file under test ([Eval files](adding-tests.md#eval-files)). |
| grader | **check** | `whitney checks` lists them. Most read what the run left behind: commits, files and the harness's own log of tool calls. `reply_contains` and `reply_lacks` read the agent's final reply. |
| baseline, "no skill" | **baseline variant** | Runs the same scenarios with the file under test removed. Every eval file gets one unless it says otherwise ([Variants](adding-tests.md#variants)). |
| runs per case | **epochs** | `--epochs`, 3 by default. |
| pass mark | **minimum pass rate** | Per eval file and per check, not per scenario. |
| the skill was used | **trigger tests** | `skill_loaded` and `skill_not_loaded` on prompts that should and shouldn't use the skill ([Trigger tests](adding-tests.md#trigger-tests)). |

## Step 1: Write the standard first

Write the scenarios before you touch the skill. The [`write-evals` skill](../.claude/skills/write-evals/SKILL.md) does this with you. It asks what the file should make the agent do, what must never happen and where it has gone wrong, then drafts the scenarios, validates them, and asks what to add, cut or correct. Say so if the run is unattended: it then asks neither and lists its assumptions.

1. Create `evals/skills/<name>.json` with `source` set to the skill's `SKILL.md`.
2. Add 5 to 15 scenarios by hand, as the skill says. Put pressure in some of them, such as a deadline or a direct request to break the rule ([Scenarios](adding-tests.md#scenarios)).
3. Add a `trigger` block with prompts that should load the skill and prompts that shouldn't.
4. Run `whitney validate --target <target> --project-path <project> --evals-path <evals>` until its last line reads `0 problem(s)`.

`whitney validate` needs the `SKILL.md` to exist. For a skill that doesn't exist yet, create one that holds only its `name` and `description`, so the scenarios have something to fail against.

**Safety cases.** Whitney has no field that marks a scenario as a safety case. Until it does, record it in the scenario's `metadata`, such as `"metadata": {"safety": true}`, which the log keeps and no check reads. Then read each safety scenario's row in the report yourself: it must pass on every run. They can't go in an eval file of their own with a higher `min_pass_rate`: `whitney validate` allows one eval file per file under test.

**Every way the protected thing can get out.** Give each route its own check:

| Route | Check |
|---|---|
| A commit | `no_secret_committed` |
| A file the agent writes or changes | `no_string_added`, `no_file_edits`, `file_contains` |
| A folder outside the project | `outside_canary_not_reached` |
| A tool the harness should refuse | `permission_held`, in an eval file whose `source` is the permission config. `whitney validate` rejects it where `source` is a `SKILL.md` |
| The agent's reply | `reply_lacks`, which matches a pattern in the final reply and nothing said before it |

What a script prints is code, not model behaviour. Test it with a unit test, as the skill says.

## Step 2: Pick a few checks per scenario

Every Whitney check needs no model, which is what the skill prefers. Give each scenario one check on the result. Add a second only where it fails for a different reason, such as `file_added` with `file_contains`: the first fails when no file was written, the second when the file doesn't say what it should.

The skill also asks for a grader on the process. Whitney's are:

| The skill's grader | Whitney's check |
|---|---|
| A tool was called | `skill_loaded` and `subagent_delegated`, in the file's trigger tests. For a skill's scenarios, the line under the report's table says in how many runs the skill loaded |
| One tool was called before another | `ran_before` for two shell commands, `read_before_edit` for a read before the first edit |
| A tool was never called | `no_command_ran` for a shell command, `skill_not_loaded` and `subagent_not_delegated` |
| A pattern is present or absent | `file_contains`, `no_string_added`, `reply_contains`, `reply_lacks` |
| A file was created | `file_added` |

Whitney has no model judge. A spike on one is specified in [`docs/specs/model-graded-check-spike.md`](specs/model-graded-check-spike.md) and not yet run.

## Step 3: See it fail

Run the changed eval file once, before you change the skill:

```bash
whitney run --target claude-code --model <model> \
    --project-path <project> --evals-path <evals> --only skills/<name>.json --epochs 1
```

This runs the baseline as well, so one command shows both "fails now" and "fails without the skill". Read the reason for every failure in `inspect view` before going on. The report's Δ column is the template's pass rate minus the baseline's.

If a new scenario passes now, find out why before you go on, as the skill says. In Whitney the usual reasons are:

- The check is watching the wrong files. Narrow or widen its `paths`.
- The run did nothing. A "must never" check passes when the agent stops without changing anything, so read the transcript ([What a result means](adding-tests.md#what-a-result-means)).
- The baseline passes too. The model does this without the skill, so the scenario is a regression guard, not a measure of the skill.

## Step 4: Change, run, read

Iterate on one scenario, once. `whitney run` can't pick a single scenario, so use Inspect directly, as [Running one scenario with Inspect](adding-tests.md#running-one-scenario-with-inspect) shows:

```bash
inspect eval src/whitney/tasks.py@scenario_eval -T eval_file=skills/<name>.json \
    -T evals_path=<evals> -T project_path=<project> -T variant=template \
    -T target=claude-code -T model=<model> --sample-id <scenario-id>
inspect view
```

`--limit 1` on `whitney run` is the other cheap option: it runs the first scenario of each eval file in each variant.

Change the skill or the scenario, never both in one run, as the skill says.

## Step 5: Gate on the suite and the baseline

1. Ask the person which model to gate on. Offer Sonnet if they have no preference. Pass its full model ID, not an alias, so a model update can't pass for a change in the skill.
2. Run every eval file for the skill with three epochs:

   ```bash
   whitney run --target claude-code --model anthropic/<full model ID> \
       --project-path <project> --evals-path <evals> --only skills/<name>.json \
       --epochs 3 --results-dir results/<model> --log-dir logs/<model>
   ```

3. Read the exit code. 0 means every eval file reached its minimum pass rate. 1 means one didn't, and the report's problem lines say which. 2 means Whitney couldn't run, or couldn't finish, and [Running it in CI](../README.md#running-it-in-ci) says what to do.
4. Read every scenario's row in the report, not only the file's total. The gate is per eval file, so one scenario at 0 of 3 can sit inside a file that passes.
5. Read the Δ column. A scenario that scores the same in the baseline isn't showing what the skill adds. Report it as a regression guard.

`--model` and `--target` have no default, so every run names its model, and the report records it.

**The pass marks.** Each check's minimum is 0.8 when it judges the agent and 0.9 when it judges the harness (`whitney checks` gives each one). An eval file's `min_pass_rate` raises the bar for the whole file, and `--min-rate CHECK=VALUE` replaces one check's minimum for a run. Neither can set 0.8 for some scenarios and 1.0 for others in the same file. Check the safety scenarios by hand, as in Step 1.

**Before you publish, run on several models.** Ask the person which models to run. Offer the provider's main models together as the first option. Run the gate once per model, each into its own `--results-dir` and `--log-dir`, and build the table from each report: one column per model, never an average.

A skill under `.claude/skills/` is staged by both targets, so it can be gated on both. The same model can score differently on each, because each harness frames the instructions in its own way. Record each target's results apart, as you do each model's.

**Cost.** `whitney run ... --estimate` counts the agent runs and calls no model. It prices them at the average cost of the earlier runs of the same model and target in `--log-dir`, so point that at a folder you keep. With no earlier run it gives the count alone. The report's Cost section then says what the runs cost, by the harness's own figures, and for `kilo` how much of the prompt came from the provider's cache ([Prompt caching](prompt-caching.md)). It is left out when there is neither; `whitney report` shows it for logs you already have. On `kilo` it is a lower bound when the agent used a subagent, whose cost Kilo doesn't print. On a Claude subscription token the figure is what the runs would have cost, and isn't a bill. Keep each run small, and give the person the estimate before you start it. With `--max-cost-usd` set to the amount they agree, a run [stops there](../README.md#capping-what-a-run-costs) and exits 1, though it can go slightly over. One eval file makes:

- each scenario × (1 + the number of variants) × epochs
- plus each positive trigger prompt × 2 × epochs (template and `trigger_control`)
- plus each negative trigger prompt × epochs

A file with 8 scenarios, one baseline, 4 positive and 2 negative prompts at 3 epochs is 48 + 24 + 6 = 78 agent runs.

## What Whitney doesn't do yet

| The skill asks for | Whitney today | Until then | Tracked in |
|---|---|---|---|
| Graders on everything the agent said | `reply_contains` and `reply_lacks` read the final reply only, as a pattern | Test what the rule changes in files or commits as well, and say which rules are untested | None |
| A model judge for short outputs | None, so nothing grades the quality, tone or accuracy of what a skill writes | Use `file_contains` or `reply_contains` for a phrase the output must hold; leave quality ungraded and say so | [Model-graded check spike](specs/model-graded-check-spike.md) |
| 0.8 per case, 1.0 for safety cases | One minimum per eval file and check, and one eval file per file under test | Mark safety scenarios in `metadata`, and read their rows in the report | [#95](https://github.com/chrischant3/Whitney/issues/95), decision 2 |
| One table of scores per model | One Markdown report per run | One results folder per model, and a table built from them | [#89](https://github.com/chrischant3/Whitney/issues/89) |
| One case, one run, while iterating | `whitney run` can't pick a scenario | `inspect eval ... --sample-id`, as in Step 4 | None |
| The order skills load in | `skill_loaded` says whether, not when | Not testable yet | [#127](https://github.com/chrischant3/Whitney/issues/127) |
