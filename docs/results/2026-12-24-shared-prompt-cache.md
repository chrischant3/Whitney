# What prompt caching does to the cost of a run

2026-12-24, Kilo 7.10.0 and Claude Code 2.1.358 on macOS. No model was called and nothing was spent: both harnesses talked to a stand-in on `127.0.0.1`.

**Question.** `whitney run --estimate` gave $19.53 for 63 agent runs, from earlier runs that averaged $0.310. Why is a run so dear, and what can Whitney do about it?

**Answer.** Most of the bill is the harness's own tools and system prompt (about 22,500 tokens), paid for in full again and again. There are two causes:

1. Every run gave the harness a HOME and project folder with a random name. Both harnesses write those paths near the start of the prompt, so no run could reuse what the run before had cached.
2. Some routes cache badly or not at all, so later steps of a run pay in full too. This one is outside Whitney, and on a route that never caches it is the larger.

## Method

A saved evaluation of a skill (Claude Sonnet 5.5, 2026-12-22, 29 runs, $5.11) was replayed: real Whitney at `6b9095a`, real Kilo, and a stand-in that answered each step with what the model had said and called at that step. A tool call was replaced by one printing its recorded output, so no recorded command ran again. The replay was stopped after 20 finished runs (10 `baseline`, 10 `template`; 91 requests) because the machine was short of memory.

Each captured request was then priced by Anthropic's caching rules: the longest prefix that matches an earlier request at a cache mark, looking back at most 20 blocks, with a five-minute life. Tokens were scaled from characters by the first prompts' recorded token counts. Prices per million tokens: $2 input, $2.50 cache write, $0.10 cache read, $10 output. "Loses the marks" prices the same requests with the marks Kilo puts on whole messages removed, leaving those on the text inside one.

"With the fix" is the same 91 requests with only the folders renamed as `SteadyFolder` names them, given which runs overlapped.

## Results

| Route | Main | With the fix |
|---|---|---|
| Caches prompts | $2.06, $0.103 a run | $1.19, $0.059 a run |
| Loses the marks | $5.72, $0.286 a run | $5.61, $0.281 a run |

The same 20 runs really cost $3.65, or $0.182 a run, when they were first made on 2026-12-22 (their logs say Whitney 0.2.0). That is between the two rows: the route they took cached some requests and missed others.

The first request of a run was read from the cache in 0 of 20 runs on main and 16 of 20 with the fix. The other 4 are the first two of each variant. [requests.csv](2026-12-24-shared-prompt-cache/requests.csv) has every request's tokens, from which the totals can be added up.

Checks on that:

- **The renaming is what the code does.** Five more runs were replayed one at a time through Whitney with the fix: two `baseline`, two `template` and a trigger control. Both `template` runs sent byte-identical tools and system prompts, 66,446 characters. So did the `baseline` runs and the control, 65,285 characters. After that replay HOME moved into the run's own folder, and the folder gained the check for commands left running, so six runs were replayed again with the finished code. All six used `work-1`. The two `template` runs sent the same start of the prompt, and so did the two `baseline` runs and the two trigger controls.
- **Claude Code has the same fault and the same cure.** On main, two runs' first requests differed from character 63,104 of 89,959, at the memory folder's path under HOME. With the fix the two were identical to the end.
- **Real bills agree about the size.** In runs of 2026-11-02 against the Anthropic API, 11 that happened to read the first prompt from the cache averaged $0.027, and 25 of the same evaluation that didn't, $0.122. Their first prompts were about 40,000 tokens, so the rules predict a saving of $0.096 a run, and the bills show $0.095.
- **The warning.** On 91 saved Kilo logs (653 runs, [shares.csv](2026-12-24-shared-prompt-cache/shares.csv)), the 71 logs of routes that work gave 80.9% to 100% of what was sent again, and none was warned about. The lowest two are DeepSeek V4 Flash. The other 20 are Sonnet 5.5 through the Kilo Gateway as an `@ai-sdk/openai-compatible` provider: from 0% to 100%, and 15 were warned about. The 5 that weren't hold one run each. Why that route misses is not known. The 17 logs through Kilo's own `kilo` provider gave 99.6% or more.

