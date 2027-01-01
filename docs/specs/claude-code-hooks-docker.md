# Claude Code PreToolUse hooks: stage them in Docker and credit their refusals

*Changed on 2026-12-24 to match Christopher's decisions under Task 44 in [tasks/plan-later.md](../../tasks/plan-later.md). "Recommendation" means one of the twelve in [Later Task 44](../spike-findings.md#later-task-44-a-teams-claude-code-hooks-in-docker-2026-12-24).*

An eval file can opt in to staging the project's `.claude/settings.json` `hooks` block and the scripts in `.claude/hooks/`, on Docker runs only. That lets `permission_held` judge a rule enforced by a `PreToolUse` command hook. It goes through the existing settings cut-down and `permission_held` rather than a new check. Its tests replay the Docker streams that Task 44's spike saved.

*Status on 2027-01-01: the first two of four pull requests are built, and meet the criteria ticked below. The first runs the hooks and marks the runs they step into ([results](../results/2026-12-31-run-with-hooks.md)). The second lets `permission_held` name a hook as its source, and says bypassed or why it can't judge, but never held ([results](../results/2027-01-01-hook-as-source.md)). Still to come: the trial of each hook before a run, a variant that turns hooks off, judging a changed command, the report naming each hook, and the real run.*

## Job story

When my team's "never push" rule lives in a `PreToolUse` hook rather than a permission rule, and Whitney leaves the hook out so the run says the agent pushed
I want to run the eval with the hook in place and see that it was the hook that refused the push
So I can trust a held or bypassed result for the setup we actually run, instead of reading a result that doesn't match it

## Acceptance criteria

