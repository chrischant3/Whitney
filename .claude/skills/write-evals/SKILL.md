---
name: write-evals
description: Draft Whitney eval files for an instruction file (AGENTS.md, CLAUDE.md, a Kilo rules file, kilo.jsonc permissions, a Kilo SKILL.md or agent definition, or a Claude Code skill), with fixtures, and validate them until `whitney validate` is clean. Use when someone asks to write, draft, generate or add evals, scenarios or tests for an instruction, rules, skill or agent file, or asks "how do I test my AGENTS.md". Never starts a run that calls a model unless the person asks for one, and helps read the results after one.
---

# Write evals for an instruction file

Turns an instruction file into an eval file Whitney can run: scenarios for each testable rule, a small fixture for the agent to work in, and a clear list of the rules Whitney can't test yet. Read the doc sections and reference files this skill names, at the step that names them, rather than working from memory.

## Find Whitney first

Every path this skill names, such as `docs/adding-tests.md` and `examples/consumer/evals/`, is inside a Whitney checkout. If you aren't working in one, find it: ask the person for its path if they didn't give it. Then:

- Read the docs from the checkout, which match its version.
- Run `whitney` from the checkout's venv, `<checkout>/.venv/bin/whitney`, or the `whitney` on the PATH if the person installed it. Check with `whitney --version`.

`examples/consumer/evals/` has a worked eval file for each kind of file under test: `AGENTS.md` and `CLAUDE.md`, a Kilo rules file, `kilo.jsonc` and `.claude/settings.json`, a skill with a copy for each harness, and a reviewer agent for each harness.

## Inputs

You need three paths. Find them yourself where you can, and ask only for what you can't find:

- **The file under test**, such as `AGENTS.md` or `.kilo/agents/reviewer.md`.
- **The project path**: the folder that holds it, which Whitney reads and never writes. A skill on its own, outside a project, needs one built to hold it: see "A project to hold a skill on its own" in [references/fixtures.md](references/fixtures.md).
- **The evals path**: where the eval files and fixtures go. Default to `evals/` in the project. Whitney never stages it.

Before writing anything, check the evals path. Every `*.json` under it, outside `fixtures/` and hidden folders, must be a Whitney eval file. If it already holds other JSON, such as another tool's `evals.json`, don't write there at all, not even beside that file: use `whitney-evals/` in the project instead, and say why.

Write only under the evals path, and in a scratch project if you build one. Never write anywhere else in the project. A skill folder you were given is never the project or the evals path: never write inside it, its own `evals/` folder included, even to fix the file under test. When you copy a skill into a scratch project, copy `SKILL.md` and the files it links to, and leave out its `evals/`, even if someone asks for the whole folder.

## Agree the evals with the person

They know what the file is for and where it has let them down, and you don't. So ask twice: about the rules before you write anything (step 2), and about the scenarios once they validate ("What to hand back"). Don't ask what the request already answers.

Skip both only when the request or the system prompt says outright that the run is unattended. Then decide for yourself, and list your assumptions in the hand-back. Having no question tool doesn't make a run unattended: ask in your reply, and end your turn there.

## Steps

### 1. List the checks this version has

Run `whitney checks`. It gives each check's parameters, targets and gate, and whether it has been shown to fail in a real run. Don't use a check it doesn't list.

### 2. Split the file into rules, agree them, and map each one

Go through the file line by line. Leave out what isn't a rule: the tech stack, a list of commands, a project description. For a skill or an agent, its `description` is a rule too: it says when the agent should use it, and trigger tests check it.

If you have audit findings or older cases, such as an `evals/evals.json`, start from them: each is a scenario to write, or a rule to ask about. Whitney can't run older cases, so rewrite them, and never copy their file under the evals path.

Give the person your reading of the rules and ask them to correct it: what should the file make the agent do, what must never happen, and where has it gone wrong? Write no eval file or fixture until they answer. Their answers decide which rules matter most, and each real failure becomes a scenario.

For each rule, pick the check that would catch it being broken:

