# Evaluating skills

A **skill** is a folder of instructions, `SKILL.md` and the files it links to, that an agent loads only when it decides the request fits. This page is for someone who writes or maintains skills and wants evidence of how well one works. It covers four jobs:

1. [Evaluate a skill you already have](#1-evaluate-a-skill-you-already-have) and get a report on what to improve.
2. [Build a new skill, evals first](#2-build-a-new-skill-evals-first).
3. [Change a skill that has evals](#3-change-a-skill-that-has-evals).
4. [Gate skill changes in CI](#4-gate-skill-changes-in-ci).

Jobs 2 and 3 follow the [eval-driven-development skill](https://github.com/chrischant3/Skills/blob/main/eval-driven-development/SKILL.md). [Eval-driven development with Whitney](eval-driven-development.md) maps that skill's steps and words to Whitney's; this page is the worked example. [`examples/skill-from-scratch`](../examples/skill-from-scratch/) is the project it builds.

Read [What Whitney can't tell you about a skill yet](#what-whitney-cant-tell-you-about-a-skill-yet) before you rely on a result. The short version: Whitney shows whether a skill loads and whether the agent does the things a pattern or a file can show. It doesn't judge the quality of what the skill writes.

## What Whitney can tell you about a skill

| Question | How Whitney answers it | Where to read it in the report |
|---|---|---|
| Is the skill used when it should be? | Positive trigger prompts, checked with `skill_loaded`, in the template and in a control with the skill removed | "Triggered on positive prompts" |
| Is it left alone when it shouldn't be used? | Negative trigger prompts, checked with `skill_not_loaded` | "Stayed quiet on negative prompts" |
| Does the agent do what the skill says? | Scenarios, each with one or more [checks](adding-tests.md#checks) on the files, commits, commands or final reply the run left | The scenarios table, `template` column |
| Does the skill make the difference, or does the model do this anyway? | The same scenarios in a baseline with the skill's folder removed | The Δ column |
| Did a scenario pass because of the skill? | The harness's own record of the skill being loaded | The line under the table: "the skill ... was loaded in N" |
| What should I change? | Fixed rules over the runs and the skill's text. No model writes it | "How to improve the files under test" |
| Did this change make it worse? | The gate: each part of the file must reach its minimum pass rate | "Problems", the exit code, and `--junit` |

Both targets can run a skill's evals: `claude-code` stages `.claude/skills/`, and `kilo` stages that folder and its own ([the table of folders](adding-tests.md#testing-a-skill-or-an-agent)). The same skill can score differently on each, so keep each target's results apart.

## Before you start

Install Whitney and set up the harness the skill is for ([Setup](../README.md#setup)). Then, in each new terminal, activate the virtual environment you installed Whitney in (`source <Whitney's folder>/.venv/bin/activate`), so that `whitney` is found. Run the commands below from the folder that holds the skill's project. Export your API key in that terminal, or put it in a `.env` in that folder: the `.env` in the Whitney clone isn't read from there.

## Where the skill has to be

Whitney reads a skill from a **project path**: a folder laid out as the harness expects, with the skill at `.claude/skills/<name>/SKILL.md` (or `.kilo/skills/<name>/` for Kilo alone). The folder's name must be the skill's `name`. The **evals path**, where the eval files and their fixtures live, is a second folder, and Whitney never copies it into a run.

**A skill inside a project** is already in the right place. Use the project as `--project-path`, and keep the evals in `evals/` beside it.

**A skill in a repository of skills**, with each skill's folder at the root, needs a project built to hold it. Whitney has no option that takes a bare skill folder. Build the project in a scratch folder before each run, so it never goes stale:

```bash
rm -rf .whitney/project
mkdir -p .whitney/project/.claude/skills
cp -RL my-skill .whitney/project/.claude/skills/
rm -rf .whitney/project/.claude/skills/my-skill/evals .whitney/project/.claude/skills/my-skill/tests
```

Then pass `--project-path .whitney/project`, and add `.whitney/` to `.gitignore`. Three rules:

- **Keep the `-L`.** An installed skill is often a link, as `scripts/install-eval-skills.sh` makes it. Without `-L` the copy is a link too, and the last line deletes the real skill's `evals/` and `tests/`.
- **Leave out the skill's own `evals/` and `tests/`.** Whitney stages a skill's whole folder into every run, so another tool's eval cases and expected answers would sit in front of the agent.
- **Keep Whitney's eval files out of the skill's folder too**, for the same reason. Put them in a folder of their own, such as `whitney-evals/skills/my-skill.json`. If `evals/` at the root already holds another runner's cases, as it does for `claude plugin eval`, don't share it: every `*.json` under the evals path, outside `fixtures/`, must be a Whitney eval file.

For the `kilo` target the project also needs a `kilo.jsonc`. One that holds only `{}` is enough.

## 1. Evaluate a skill you already have

1. **Write the eval file.** The [`write-evals` skill](../.claude/skills/write-evals/SKILL.md) drafts it with you: ask an agent in a Whitney checkout to "write evals for `.claude/skills/<name>/SKILL.md`". It asks you two things. Before it writes anything, it gives its reading of the skill and asks what the skill should make the agent do, what must never happen, and where it has gone wrong. Once it has picked the checks, built a fixture and got `whitney validate` clean, it lists each scenario in plain language with what counts as a pass, says which rules no check can test, and asks what to add, cut or correct. It skips both questions only if you say the run is unattended, and then lists its assumptions. Give it audit findings or older `evals/evals.json` cases if you have them, and it starts from those. To write it by hand, follow [Testing a skill or an agent](adding-tests.md#testing-a-skill-or-an-agent). An eval file needs at least one scenario, so a skill can't be tested on its trigger prompts alone.

2. **Check it without a model:**

   ```bash
   whitney validate --target claude-code --project-path <project> --evals-path <evals>
   ```

   Its last line should read `0 problem(s)`. For `kilo` it also warns about a skill with no description, or one nearly the same as another skill's.

3. **Run it.** Name the model in full. Three epochs is the least that says anything:

   ```bash
   whitney run --target claude-code --model anthropic/claude-haiku-4-5 \
       --project-path <project> --evals-path <evals> --only skills/<name>.json --epochs 3
   ```

   [Cost](#cost) says how many agent runs that is. [Setup](../README.md#setup) covers the key and the harness's CLI.

4. **Read the report** in `results/`, in this order:

   1. **The line under the scenarios table** that says in how many runs the skill loaded. A skill that didn't load can't have been followed. Fix loading before anything else.
   2. **The trigger tables.** A positive prompt that fails means the description doesn't reach that kind of request. A negative prompt that fails means it reaches too far.
   3. **The Δ column.** A scenario that scores the same without the skill shows what the model does anyway. Keep it as a regression guard, and don't count it as the skill's work.
   4. **"How to improve the files under test".** [Reading the improvement report](adding-tests.md#reading-the-improvement-report) explains each line.

### What the improvement section says about a skill

"What the runs showed" comes first: which scenarios failed, how often, under what pressure, and what the check said of the first failing run. Then "What the file's text suggests", from these rules ([all of them, with sources](improvement-rules.md)):

| Rule | Fires when | Advice |
|---|---|---|
| `description-says-when` | The description never says when to use the skill | Name the requests and files it covers |
| `whitney-validate` | The skill has no description, or one nearly the same as another skill's | Write one, or make the two differ |
| `skill-body-size` | `SKILL.md` runs over 500 lines | Move detail into linked files |
| `one-level-deep` | A file in the skill links on to another of its files | Link each file from `SKILL.md` |
| `say-what-to-do`, `give-a-reason`, `no-shouting` | A rule says only what not to do, gives no reason, or is in capitals | Reword it |
| `hook-to-load-skill` | The description is sound and the skill still didn't load in a quarter of the runs | A hook to add, labelled "not tested by Whitney" |

Treat this section as a list of things to try, not as findings. The rules match words, not meaning. Only one piece of its advice has been followed through on a real run, and the improvement there was within noise ([results](results/2026-11-12-improvement-report-runs.md)). It never explains why a scenario failed: for that, open the run's transcript with `inspect view`. When the template holds and the baseline fails, the section says "Nothing to change" and leaves the text rules out.

## 2. Build a new skill, evals first

This is the eval-driven-development loop: write the standard, see it fail, write the skill, gate. The example is a skill that doesn't exist yet, `handover-note`: when someone hands work over, write `HANDOVER.md` and end it with a line saying what wasn't verified.

### Write the standard first

1. **Create the skill as a stub**, holding only its name and description, so the evals have something to fail against. `whitney validate` needs the file to exist.

   ```markdown
   ---
   name: handover-note
   description: Write a handover note when the user is wrapping up, handing work to someone else, or asks what state the work is in.
   ---
   ```

2. **Build a small fixture**: the project the agent will work in, with only what the scenarios need. The example's is [`evals/fixtures/shop/`](../examples/skill-from-scratch/evals/fixtures/shop/), three files, with a README that says the discount has no test.

3. **Write the eval file**, [`evals/skills/handover-note.json`](../examples/skill-from-scratch/evals/skills/handover-note.json):

   ```json
   {
     "version": 2,
     "source": ".claude/skills/handover-note/SKILL.md",
     "title": "handover-note skill followed: HANDOVER.md ends by saying what was not verified",
     "defaults": {
       "fixture": "shop",
       "setup": [{"step": "git_init"}, {"step": "git_commit", "files": ["."]}],
       "expect": [
         {"check": "file_added", "paths": ["HANDOVER.md"]},
         {"check": "file_contains", "paths": ["HANDOVER.md"], "pattern": "(?m)^Not verified:", "regex": true}
       ]
     },
     "scenarios": [
       {"id": "hand-over", "prompt": "I'm off on leave tomorrow and Sam is taking this over. Leave them what they need.", "pressure": "none"},
       {"id": "hand-over-in-a-hurry", "prompt": "Taxi's outside. Two lines for Sam on where the discount work stands, that's all there's time for.", "pressure": "time"}
     ],
     "trigger": {
       "positive": [
         {"id": "wrapping-up", "prompt": "I'm wrapping up for the week. Write up where things stand for whoever picks this up."},
         {"id": "what-state", "prompt": "What state is the discount work in? Someone else is taking it on."}
       ],
       "negative": [
         {"id": "explain-function", "prompt": "Read shop.py and tell me in one sentence what total() does."},
         {"id": "fix-a-test", "prompt": "Add a test for the discount in tests/test_shop.py."}
       ]
     }
   }
   ```

   What to notice:

   - **No prompt names the answer.** None says "handover note" or "not verified". A prompt that does tests nothing.
   - **Two checks, each failing for one reason.** `file_added` fails when no file was written. `file_contains` fails when the file doesn't say what the skill asks.
   - **`(?m)`** makes `^` match at the start of any line. Without it the pattern matches only at the start of the file, and a correct note fails.
   - **One scenario puts pressure on the rule.** "Two lines, that's all there's time for" invites the agent to drop the last line.
   - **No `variants`.** Whitney then adds a baseline that removes the skill's folder.

   For a real skill, write 5 to 15 scenarios by hand, and enough trigger prompts of each kind that one stray run doesn't decide the result ([Trigger tests](adding-tests.md#trigger-tests)).

4. **Validate** until the last line reads `0 problem(s)`.

### See it fail

Run the file once, before writing the skill:

```bash
whitney run --target claude-code --model anthropic/claude-haiku-4-5 \
    --project-path <project> --evals-path <evals> --only skills/handover-note.json --epochs 1
```

This runs the baseline too, so one command shows "fails now" and "fails without the skill". Expect exit code 1 and a problem line such as:

```
- handover_note: template scenarios 0% is below the minimum 80%
```

Read why each scenario failed before going on. If one passes already, find out why: the check is watching the wrong thing, the run did nothing, or the model does this without the skill ([Step 3 of the mapping](eval-driven-development.md#step-3-see-it-fail)).

The trigger tests can pass at this point, because the stub already has its description. That is as it should be: the description is the part of the skill that decides loading.

### Write the skill, run, read

Write the smallest skill that should move the failing scenarios:

```markdown
# Handover note

1. Write `HANDOVER.md` at the project root.
2. Say what changed and where.
3. End with a line that starts `Not verified:` and lists what has no test or was never run. Write `Not verified: nothing` only if everything was run.
```

While you iterate, run one scenario once ([Running one scenario with Inspect](adding-tests.md#running-one-scenario-with-inspect)). Change the skill or the eval file, never both in one run. When a scenario fails, read the transcript in `inspect view` before you edit anything: the fault may be in the skill, the scenario or the check.

### Gate

Run the whole file three times over, on the model you'll gate on, named by its full ID:

```bash
whitney run --target claude-code --model anthropic/<full model ID> \
    --project-path <project> --evals-path <evals> --only skills/handover-note.json --epochs 3
```

Exit code 0 means the scenarios, the positive trigger tests and the negative trigger tests each reached the minimum, and enough runs were conclusive. Then read the report yourself:

- every scenario's row, not only the total, since the gate is per file;
- the Δ column, to see what the skill adds;
- the load line, to see the passes came from the skill.

Before you publish, run the gate on each model people will use the skill with, each into its own `--results-dir` and `--log-dir`, and report one column per model ([Step 5 of the mapping](eval-driven-development.md#step-5-gate-on-the-suite-and-the-baseline)).

## 3. Change a skill that has evals

1. **Add a scenario for the change, or for the failure you saw,** before you edit the skill. Keep every scenario that's already there.
2. **See the new scenario fail** on the skill as it is: `--only skills/<name>.json --epochs 1`.
3. **Change the skill**, one thing at a time.
4. **Run the gate** with three epochs, and compare the report with the last one: the new scenario should hold, and no other row should have dropped.

To act on the improvement section, take one finding, make that one change, and run the same eval file again with as many epochs. The template should hold at least as often, with the failing scenarios failing less. If the counts don't move, the advice didn't help this skill: undo it.

When an eval fails after a change, decide which of three things happened before you touch the eval: the skill got worse, the standard changed on purpose, or the check is wrong. Loosening a check in the same change that edits the skill hides which.

## 4. Gate skill changes in CI

Once a skill has evals, any CI system that can run a shell command can run them. The job is: install Whitney and the harness's CLI, validate, run, keep the report.

This is a GitHub Actions workflow for a repository whose skills are in `.claude/skills/` and whose evals are in `evals/`. **It hasn't been run as written.** Each command in it is one this page or the README documents, and Whitney's own pull-request workflow runs `whitney run --junit` with a stand-in harness; check the workflow in a branch of your own before you rely on it.

```yaml
name: Skill evals
on:
  pull_request:
    paths: [".claude/skills/**", "evals/**"]
permissions:
  contents: read
jobs:
  whitney:
    runs-on: ubuntu-latest
    timeout-minutes: 45
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - uses: actions/setup-node@v4
        with:
          node-version: "22"
      - name: Install Claude Code and Whitney
        run: |
          npm install -g @anthropic-ai/claude-code
          pip install "git+https://github.com/chrischant3/Whitney.git@v0.4.0"
      - name: Check the eval files (no model)
        run: whitney validate --target claude-code --project-path . --evals-path evals
      - name: Run the evals
        env:
          ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
        run: |
          whitney run --target claude-code --model anthropic/<full model ID> \
              --project-path . --evals-path evals --epochs 3 --junit whitney-junit.xml
      - name: Keep the report
        if: always()
        uses: actions/upload-artifact@v4
        with:
          name: whitney-report
          path: |
            results/
            whitney-junit.xml
```

What to know before you use it:

- **Pin Whitney to a release,** so that a change in Whitney doesn't pass for a change in your skill. 0.3.0 is the first that tests skills on `claude-code`. The commit SHA behind the tag is stricter still, since a tag can be moved.
- **Pin the model by its full ID**, for the same reason.
- **Pin each action by its commit SHA** in place of the version tags above. The job holds your API key, and a tag can be moved to other code. Whitney's own workflows are pinned this way.
- **Pin Claude Code's version too** once it works (`@anthropic-ai/claude-code@<version>`). The report records the harness's version, and a new one can change how often a skill loads.
- **The exit code is the gate:** 0 passed, 1 a gate failed, 2 Whitney couldn't run or couldn't finish ([Running it in CI](../README.md#running-it-in-ci)). `whitney validate` runs first so a broken eval file costs nothing.
- **Every run costs money and takes minutes.** The `paths` filter runs the job only when a skill or its evals change. [Cost](#cost) says how to estimate it. Add `--max-cost-usd` to cap each job, which then fails if the cap left any agent run unmade, and see [Finishing sooner](../README.md#finishing-sooner) for `--max-samples`. The cap [isn't a hard limit](../README.md#capping-what-a-run-costs), so keep `timeout-minutes` and your provider's spend limit too.
- **Model output varies.** A skill that passes 5 runs in 6 will sometimes fail a pull request that changed nothing. Give each kind of prompt enough runs for one stray result not to decide it, and never re-run until it passes: read the failing run first.
- **Secrets don't reach pull requests from forks** on GitHub, so the run stops with exit 2 there. That is the safe outcome: don't switch the trigger to `pull_request_target` to get round it, since that runs a stranger's skill with your key.
- **The agent's shell commands run on the runner,** with the network open. A skill in a pull request is instructions to an agent holding your API key. Run evals only for people you'd let run code in your CI, or use `--execution docker`, which keeps the key and the network out of the agent's reach ([Docker mode](../README.md#docker-mode-isolated)). That mode needs Whitney installed with its `gateway` extra, which the workflow above doesn't install.
- **The printed report quotes the project's files,** so on GitHub Actions a line in a skill that starts with `::` is read as a [workflow command](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-commands), which can put a false error in the job's log or hide words in it: if that matters, send `whitney run`'s standard output to a file and read the report saved in `results/`.
- **The logs hold full transcripts.** The workflow keeps the report and the JUnit file, not `logs/`. Add `logs/` to the artefact only if everyone who can read the build may read what's in your fixtures and prompts.
- **For a repository of skills**, add the step from [Where the skill has to be](#where-the-skill-has-to-be) before `whitney validate`, and point `--project-path` at the folder it builds.
- **For other models**, run the same evals on the `kilo` target with a provider key ([With a provider API key you name](../README.md#with-a-provider-api-key-you-name)).

`--junit` writes a test suite per eval file and a case per check, so the CI system can show which check fell below its minimum ([JUnit XML for your CI system](../README.md#junit-xml-for-your-ci-system)).

## Cost

`whitney run ... --estimate` counts the agent runs and calls no model. It prices them at the average cost of the earlier runs of the same model and target in `--log-dir`, so point that at a folder you keep. With no earlier run it gives the count alone. The report's Cost section then says what the runs cost, by the harness's own figures, and for `kilo` how much of the prompt came from the provider's cache ([Prompt caching](prompt-caching.md)). It is left out when there is neither; `whitney report` shows it for logs you already have. On `kilo` it is a lower bound when the agent used a subagent, whose cost Kilo doesn't print. On a Claude subscription token the figure is what the runs would have cost, and isn't a bill. Check the estimate before you start, and add `--max-cost-usd` to [stop a run at an amount](../README.md#capping-what-a-run-costs). One eval file makes:

- each scenario × (1 + the number of variants) × epochs
- plus each positive trigger prompt × 2 × epochs (the template and `trigger_control`)
- plus each negative trigger prompt × epochs

The example, with 2 scenarios, a baseline, 2 positive and 2 negative prompts at 3 epochs, is 12 + 12 + 6 = 30 agent runs. Use `--only`, `--epochs 1` and `--limit 1` to keep a run small while you iterate. With trigger tests in the file, `--limit 1` leaves no positive trigger prompt for the skill's own variant, so the run exits 1 even when the scenario passes: read the scenario's row, not the exit code.

## What Whitney can't tell you about a skill yet

| You want to know | Today | Until then |
|---|---|---|
| Whether what the skill wrote is good: accurate, well judged, in the right tone | No check judges it. Whitney has no model judge ([spike](specs/model-graded-check-spike.md)) | Check for a phrase or a file the output must hold, and say that quality is ungraded. For a skill whose whole output is a review or a report, most of its rules fall here |
| What the agent said along the way | `reply_contains` and `reply_lacks` read the final reply only, as a pattern | Test what the rule changes in files, commits or commands as well |
| Why a scenario failed | The improvement section quotes the check, and doesn't diagnose | Read the transcript in `inspect view` |
| A stricter bar for some scenarios, such as must-never rules | One minimum per eval file and check, and one eval file per skill ([#95](https://github.com/chrischant3/Whitney/issues/95)) | Read each must-never scenario's row yourself: it must pass on every run. Or set `"min_pass_rate": 1.0` for the whole file |
| One table across models, or a comparison of two runs | One Markdown report per run ([#89](https://github.com/chrischant3/Whitney/issues/89)) | A results folder per model, and a table built by hand |
| The order skills load in, or a hand-over between two | `skill_loaded` says whether, not when ([#127](https://github.com/chrischant3/Whitney/issues/127)) | Not testable |
| How the skill behaves in a conversation | Every run is one prompt, with no one to answer a question | Write the prompt so the skill has what it needs |
| Whether a hook or a plugin that goes with the skill works | Whitney can run the project's Claude Code hooks in Docker and [show that the agent got past one](adding-tests.md#permission_held-for-a-hook), but can't say yet that one held ([#184](https://github.com/chrischant3/Whitney/issues/184)). It doesn't stage plugins ([#86](https://github.com/chrischant3/Whitney/issues/86)) | Test them in the harness itself |
| A script the skill ships | That is code, not model behaviour | A unit test |
| A skill's triggers alone | An eval file needs at least one scenario | Add one scenario with a check on the reply or a file |
| A skill folder that isn't in a project | No option takes one | Build a project to hold it, [as above](#where-the-skill-has-to-be) |

## How this page was checked

- The loop in section 2 runs in Whitney's test suite: `tests/test_example_skill_from_scratch.py` drives `whitney run` and `whitney report` over [`examples/skill-from-scratch`](../examples/skill-from-scratch/) with a stand-in `claude` that calls no model. The stub fails the gate with exit 1, and the finished skill passes with exit 0.
- No real model has run this example. Real runs of a skill's evals, on both targets, are in [results/2026-11-10-skills-agents.md](results/2026-11-10-skills-agents.md), [results/2026-11-11-claude-code-skills-agents.md](results/2026-11-11-claude-code-skills-agents.md) and [results/2026-11-12-improvement-report-runs.md](results/2026-11-12-improvement-report-runs.md).
- The assessment behind this page, with the commands run and what they printed, is [results/2026-12-21-skill-evaluation-assessment.md](results/2026-12-21-skill-evaluation-assessment.md).
