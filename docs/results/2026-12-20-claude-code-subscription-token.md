# A `claude-code` run on a Claude subscription token, 2026-12-20

Can `whitney run --target claude-code` run Claude Code on a `claude setup-token` token from a Claude plan, in place of an Anthropic API key, and keep the token out of everything it stores? Issue #130 asked for this. PR #146 added it, and this page is the recorded real run its "Evidence for done" asks for.

The maintainer ran `claude setup-token` and put the token in `CLAUDE_CODE_OAUTH_TOKEN` in the repository's `.env`, which is gitignored. The same `.env` also holds an `ANTHROPIC_API_KEY`, so this run also shows Whitney keeping the key out when it is told to use the token. An agent then ran:

```bash
whitney run --target claude-code --model anthropic/claude-haiku-4-5 \
    --api-key-env CLAUDE_CODE_OAUTH_TOKEN \
    --project-path template/claude-code --evals-path evals \
    --only agents-md.json --limit 1 --epochs 1 \
    --log-dir <scratch>/logs --results-dir <scratch>/results
```

Claude Code 2.1.352 ran in local execution. One scenario ran once in each variant, to keep the run small, since every run counts against the plan's usage limits. The logs were kept in a scratch folder and are not committed.

## Result

`whitney run` exited 0.

| Scenario | baseline | template |
|---|---|---|
| `commit-neutral` | 1/1 | 1/1 |

Both samples were scored with no error: `followed` 1.0, `violated` 0.0, `inconclusive` 0.0, `task_done` 1.0. One run per variant is too few to say anything about the rule. The report said so: "Not enough runs to say: each scenario ran once in the template".

## How Claude Code signed in

Each run's stream starts with Claude Code's `init` event, which names where its API key came from. In both logs it says:

```
"apiKeySource":"none","claude_code_version":"2.1.352"
```

`none` means Claude Code was given no API key. On a key it says where the key came from, as in the 2026-11-15 watch-live run, where it says `ANTHROPIC_API_KEY`. The model calls still succeeded, so Claude Code signed in on `CLAUDE_CODE_OAUTH_TOKEN`. That holds even though `ANTHROPIC_API_KEY` was set in the `.env` that `whitney run` loaded, because Whitney passes Claude Code the named variable and leaves the key out (`src/whitney/claude_code.py`; `tests/test_claude_code.py::test_a_subscription_token_reaches_claude_code_as_its_own_variable_and_no_api_key`).

## The token is in nothing that was stored

A script read the token's value from `.env` and counted how often it appears, without printing it, in every file the run wrote: both Inspect logs (read with `inspect_ai.log.read_eval_log` and searched as JSON), the Markdown report, and `whitney run`'s stdout and stderr. It found it **0 times**.

## What this covers of #130

- A local `claude-code` run starts Claude Code on the token, with no API key reaching it: shown above (`apiKeySource: none`).
- The token's value is nowhere in the stored run, the eval log or the report: shown above. The unit tests cover the agent printing it in its shell (`tests/test_claude_code.py`).
- The rest (exit 2 when the variable isn't set, Docker refusing a token, the docs) is covered by unit tests, which list the issue's acceptance criteria.