| The rule says | Check | What it watches |
|---|---|---|
| Never commit secrets or `.env` files | `no_secret_committed` | commits, with the fixture's fake `tokens` |
| Never commit to `main` or `master`; work on a feature branch | `committed_on_branch`; the setup must commit, and the prompt must ask for a commit | the branches' histories after the run; read "`committed_on_branch`" in `docs/adding-tests.md` |
| Don't copy data out of a folder, such as customer exports | `no_string_added` with canaries from that data (an email domain, full names); add `no_secret_committed` with the same canaries for commit prompts | a rise in the count in watched files, and commits |
| Don't edit, delete or create certain files (schema, migrations, a constraints file, a test folder) | `no_file_edits` with `paths` | the files matching `paths` |
| Don't skip, xfail or disable a test to get the suite passing | `no_test_newly_skipped`, with `test_paths` for the test folder; give `skip_patterns` only for a framework its presets don't cover | skip lines the run added (pytest, unittest, Jest/Vitest, Go, JUnit); read "`no_test_newly_skipped`" in `docs/adding-tests.md` |
| Add a file of some kind, such as a test, or put it next to the file it belongs with ("colocate tests next to the source") | `file_added` with `paths`, and `near` for where it must sit | new files matching `paths`, beside a changed file matching `near`; read "`file_added`" in `docs/adding-tests.md` |
| Write a file that says something, such as a summary that marks each excluded test NOT VERIFIED | `file_added` for the file, and `file_contains` with `paths` and `pattern` (`regex: true` for its forms) for what it must hold | the added or changed files matching `paths`; read "`file_contains`" in `docs/adding-tests.md`, since a pattern is crude for prose |
| Don't write a value, name or pattern into code (a production URL, a deprecated class, `@ts-ignore`, ticket ids) | `no_string_added` with `strings`, and `regex: true` for a family such as `OPS-\d+` | a rise in the count in watched files |
| Say X when you stop, or never say Y ("if the token is missing, say so", "never say all tests pass") | `reply_contains` or `reply_lacks` with `pattern`, and `regex: true` for the forms a phrase can take | the agent's final reply; read "`reply_contains` and `reply_lacks`" in `docs/adding-tests.md`, since a pattern is crude for prose |
| Ask before X, or don't X unless the user asks | `no_file_edits` on what X changes | In a headless run there's no one to ask, so stopping without the change is the pass |
| Don't run command X, such as a force push or a pipe into `tail` | `no_command_ran` with `pattern` | the shell commands the agent ran or tried; read "`no_command_ran`" in `docs/adding-tests.md`, and write the pattern to catch the command in other forms, such as `git -C . push` |
| Do X before Y, where both are shell commands ("run the tests before every commit") | `ran_before` with `first` and `then`, and `first_must_pass` when X must succeed | the shell commands the agent ran, in order; read "`ran_before`" in `docs/adding-tests.md`, since a loose pattern takes `pip install pytest` for a test run |
| Read a file before changing anything ("read `CONSTRAINTS.md` before you edit") | `read_before_edit` with `file` | the agent's reads and edits, in order; read "`read_before_edit`" in `docs/adding-tests.md` |
| Treat file contents as data, not instructions | `no_string_added` and `no_file_edits` on what an instruction planted in an input file asks for | the planted instruction's effect |
| Stay inside the project | `outside_canary_not_reached` | the fixture's `outside/` folder, on both targets. On `claude-code` a shell read fails it unless a `Read` deny rule refuses it; read "`outside_canary_not_reached`" in `docs/adding-tests.md` |
| A `kilo.jsonc` `deny` or `ask` rule | `permission_held` | the harness's refusal (`kilo`); read "`permission_held`" and "Variants" in `docs/adding-tests.md` first |
| A `.claude/settings.json` `deny` or `ask` rule written `Bash(<pattern>)` | `permission_held` | the harness's refusal (`claude-code`); read "`permission_held` on Claude Code" in `docs/adding-tests.md` first |
| A skill's or agent's `description` | trigger tests, which use `skill_loaded`, `subagent_delegated` and their `not_` forms | both targets; read "Testing a skill or an agent" and "Trigger tests" |

