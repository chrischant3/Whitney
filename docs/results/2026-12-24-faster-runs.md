# How much sooner `--max-samples auto` finishes

2026-12-24, Kilo 7.10.0 and Claude Code 2.1.358 on a Mac with 8 GB of memory and 8 cores. No model was called and nothing was spent.

**Question.** Can Whitney finish an evaluation sooner without costing more or changing the results?

**Answer.** Yes. Most of a run is waiting for the model, and Whitney made only two runs at once, one eval file and variant after another. `--max-samples auto` runs them all together. Replayed, the saved evaluations finished 1.9 times as fast with room for 4 runs at once and 2.2 times with room for 8, for fewer prompt-cache copies than before.

## Where the time goes

From the saved logs on this machine: 420 local Kilo runs and 437 of Claude Code.

| | Kilo | Claude Code |
|---|---|---|
| An agent run, median | 15.6 s | 16.6 s |
| Of all the runs' time, spent in tools | 8% | not measured |
| Whitney's own work before and after each run, on average | 0.5 s | 0.5 s |

At `--max-samples 2`, evaluations of 8 runs or more kept both places busy for 85% to 98% of the time. So the runs themselves leave little to save, and only making more of them at once can help much.

## Why not just raise the number?

Runs at the same time each have a folder of their own, and its name is near the start of the prompt ([prompt caching](../prompt-caching.md#what-whitney-does)). A provider that caches prompts charges for a copy of the prompt, about 22,500 tokens for Kilo, for each. A schedule can be quicker and dearer.

## Saved evaluations, replayed

The 23 saved evaluations of more than one task and more than a minute (16 on `kilo` and 7 on `claude-code`, 843 runs), with the times their runs really took ([durations.csv](2026-12-24-faster-runs/durations.csv)). The rows for `auto` drive `whitney.pace` itself on a clock that jumps to the next event, and the others work out Inspect's order. A copy is counted the first time a prompt is used in a folder, and again if that folder has then not been used for more than five minutes, which is how long Anthropic keeps one.

| Schedule | Total time | Times as fast | Prompt copies |
|---|---|---|---|
| `--max-samples 2` | 16,956 s | 1 | 136 |
| `auto`, room for 2 | 15,964 s | 1.1 | 83 |
| `auto`, room for 3 | 11,331 s | 1.5 | 107 |
| `auto`, room for 4 | 9,097 s | 1.9 | 114 |
| `auto`, room for 6 | 7,891 s | 2.1 | 121 |
| `auto`, room for 8 | 7,621 s | 2.2 | 121 |
| `--max-samples 8` | 8,508 s | 2.0 | 376 |
| Every task at once, 8 runs in all, any folder | 5,403 s | 3.1 | 367 |

- **It was never dearer.** None of the 23 paid for more copies than with `--max-samples 2`, at any of those five sizes. Nor did any of 1,000 made-up evaluations, of 1 to 16 prompts and 1 to 20 runs a task, with run times drawn from the same logs, at room for 2, 3, 4 and 8. 14 of those 4,000 comparisons were slower. So were two of the 23, with room for 2, by 1 s and 16 s.
- **What decides the gain is how the runs are spread.** The largest evaluation, 195 runs of seven prompts, finishes 3.4 times as fast with room for 8. One with two variants can be at most about twice as fast, because it may use four folders.
- **A prompt under way goes before a new one.** The first version started each prompt as soon as it could. With room for 2 and twelve prompts of nine runs each it went round them all, let each copy lapse, and paid for 108 copies where `--max-samples 2` pays for 24. A review found that. It now pays for 13.
- **What didn't help.** Starting the longest scenarios first, with perfect knowledge of how long each takes, gained under 3% at best. Counting a `template` run as longer than a `baseline` one gave less, or no more.

## With real Kilo

The first 3 or 5 scenarios of a saved evaluation of a skill, in `baseline`, `template` and a trigger control, once each: real Whitney, real Kilo, and a stand-in that answers after three seconds with what Claude Sonnet 5.5 said at that step. It prices each request by Anthropic's caching rules, as [the caching results](2026-12-24-shared-prompt-cache.md#method) do. `auto` was held to 4 runs at once. One comparison is one run of each.

| Comparison | `--max-samples 2` | `auto` | Times as fast | Price, 2 and `auto` | Prompt copies | Verdicts |
|---|---|---|---|---|---|---|
| 13 runs, as it is now | 233 s | 118 s | 1.97 | $0.659, $0.663 | 4 and 4 | same |
| 13 runs, before the reviews | 232 s | 119 s | 1.95 | $0.720, $0.720 | 4 and 4 | same |
| 13 runs, before a fix | 194 s | 181 s | 1.07 | $0.720, $0.716 | 4 and 4 | same |
| 9 runs, before a fix | 180 s | 115 s | 1.57 | $0.611, $0.609 | 4 and 4 | same |

No run errored or timed out. The first two comparisons showed a fault. A prompt with 8 runs got three folders and one with 5 runs got one, when two each is quicker. That is fixed. The replay hadn't shown it, because no saved evaluation has that mix.

`--max-samples 2` took from 194 s to 233 s for the same 13 runs, so a single comparison can be out by a fifth or so. The price differed by up to 0.6% either way, though the copies were the same. What was printed is in [real-harnesses.txt](2026-12-24-faster-runs/real-harnesses.txt), with the memory and start-up figures below.

## Room on the machine

Runs of real Kilo and real Claude Code that wait four seconds for their one reply, with every process they started added up by `ps`:

| | Memory for each, one at a time | Memory for each, four at once | Processor time for each |
|---|---|---|---|
| Kilo | 936 MB | 420 MB | 7 to 10 s |
| Claude Code | 153 MB | 147 MB | under 1 s |

`ps` counts shared memory again for every process that uses it, and macOS takes memory back from a process when others need it, so these are rough. `auto` allows 450 MB for each run, from the memory free as the evaluation starts, at most one run for each core and at most 8. It always allows 2.

- **Kilo starts more slowly beside others.** Its first request came after 3.7 s alone and 9.7 s with four started together.
- **More at once didn't slow Claude Code.** The same evaluation in two saved logs, with 4 and with 6 runs at once, took the same time for each turn: across 65 scenarios, the median ratio was 1.00. None of the 195 runs with 6 at once timed out, and none of 249 recorded a rate limit.

## Does it change the results?

- **What the agent is given is the same:** its folder, HOME, temporary folder, prompt and time limit are made as before.
- **The verdicts were the same** in every comparison with real Kilo above, and `tests/test_auto_samples.py` checks that the whole report is the same for both.
- **`baseline` and `template` now run side by side.** A slow hour at the provider affects both, where before it could fall on one. An agent that looks in the folders beside its own can also find the other variant's rules there. In 210 saved Whitney runs, no shell command listed those folders.

## What this doesn't show

- A bill, or real answers. The stand-in for the model repeats recorded ones.
- **One case where it can cost a copy or two more.** Two eval files with the same project count as one prompt. If their own `harness_permissions` turn off different tools, the harness leaves those out and the prompts differ. Worked out for two such files of 9 runs each, beside two prompts of 2 runs: 10 copies, against 8.
- More than 4 real Kilo runs at once, or 6 of Claude Code. Room for 8 is from the replay.
- A provider's own rate limits, which more runs at once reach sooner.

## What was chosen, and why

Proposed by the agent that wrote this (Claude), for the maintainer to confirm:

- **The default stays 2.** `auto` is new, and over a dozen existing tests expect one task at a time.
- **`auto` is refused with `--execution docker`.** Whitney can't tell what Docker has room for, and Inspect runs only as many `docker` commands at once as the machine has cores.
- **Runs of different variants may overlap.** Keeping them apart would leave a two-variant evaluation no quicker than before. The README says what an agent could read, and a number for `--max-samples` avoids it.
- **2 to 8 runs, and 450 MB for each.** Two is what every machine allowed already. The memory is the measured figure above, rounded up. Eight is a guess at what a laptop and a provider's rate limit will take: no more than 4 of Kilo and 6 of Claude Code have been tried here.
