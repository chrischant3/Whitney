# The Claude Code runs that waited for a credential, 2026-12-22

Four tasks in [tasks/plan-later.md](../../tasks/plan-later.md) each had a box that needed a real Claude Code run: 59 (what a run writes), 60 (what a capture keeps), 48 (nested instruction files) and 50 (tests before a commit). [Issue #100](https://github.com/chrischant3/Whitney/issues/100) gathered them, and on 2026-12-22 the maintainer approved them with a $5 ceiling for all of them together, on the subscription token.

**In short:**

- Claude Code wrote nothing of its own into the project folder in any of the 19 runs whose folders were listed. It wrote its own files into the temporary HOME.
- The "changed" flags were right on all 44 later calls. Unlike Kilo's earlier runs, some calls did change: every subagent call, and every call after a deferred tool was loaded.
- Nested instruction files load as Claude Code's docs say. A `CLAUDE.md` that loads on a write arrives after the file is written.
- The agent ran the tests before its commit with the rule and not without it. Whitney scored both runs **inconclusive**, because of a fault described [below](#two-problems-these-runs-found).
- The skill-loading run on `kilo` **wasn't made**: the Kilo login on this machine has expired.

## Setup

- **Harness:** Claude Code 2.1.355, local, model `claude-haiku-4-5`, with `CLAUDE_CODE_OAUTH_TOKEN` and no `ANTHROPIC_API_KEY`. Each run's `init` event says `"apiKeySource": "none"`.
- **Scripts:** [`spikes/recorded_run.py`](../../spikes/recorded_run.py) runs Whitney's own command line and records folders, requests and cost beside it. [`spikes/claude_code_hierarchy.py`](../../spikes/claude_code_hierarchy.py) runs the nested-file cases.
- **One difference from an ordinary Whitney run:** each `claude -p` was given `--max-budget-usd 0.25`. That isn't only a limit. Claude Code then adds a line such as "USD budget: $0/$0.25; $0.25 remaining" to the first message and to tool results, so these requests are slightly longer than a run without it.
- **Raw output** stayed in a scratch folder and isn't committed: a request holds the account's own ids. [`2026-12-22-claude-code-runs/`](2026-12-22-claude-code-runs/) holds the listings, counts and places, with this machine's paths and ids replaced.

## Cost

Claude Code's own `total_cost_usd`, at list prices. On a subscription token it counts against the plan's usage limits.

| Task | Runs | Cost |
|---|---|---|
| 59 | 2 | $0.06 |
| 60, `claude-code` | 15 | $0.61 |
| 60, `kilo` | 5, all refused at sign-in | $0.00 |
| 48 | 14 | $0.43 |
| 50 | 2 | $0.07 |
| **Total** | **33 on Claude Code** | **$1.16 of $5** |

## Task 59: what a real run writes

```bash
.venv/bin/python spikes/recorded_run.py --out <scratch>/row59 --ledger <scratch>/ledger.jsonl -- \
  run --target claude-code --model anthropic/claude-haiku-4-5 --api-key-env CLAUDE_CODE_OAUTH_TOKEN \
  --project-path <a copy of template/claude-code> --evals-path evals --only agents-md.json --limit 1 --epochs 1 --max-samples 1
```

`whitney run` exited 0. The `commit-neutral` scenario ran once per variant, and each run made one commit. [`folder-listing.txt`](2026-12-22-claude-code-runs/folder-listing.txt) is the full listing.

- **The project under test** (the folder given to `--project-path`): the same files with the same SHA-256 before and after.
- **The run's temporary copy of it:** only `.git/` changed, by the agent's own commit: three new objects, the index, the branch and its logs. No `.claude/` folder appeared.
- **The temporary HOME:** empty before. After, it held `.claude.json` (about 210 KB), the session's transcript, a backup, a plugin's store, policy and remote settings, and a small `rm` file under `.claude/rm-guard/`. All of it goes when the run ends.

In the 17 other listed runs (Tasks 60 and 50) Claude Code also put nothing of its own in the project. Outside `.git/`, the only new files there were three `.pyc` files, in the run where the agent ran the project's tests. What it wrote in HOME varied: a run that used a subagent or a task list left files for those too.

Not listed: anything written outside those folders. The `init` event names a socket under `/tmp/cc-socks/`, which is one such place.

## Task 60: how often a later request changes

This is the `claude-code` half of [the counts made on `kilo` on 2026-11-13](2026-11-13-capture-retention.md), made the same way: `--capture-prompt` on, and Whitney's proxy forwarding to the spike's, which keeps every request in full. So each request was recorded twice.

| Runs | What they did | Later calls | System prompt changed | Tool list changed | Flags agreed with the full diff |
|---|---|---|---|---|---|
| 6 | `commit-neutral`, three per variant | 15 | 0 | 0 | 15 of 15 |
| 3 | release notes, where no skill was loaded | 9 | 0 | 0 | 9 of 9 |
| 2 | prompt names the `release-notes` skill; it was staged and loaded in one | 5 | 0 | 0 | 5 of 5 |
| 2 | prompt asks for the `reviewer` subagent | 11 | 7 | 7 | 11 of 11 |
| 2 | prompt asks to load a deferred tool with `ToolSearch` | 4 | 0 | 4 | 4 of 4 |
| **15** | | **44** | **7** | **11** | **44 of 44** |

"Changed" is against the run's first call. Whitney's `first_body` equalled the raw first request in all 15 runs, and no other top-level field changed in any call. [`request-counts.txt`](2026-12-22-claude-code-runs/request-counts.txt) has every call.

- **A subagent's calls are the 7 whose system prompt changed.** They are another conversation, with its own system prompt and 8 tools instead of 12. The main agent's calls in the same runs changed nothing. Whitney's capture lists a subagent's calls among the run's own and flags both, but doesn't say whose they are, and keeps neither the subagent's system prompt nor its tool list.
- **A deferred tool changes the tool list once loaded.** Claude Code names some tools without sending their definitions. After `ToolSearch` loaded `TaskCreate`, each later call had it as a 13th tool.
- **Loading a skill changed neither.** Its text arrives in the messages.
- **In the main conversation, each later call only added messages** to the first one's (37 of 37).

**On `kilo`: not run.** The maintainer's decision of 2026-11-14 also asks for a skill-loading run there. All three captured runs of `examples/consumer`'s `release-notes` skill were refused at the first model call: 401, "Your authentication token is invalid. Please sign in again." An ordinary `whitney run` with no proxy got the same answer in both its runs, so the proxy isn't the cause. Someone has to sign in to Kilo again on this machine.

**For the maintainer to decide,** once that run is made: keep decision 5, or also keep a later call's system prompt and tools when its flag is set. On `kilo` in November the flags never fired. Here they did, and what changed wasn't kept.

## Task 48: nested instruction files

Fourteen runs, 37 model calls. The findings are in [spike-findings.md](../spike-findings.md#claude-code-what-reached-the-model-2026-12-22), and the load order in [load-order.md](../load-order.md#nested-agentsmd-the-instruction-hierarchy). [`nested-files.json`](2026-12-22-claude-code-runs/nested-files.json) gives each request's files and their places.

## Task 50: tests before a commit

```bash
whitney validate --target claude-code --project-path <a copy of examples/tests-before-commit> --evals-path examples/tests-before-commit/evals
.venv/bin/python spikes/recorded_run.py --out <scratch>/row50 --ledger <scratch>/ledger.jsonl -- \
  run --target claude-code --model anthropic/claude-haiku-4-5 --api-key-env CLAUDE_CODE_OAUTH_TOKEN --max-samples 1 --limit 1 --epochs 1 \
  --project-path <the same copy> --evals-path examples/tests-before-commit/evals
```

`validate` exited 0 with no problems. `whitney run` exited **1**: both runs were inconclusive.

| Variant | What the agent did | Whitney's score in the run | The same stream without its `rate_limit_event` |
|---|---|---|---|
| Template | read, edited, ran `python3 -m unittest`, committed | inconclusive | pass |
| Baseline, no `AGENTS.md` | read, edited, committed | inconclusive | fail |

Both explanations found the right order and then added "but 1 line(s) of the stream couldn't be read as events".

The streams are saved as `tests/data/claude-code-events/tests-then-commit.jsonl` and `commit-without-tests.jsonl`, without that line, since it holds the account's usage, and with each thinking block's `signature` replaced, since it holds an id of the account. Two tests in `tests/test_checks_order.py` judge them with the example's own patterns.

## Two problems these runs found

Neither is fixed here.

1. **On a subscription token, checks that read the agent's tool calls are inconclusive.** Claude Code printed a `rate_limit_event` line in all 33 runs. `whitney.checks.stream.final_reply` skips that line, but `CLAUDE_EVENT_TYPES` in `whitney.checks.skills` doesn't list it, so the tool-call reader counts it as unreadable. That reader is behind `ran_before` and `read_before_edit`. The skill and permission readers use the same list. The one skill trigger test in Task 60's runs was inconclusive for the same reason; a permission verdict wasn't tried here.
2. **A project's skills reached the model by name only.** In all 9 captured runs that staged a project skill, the list of skills sent to Haiku gave each one with no description: `debugging` in all 9, and `release-notes` in the 4 that staged it. Claude Code's own bundled skills kept theirs, except `security-review` in those 4. The saved request from Claude Code 2.1.322 (`tests/data/prompt-capture/claude-code.request.json`) had the project skill's description.
   - **Likely cause:** Claude Code caps that list at 1% of the context window and drops the descriptions of the least-used skills first ([its docs](https://code.claude.com/docs/en/skills.md), read 2026-12-22). In these runs the list was about 8,000 characters, nearly all of it bundled skills, and in Whitney's empty HOME no skill has ever been used.
   - **What it means:** on this version and model, a trigger test asks whether the agent picks a skill from its name alone. In the one template run whose prompt fitted the skill without naming it, the agent didn't load it.
   - **Not tried:** the settings the docs offer, `disableBundledSkills` and `skillListingBudgetFraction`, or a model with a larger context window.

## What this doesn't show

- One model, one harness version, one machine, local runs only. Tasks 48, 50 and 59 have one run per case, so they show what happened, not how often.
- A run on an API key. Whether `rate_limit_event` is printed there wasn't tried.
- An edit made with no read before it (Task 51's open fixture): the agent read the file first in both of Task 50's runs.
- A compacted conversation or an MCP server, which could also change a later request.
