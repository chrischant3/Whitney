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

Claude Code 2.1.352 ran in local execution. One scenario ran once in each variant, to keep the run small, since every run counts against the plan's usage limits. The logs were kept in a scratch folder and are not committed. What they show is in [`2026-12-20-claude-code-subscription-token/evidence.txt`](2026-12-20-claude-code-subscription-token/evidence.txt). The script beside it wrote that file from the logs and never prints the token.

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

`none` means Claude Code was given no API key. On a key it says where the key came from, as in the 2026-11-15 watch-live streams (`docs/results/2026-11-15-watch-live/*/stream.jsonl`), where it says `ANTHROPIC_API_KEY`.

`none` alone doesn't show which login Claude Code used. On macOS, Claude Code can also find a `claude login` credential in the Keychain, which the run's empty temporary home doesn't hide. So a control run followed: the same command with `CLAUDE_CODE_OAUTH_TOKEN` set in the shell to a made-up value, `sk-ant-oat01-not-a-real-token-negative-control`. An exported variable wins over `.env`, which Inspect loads without overriding. Both variants failed at once, with no model work and no plan usage:

- Claude Code's last message: "Failed to authenticate. API Error: 401 OAuth access token is…".
- Whitney's score: "authentication failed: the model provider refused the harness's key (401), so the agent couldn't do its work; check the key".
- `whitney run` exited 1, both runs inconclusive.

With a bad token the call failed rather than going through on some other login, so Claude Code used the environment variable ahead of any Keychain login. So the first run's model calls succeeded on `CLAUDE_CODE_OAUTH_TOKEN`. That holds even though `ANTHROPIC_API_KEY` was set in the `.env` that `whitney run` loaded, because Whitney passes Claude Code the named variable and leaves the key out (`src/whitney/claude_code.py`; `tests/test_claude_code.py::test_a_subscription_token_reaches_claude_code_as_its_own_variable_and_no_api_key`).

## The token is in nothing that was stored

`evidence.py` read the token's value from `.env` and counted how often it appears, without printing it, in every file the run wrote: both Inspect logs (read with `inspect_ai.log.read_eval_log` and searched as JSON), the Markdown report, and `whitney run`'s stdout and stderr. It found it **0 times**, in both the run and the control (`evidence.txt`). The evidence files themselves were checked the same way: neither holds the token, nor its first 16 characters.

## What this covers of #130

- A local `claude-code` run starts Claude Code on the token, with no API key reaching it: shown above (`apiKeySource: none`).
- The token's value is nowhere in the stored run, the eval log or the report: shown above. The unit tests cover the agent printing it in its shell (`tests/test_claude_code.py`).
- The rest is covered by unit tests: exit 2 when the variable isn't set (`tests/test_cli.py::test_a_subscription_token_that_is_not_set_exits_2`), the token redacted when the agent prints it (`tests/test_claude_code.py::test_a_subscription_token_the_agent_prints_is_redacted_from_what_the_eval_stores`), and Docker refusing a token (`tests/test_claude_code.py::test_docker_mode_refuses_a_subscription_token`, `tests/test_cli.py::test_docker_mode_with_a_subscription_token_exits_2_saying_it_needs_an_api_key`).