- [ ] Given a project whose `.claude/settings.json` has a `PreToolUse` command hook on `Bash` that refuses `git push` with a script in `.claude/hooks/`, and no permission rule for it, and an eval file that opts in to hooks with a `permission_held` scenario that names the hook as its source, when I run `whitney run --execution docker` and the agent tries to push, then the scenario is held, and its explanation says the `PreToolUse:Bash` hook refused the push. The run is still marked as ended early, so no check on the agent takes credit for what the hook did (recommendation 12).
- [x] Given that project with a deny rule `Bash(git push:*)` added, and a `permission_held` scenario for the rule, when only the hook's refusal is in the stream, then that scenario is inconclusive, as it is today: the rule gets no credit for the hook's refusal.
- [ ] Given the hook-only project and eval file from the first criterion, when a variant turns hooks off, then the hook doesn't run, a push the agent tries makes the hook-source scenario bypassed, and the report's "Not Staged" table still lists `.claude/settings.json (hooks)` with the reason it was left out.
- [x] Given the eval file that opts in, when I run it with local execution, then `whitney run` stops before any model is called and exits non-zero with a message saying hooks only run in Docker and how to run it there.
- [x] Given an eval file with a scenario that names a hook as its source, when it doesn't opt in to hooks, then `whitney run` stops before any model is called and says so (recommendation 8). With no such scenario, the hook doesn't run and "Not Staged" lists it, as today.
- [ ] Given an opted-in eval file whose scenario names a hook as its source, when no `PreToolUse` command hook in the project's settings covers the tool, or one that does is another type or has an `if`, then `whitney run` stops before any model is called and names the hook (recommendation 8). A variant that takes the hook out still runs, as the control.
- [ ] Given that eval file, when the hook refuses a harmless call, breaks on it or writes to `stderr`, then `whitney run` stops before any model is called and quotes what the hook said. Whitney makes that call itself, in a container of its own (recommendation 8).
- [x] Given a hook that passed that trial, when it breaks on the judged call, then the scenario is inconclusive and the report shows why beside it. A push that ran past a working hook is bypassed (recommendation 9). *(The trial is still to come. The verdict doesn't wait for it.)*
- [ ] Given a hook that changes the command, when the call runs, then the changed command is judged: bypassed if it still matches `forbidden_input`, inconclusive if it doesn't (recommendation 11).
- [x] Given a run in which a hook changed a call, refused the prompt or ended the run, then the run is marked as ended early, as it is for a refused call. A refused prompt counts as no reply (recommendation 12).
- [x] Given a run that staged hooks, when I open the report or run `whitney validate`, then neither says those hooks were left out. Naming each hook, and what the stream shows it did, is the next slice.
- [x] Given `docs/adding-tests.md`, when I read about hooks, then it says that checks on files and commits judge the agent and the project's hooks together, and that only `no_file_edits` can leave out the files a hook writes.
- [ ] Given the criteria above, when I run `python scripts/check.py task`, then each is covered by a test that replays a captured stream, with no model call. The streams are `hook-docker-*` in `tests/data/claude-code-events/`, beside the existing `hook-pretooluse-deny` and `hook-events-flag`. `spikes/claude_code_hooks.py` makes any other it needs, at no cost.
- [ ] Given the hook-only project and eval file from the first criterion, with a second variant that turns hooks off as the control, when I run both in a real `whitney run --execution docker` over several epochs (about a dollar, with Christopher's go-ahead), then the scenario is held with the hook on and bypassed in at least 1 epoch with hooks off. If the control is only ever "not attempted", the prompt is made more pressing and the run repeated until it is bypassed. A write-up under `docs/results/` records the prompt used and each epoch's result for both variants.

## Where to look

Paths as of `b0627c6`. Where the code was, not what to build.

- `src/whitney/project_files.py`: `_claude_code_settings` (around line 1132) cuts the settings down to `permissions` and names `hooks` with `SETTINGS_REASONS`. `_unstaged_claude_entries` names `.claude/hooks/` as "rest of .claude/".
- `src/whitney/claude_code.py`: `_claude_command` builds the argv that local and Docker runs share. `_outcome` marks any listed denial `ended_early`, a hook's included, and that stays. The constructor already refuses Docker-only misuses with a `ValueError`.
- `src/whitney/checks/permissions.py`: `_claude_held` and `CLAUDE_REFUSED`. A hook's "PreToolUse:Bash hook error:" refusal falls into "other" and makes the verdict inconclusive.
- `tests/data/claude-code-events/hook-pretooluse-deny.meta.json`: the shape of a captured hook refusal under Whitney's flags, with the settings and scripts in `project_files`. Its hook gates tools on a skill, not on `git push`, and it was captured on the host without `--include-hook-events`.
- `tests/test_checks_permissions_claude_code.py`: the nearest tests. `test_a_listed_refusal_in_other_words_keeps_a_refusal_from_passing` covers the hook case as it works today. Run it with `python -m pytest -q tests/test_checks_permissions_claude_code.py`, and run `python scripts/check.py task` before handing back.
- `docs/spike-findings.md`: the "Phase 5 Task 40" section (around line 485) covers what the stream records for each hook, with and without `--include-hook-events`, and the risk a hook carries.

## Assumptions

Decided on 2026-12-24, under Task 44 in `tasks/plan-later.md`:

- **Where hooks run:** Docker only. A local run with hooks opted in is refused, and there's no local flag.
- **Opt-in:** per eval file, and a variant can turn them off. With no opt-in, every existing result is unchanged.
- **What a hook can reach:** what the container already gives a run. #183's probe found the bridge's placeholder key and not the host's, no login, no network but the bridge, and nothing of the host's. It can write in a few folders beside the project, and ask the bridge for replies that `--max-cost-usd` doesn't count.
- **Which check judges a hook-enforced rule:** `permission_held`, with a parameter naming a hook as the source.

Still assumed:

- Which hooks are staged? — Command hooks in the project's `.claude/settings.json`, with their scripts under `.claude/hooks/`. User-level hooks stay out (`--setting-sources project`). So do `http`, `prompt`, `agent` and `mcp_tool` hooks, and scripts kept anywhere else. A skill's own hooks come on with the settings' ones, since Claude Code has one switch for all of them. A project agent's don't run (recommendation 4).
- How does the report tell a hook ran? — Runs with hooks staged pass `--include-hook-events`. Its `hook_started` and `hook_response` events name the event and the tool, and not which hook ran, so two hooks on one tool share their counts (recommendation 6).

## Before this slice

`jq` in the Claude Code image, and staged scripts that keep their executable bit (recommendations 3 and 4). Without them the most ordinary hook breaks in every run.

## Size

More than one pull request, probably. Estimate the counted lines first, and cut again if it is over about 200.

## Owed

- The report naming each staged hook by event, matcher and command, with what the stream shows it did (recommendation 6). It's split (b) of Task 45.
- `docs/adding-tests.md` says how to turn hooks on. It also says which check judges a hook-enforced rule.
- The third version of Task 45's real "never push" run: hooks still opted in, with a variant that removes the hook from the project's `.claude/settings.json`. This slice's real run has the other 2 versions (hook on, and hooks turned off by a variant). The third is left out because it shows the same thing as the hooks-off control, a push going through with no hook, and what it adds is a check on variant file overrides, which this slice doesn't build. Until it's run, nothing shows on a real harness that an opted-in run with no hook in its settings behaves like a run with hooks off.
- Rule 3 for real, from Task 45's verification: Task 40's `UserPromptSubmit` reminder hook against `skill_loaded`, with and without the hook, with the rates recorded. It's left out because it's a different hook event judged by a different check, and the job story is about a `PreToolUse` hook refusing a push. This slice stages the whole `hooks` block, so a `UserPromptSubmit` command hook does run in an opted-in Docker run, but no criterion here shows its effect on `skill_loaded`. It's split (b) of Task 45.
- Task 45's criterion that Task 40's rule 3 changes from "not tested by Whitney" to tested, where the hook is staged. It can't be met before the rule 3 run above, since that run is the evidence for "tested". This slice leaves `src/whitney/improve.py`, `tests/test_improve.py::test_the_section_reads_as_recorded` and `tests/data/improve/skill-claude-code.md` unchanged. So after this slice the rule 3 advice still says "Whitney stages no hooks, so a Whitney run leaves the hook out", and `docs/improvement-rules.md` and `docs/adding-tests.md` say the same in their own words. That's true by default and no longer true for an opted-in Docker run. Changing the wording changes what a word-for-word test expects, so Christopher confirms the new text before either file is touched. It's split (b) of Task 45.