What Kilo 7.10.0 sends for a Claude model of a provider you add yourself, on the second request of a run:

| `npm` | Cache marks |
|---|---|
| `@ai-sdk/openai-compatible` | on the system message, the assistant's tool call and the tool's message, none on the text inside one |
| `@openrouter/ai-sdk-provider` | on the system prompt's text, and on the tool's message |
| `@ai-sdk/anthropic` | on the system prompt's text, the tool call and the tool's result, as blocks |

## Does it change the results?

Three AI agents (Claude), started by the session that wrote the change, each tried to show that it does, and a fourth tried to refute them. No model was run to compare scores: the runs below test Whitney's scoring and what the model is sent.

- **Verdicts.** Both shipped eval files were run through `main` and through this change, with a stand-in for Kilo that ran real commands: 68 runs on each side, and no verdict or explanation differed. That was repeated with the finished code.
- **What the model sees.** With the folder names made the same, the first requests on `main` and with the change differ only in the time Kilo writes in each message. `baseline` and `template` now differ by less than before, because their random folder names are gone.
- **Repeated answers.** No two whole requests were the same, in 91 on `main` and 26 with the change, because of that time. So a proxy that stores answers by exact match has none to repeat for Kilo. Claude Code's first requests are the same between runs, apart from an id, but it talks only to Anthropic's API unless an administrator has set a gateway. In 179 saved logs (1,311 runs, 250 of them with no tool call to compare) no two runs held the same tool call id, so none shows a repeated answer.

## Keeping runs apart

Those agents found that a name used twice lets one run reach the next in three ways. Each has a test in `tests/test_steady_folders.py` that failed before its fix, with a stand-in for each harness:

| What crossed over | On `main` | Fix |
|---|---|---|
| A command left running wrote into the next run's project and HOME | No | Whitney doesn't reuse the folder's number while a process uses it |
| Jest 30.5.2 ran the test that had failed in an earlier run first, from a file it keeps in the temporary folder under the project's path | No | A temporary folder for each run |
| Claude Code's folder for what background commands print held earlier runs' output | One level further up | The same folder, through `CLAUDE_CODE_TMPDIR` |

The same with the real tools, through Whitney's own runners:

| Run after run, at the same path | Shared temporary folder | One for each run |
|---|---|---|
| Jest 30.5.2, second run: order of tests a, b and c, where c fails | c, a, b | a, b, c |
| Jest 30.5.2, third run: `--onlyFailures` | runs c | "No failed test found" |
| Claude Code 2.1.358, second run, after a background command in each: sessions in the folder it is told about | its own and 4 earlier ones | its own |

With a folder for each run, both harnesses still sent the same start of the prompt in every run of a variant, so the saving is kept: Kilo in the six runs above, and Claude Code in two.

macOS allows 104 bytes for the path of a socket, and tools make theirs in HOME and the temporary folder. The reviews found that the first versions of both had paths too long for some, so they were shortened. Through Whitney's runners on both targets, with macOS's own temporary folder:

| | `main` | First version | Now |
|---|---|---|---|
| Rails' Spring 4.7.0, its server's socket in `TMPDIR` | opens, 92 bytes | fails, 111 bytes | opens, 101 bytes |
| `gpg --quick-gen-key`, with sockets in HOME | works, HOME of 72 and 74 characters | fails, 80 and 82 | works, 72 and 74 |

Kilo also tells every agent to do its temporary work in `$TMPDIR/kilo`, which all runs shared on `main`. They no longer do. [prompt-caching.md](../prompt-caching.md#keeping-runs-apart) says what is still shared.

## What this doesn't show

- That the route behind the $0.310 loses the marks. The figure fits one that never caches (the `template` runs come to $0.379 and the `baseline` runs to $0.193), but its logs weren't looked at.
- A bill. The prices are worked out from the rules, not charged. Real caching is best effort, and two runs that start together can't share what neither has written yet.
- That a particular proxy keeps the marks with either of the other two packages.