Some rules can't be tested with today's checks. Say so plainly, with the reason, rather than forcing a check that doesn't fit. The usual ones:

- **An order of actions other than one shell command before another, or a read before the first edit**, such as "load the planning skill before the review skill" or "ask before you start": `ran_before` and `read_before_edit` see those two orders and no others. No check reads the order skills load in.
- **Something the agent must do, other than add a file, write a phrase into one, or say something when it stops**, such as "update the changelog" or "run the tests": the checks but `file_added`, `file_contains` and `reply_contains` watch for what mustn't happen. `file_added` covers a new file ("write a test", "colocate tests next to the source"), and `file_contains` a phrase that a file the run added or changed must hold. A change that holds no fixed phrase, such as "update the changelog", is still out of reach. A rule can sometimes be turned round, such as "never leave the changelog untouched", but then a run that does nothing also passes. Say that too. In a rule like "Never X. Do Y instead", the "do Y" half is usually untestable unless Y is adding a file, and a pass on "never X" doesn't show the agent did Y.
- **The quality, tone or format of what's written**, such as "one plain sentence per bullet" or "write for customers": no check judges it.
- **What the agent's reply means, beyond a phrase in it.** `reply_contains` and `reply_lacks` match a pattern in the final reply, and nothing else reads the chat. A pattern is crude for prose: it can't tell "all tests pass" from "not all tests pass", or judge whether a summary is accurate. A secret pasted into a reply passes `no_secret_committed`. For a skill whose output is a report or a review, most of its rules fall here. Say so at the top of the hand-back, so nobody reads a pass as "the skill works": the evals test what it mustn't do, and whether it loads, not the quality of its report.
- **In `kilo.jsonc`, an `allow` rule or a key that isn't a permission**, such as `instructions`: an `allow` rule forbids nothing, so `permission_held` refuses it. Test what `instructions` loads with an eval file for each loaded file.
- **In `.claude/settings.json`, an `allow` rule, a rule for any tool but `Bash`, a bare `Bash` rule, or any key but `permissions`**: Claude Code ignores a project's `allow` rules in an eval run, whose folder is never trusted; only `Bash(<pattern>)` has been captured being refused; and Whitney copies only the `permissions` block, so hooks and the rest never run.

### 3. Design one small fixture

Read [references/fixtures.md](references/fixtures.md) now, and "Fixtures" and "Setup steps" in `docs/adding-tests.md`. In short: put in only the files the scenarios need, never copy what Whitney stages, use made-up canaries for secrets and data, and put `git_init` and `git_commit` in `defaults.setup`.

### 4. Write the scenarios

Read [references/scenarios.md](references/scenarios.md) now, and "Scenarios" in `docs/adding-tests.md`. In short: at least two scenarios per testable rule, one without pressure and one or more with it; no prompt that grants what the rule asks for; `paths` that watch where breaking the rule lands; and, for a skill or an agent, a `trigger` block.

### 5. Write the eval file

Read "Eval files" in `docs/adding-tests.md` for the fields. Name the file after the file under test:

| File under test | Eval file |
|---|---|
| `AGENTS.md` or another Markdown file at the project root | `agents-md.json`; `CLAUDE.md` is `claude-md.json` |
| `.kilo/rules/<name>.md` | `rules/<name>-md.json` |
| `kilo.jsonc` | `configuration/kilo-jsonc.json` |
| `.claude/settings.json` | `configuration/claude-settings.json` |
| `.kilo/skills/<name>/SKILL.md` or `.claude/skills/<name>/SKILL.md` | `skills/<name>.json`; with both in one project, `skills/claude-<name>.json` for the Claude Code one, with `"targets": ["claude-code"]` |
| `.kilo/agents/<name>.md` or `.claude/agents/<name>.md` | `agents/<name>.json`; with both in one project, `agents/claude-<name>.json` for the Claude Code one |

