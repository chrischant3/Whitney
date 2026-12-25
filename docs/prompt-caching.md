# Prompt caching: the biggest part of what a run costs

An agent run sends the whole conversation again with every step: the harness's tools and system prompt (about 23,000 tokens for Kilo), then everything said so far. A provider that has just seen the same start of a prompt can reuse it for a small part of the price. On Claude Sonnet 5.5 a token read from the cache costs $0.10 per million, and one that isn't costs $2 to $2.50.

So the same evaluation can cost several times as much on a route that doesn't cache. These are 20 runs of a real evaluation, replayed for free. The prices are worked out from their token counts, not billed ([how it was measured](results/2026-12-24-shared-prompt-cache.md)):

| Route | Whitney 0.3.0 | 0.4.0 |
|---|---|---|
| Caches prompts | $0.103 a run | $0.059 a run |
| Loses Kilo's cache marks on the way | $0.286 a run | $0.281 a run |

The same runs really cost $0.182 each when they were made on 22 December, before 0.3.0 was released, through a route that caches some requests and misses others.

## Does it change the results?

**A prompt cache doesn't.** It saves the provider from reading the same start of a prompt again, and the model still writes a new answer for every run. [Anthropic](https://platform.claude.com/docs/en/build-with-claude/prompt-caching) says "the response you receive is identical to what you would get if prompt caching were not used", and [OpenAI](https://developers.openai.com/api/docs/guides/prompt-caching) that "the model generates a new response using the cached prefix". Other vendors weren't checked. Whitney's own part in this changes only the names of the temporary folders in the prompt. Its scoring gave the same verdicts before and after on both shipped evals, run with a scripted stand-in for Kilo. No model was run to compare ([results](results/2026-12-24-shared-prompt-cache.md#does-it-change-the-results)).

**A cache of whole answers does.** Turn it off for evaluations. Several proxies can store an answer and give it again to a request that is the same, or only similar: LiteLLM, Bifrost, Portkey and OpenRouter call it caching, response caching, simple caching or semantic caching. Your epochs could then be copies of one answer, and a `baseline` run could be given a `template` run's. Nothing in Whitney's report would show it. This was so before Whitney shared the prompt cache, and it goes for Docker runs too.

## Is your route caching?

`whitney report` answers for logs you already have, without calling a model:

```bash
whitney report logs
```

The report's Cost section says what share of the prompt tokens the runs sent again came from the provider's prompt cache. Read it like this:

| Share | What it means |
|---|---|
| 75% or more, over several runs | The route caches. In 91 saved logs, the routes that worked gave from about 81% (DeepSeek V4 Flash) to 100%. A log with one run can show this on a route that misses some requests. |
| Near 0% | The cache marks are probably lost on the way. See below. A proxy that caches but doesn't pass on the counts looks the same; the provider's bill tells them apart. |
| In between | The marks arrive, but some requests miss the cache. Why isn't known, and the steps below may not help. |
| No share given | No run had a second step, so there was nothing to measure. |

Under 75%, the report and `whitney run --estimate` both link here. The share comes from Kilo's own token counts, so it is only for the `kilo` target, and it covers every run in the logs: after you change a route, use a new `--log-dir`.

## If the share is near 0%

Kilo marks where a Claude prompt can be cached, and with some provider packages a proxy between Kilo and the model can lose the mark. GPT models need none.

With `"npm": "@ai-sdk/openai-compatible"`, the package for [a company proxy](../README.md#a-company-proxy-with-its-own-models), Kilo 7.10.0 puts the mark on the message. Some proxies keep it only on the text inside the message. Bifrost dropped it until [a fix merged on 5 November 2026](https://github.com/maximhq/bifrost/pull/9654), which v2.5.0 has. In order of preference:

1. **Update the proxy**, if it is yours to update.
2. **Use the proxy's Anthropic address, if it has one.** Set `"npm": "@ai-sdk/anthropic"` and the `baseURL` that goes with it (Bifrost's ends in `/anthropic/v1`). Every mark is then where Anthropic documents it.
3. **Keep the address and change the package** to `"npm": "@openrouter/ai-sdk-provider"`. The mark on the system prompt, which covers the tools too, then goes on the text. It asks for token counts in OpenRouter's way, so check that the run still records a cost.

Try a change with a few small runs in a log folder of their own, and look for the share in the report's Cost section. One run isn't enough: on the route that misses some requests, single runs gave anything from 0% to 100%.

```bash
whitney run ... --only <one eval file> --limit 1 --epochs 3 --log-dir logs/caching-check
```

What Kilo sends with each package was checked against a stand-in, not against a real proxy. Changing the package can also change other settings Kilo sends, so don't compare results from before the change with results from after it.

## What Whitney does

A cached prompt is reused only up to its first changed character. Kilo and Claude Code both write the paths of HOME and of the project near the start of the prompt, so Whitney gives each local run's temporary folder a name that repeats, `work-1`, and puts the project and the run's HOME in it. The folder is still made new and empty for every run and deleted after it. Runs at the same time get a number each, and each number pays once for its own copy of the prompt, so a higher `--max-samples` costs slightly more. `--max-samples auto` is the exception. It gives each prompt numbers of its own, and pays for no more copies in all than two runs at once would, [with one rare exception](results/2026-12-24-faster-runs.md#what-this-doesnt-show). Anthropic keeps a cached prompt for five minutes from its last use, and OpenAI keeps one for at least 30 with its newer models.

## Keeping runs apart

A path that repeats must not let one run reach the next, so Whitney does two things:

- **A temporary folder for each run.** `TMPDIR` points at a folder beside the project, deleted with it. Tools such as Jest keep results in the temporary folder under the project's path, so with a shared one a run could see which tests failed in an earlier run. Claude Code's session files go there too. Its path is 9 characters longer than your own temporary folder's, and macOS allows a socket's path only 104. If a tool says in a run that its socket's path is too long, start Whitney with `TMPDIR=/tmp`.
- **No number is reused while a process on this machine still uses its folder.** An agent can leave a command running, such as a server in the background. When a run ends, Whitney looks for a process that works in the run's folder, or was started with it in its arguments or environment. If it finds one, it doesn't give that number out again until the system clears its temporary folder (after about three days on macOS), and the next run pays for its own copy of the prompt.

What that doesn't cover:

- A command left running that has moved to another folder and works out the old path for itself. On macOS that includes a shell command that moved and still writes to `$HOME` or `$TMPDIR`, because macOS hides the environment of its own programs, such as `/bin/sh`.
- Runs at the same time, which can read each other's folders if an agent looks for them. With `--max-samples auto` the run beside a `baseline` one may be a `template` one, whose folder holds the rules.
- Work handed to something that was running already, such as a cron job, or a Docker container with the project mounted that restarts later.
- Anything kept outside HOME and `TMPDIR` under the project's path, because the next run's project is at the same path. After `npm link` or `pip install -e .` into a Node or Python that all runs share, for example, a later run could load its own project without installing it. Before, a run's path was never used again.
- Files an agent puts in a shared place by name, such as `/tmp/notes`, and tools it installs with your version manager. This is the same as before.

For full isolation use `--execution docker`.