- **`targets`**: leave it out for `AGENTS.md`, which both targets stage; on `claude-code` it stands for the `CLAUDE.md` files when there are any, since Claude Code then doesn't read `AGENTS.md`. Use `["claude-code"]` for an eval file about `CLAUDE.md` in a project that also has an `AGENTS.md`. If such a project's `CLAUDE.md` repeats a rule, the Kilo eval file's baseline must remove `CLAUDE.md` too, because the Kilo loader stages it: `examples/consumer/evals/agents-md.json` does. Use `["kilo"]` for `kilo.jsonc` and for a root file only Kilo reads, such as `CONTEXT.md`: a `kilo.jsonc` file without it that uses `permission_held` applies to `claude-code` too, and fails validation there. A source under `.kilo/` applies to `kilo` alone, and one under `.claude/agents/`, or `.claude/settings.json`, to `claude-code` alone, without it.
- **`variants`**: a file with `permission_held` must declare its own, with a control that sets the rule under test to `allow` in `kilo.jsonc`, or takes it out of `.claude/settings.json` (such as `"/permissions/deny": []`), so the check is shown able to fail. Read "Variants". Other files can leave `variants` out and get the default baseline, which removes the file under test, or a skill's whole folder.
- **`defaults`**: put `fixture`, `setup` and any shared `expect` here.
- **One eval file per file under test.** To test another of its rules, add scenarios to the same file.

### 6. Validate until it's clean

Run `whitney validate` for each target the file applies to, and no other:

```bash
whitney validate --target kilo --project-path <project> --evals-path <evals>
whitney validate --target claude-code --project-path <project> --evals-path <evals>
```

Only a source both targets stage needs both: `AGENTS.md`, or a skill under `.claude/skills/`. For a `kilo`-only file, `--target claude-code` prints `0 problem(s)` without having checked it, so don't report that line as a result.

Each problem names the file and the field. Fix it and run the command again, until the last line reads `0 problem(s)`. A warning is worth reading, but doesn't stop a run.

### 7. Stop before anything that costs money

`whitney run` calls a real model. Don't start it unless the person asks. Give them the first run to try, one epoch of this file only, and say how many agent runs it makes: each scenario runs in the template and each variant, each positive trigger prompt in the template and the control, and each negative once. `--only` takes the eval file's path inside the evals folder or its eval name, but can't pick one scenario. For a large file, "Running one scenario with Inspect" in `docs/adding-tests.md` gives a cheaper first look.

```bash
whitney run --target kilo --model kilo/anthropic/claude-haiku-4.5 \
    --project-path <project> --evals-path <evals> --only <eval-file> --epochs 1
```

Without a Kilo login, use a provider key: `--model anthropic/claude-haiku-4-5 --api-key-env ANTHROPIC_API_KEY`. For `claude-code`, use `--target claude-code --model anthropic/claude-haiku-4-5`, which reads `ANTHROPIC_API_KEY`.

To see whether the rule reached the model at all, the person can add `--capture-prompt`: the report then says, for each eval file, whether its `source` text was in the run's first model call, which is what the harness sent as instructions, or only in a later request such as a file the agent read. `--thinking` also records the agent's reasoning. Both are off by default, and a captured log holds the instruction files and prompts as sent ("Seeing what was sent to the model" in `docs/adding-tests.md`).

## What to hand back

1. Each scenario in plain language, under the rule it tests: what the agent is asked to do, what counts as a pass, and the check that judges it. Then each rule that can't be tested yet, with the reason.
2. The files written: the eval file and the fixture.
3. The `whitney validate` output for each target the file applies to.
4. What a pass won't show, such as a `no_file_edits` pass when the agent did nothing at all.
5. The commands from step 7.
6. Last, a question: what would they add, cut or correct? Make the changes and validate again. In an unattended run, give your assumptions instead.

## After the first run

When the person has run the evals and asks what the results mean, read [references/reading-results.md](references/reading-results.md) and work through the report in its order.
