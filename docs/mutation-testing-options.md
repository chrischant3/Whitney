# Mutation testing: why it was slow, and the options

Investigated 2026-11-09 on branch `claude/beautiful-albattani-5f1pgq`. Ask: mutation testing takes too long and uses too much CPU and memory; look for new options.

## How this was measured

A from-scratch `mutmut run` (what `check.py full` does) on a 4-core, 15 GB Linux cloud machine, Python 3.13, mutmut 3.8.1, every extra installed, with free memory sampled every 5 seconds. It ran as an unprivileged user, because as root `test_a_folder_the_snapshot_cant_list_in_full_is_incomplete` can read a `chmod 000` folder and fails. One test, `test_report.py::test_records_from_a_real_inspect_log`, was deselected for these runs only: Inspect's `mockllm` downloads a tiktoken file from a host this machine's network blocks. Neither affects the comparison, since both runs had the same setup. Nothing here was measured on a Mac.

## What was wrong

Most of the cost was not the tests. It was 26 mutants out of 6,874 (0.4%) that turn a loop in a parser into one that never ends, such as `i += 1` becoming `i += 2` in `static_checks._drop_comments`, `_drop_trailing_commas` and `_string_end`, `scoring._unquote`, `evidence._is_regular` and `project_files._instruction_matches`. Each one appends to a list until something stops it.

mutmut's only stop is its own wall-clock limit, (the covering tests' recorded time + 1) × 15. The parser is reached by 364 tests, so that limit was 213 seconds per mutant. Those 26 mutants took 57% of all mutant time (66 of 114 minutes summed across the workers). While they ran, their lists grew to 5 to 7 GB each, and with four workers the machine's memory peaked at 14.6 GB of 15. The kernel's out-of-memory killer took 14 of them. mutmut records a SIGKILL as a segfault, which the score leaves out, so those mutants silently dropped out of the project score.

That likely explains the memory complaint on the Mac too, though it is unmeasured there: macOS has no cgroup OOM killer, so the same mutants would push the machine into swap and memory compression until mutmut's 213-second limit, and show up as timeouts rather than segfaults.

Normal mutants never needed that much room. Across every mutant that was killed or survived, the longest took 4.8 times its tests' recorded time plus one second, and 99.9% took under 2.3 times.

## What changed

`[tool.mutmut] pytest_add_cli_args = ["--timeout=30"]`, with `pytest-timeout==2.4.0` added to the `dev` extra and the lock. Only mutmut's own pytest runs get it; a plain `pytest` or `check.py task` run has no per-test timeout. A looping mutant now fails the test it hangs after 30 seconds, which mutmut counts as killed. `tests/test_check.py::test_a_mutant_that_loops_forever_fails_its_test_in_seconds_not_minutes` holds the setting in place.

| From-scratch `mutmut run`, 4 cores | Before | After |
|---|---|---|
| Wall time | 31.4 min | 16.0 min |
| Mutant time, summed over workers | 114.3 min | 55.1 min |
| Peak memory used (whole machine) | 14.6 GB | 7.3 GB |
| Mean memory used | 5.1 GB | 2.1 GB |
| Longest mutant | 217 s | 40 s |
| Killed by the OOM killer (recorded as segfault) | 14 | 0 |
| Timeouts | 17 | 2 |
| Survivors | 32 | 32, the same ones |

Every changed verdict is a timeout or an OOM kill that became a kill, plus one kill that became a timeout; both count as caught. The project score rises slightly, because the 14 mutants that were left out as segfaults are now counted as caught.

The risk is a sound test that runs past 30 seconds on a slow or loaded machine: pytest-timeout would fail it, and mutmut would call a mutant killed that wasn't. The slowest test takes about 6.5 seconds alone, and the slowest that mutmut ever runs against a mutant about 3.5 seconds, so 30 seconds leaves a wide margin. A test that timed out with no mutant at all would also fail mutmut's clean run, which stops the whole run.

Regenerating the lock also added the hashed entries for `pyyaml-ft` and `zipfile-zstd` (Python before 3.14) that it was missing. Without them `pip install --require-hashes -r requirements.lock` stops on Python 3.13.

## Other options, and what I recommend

**Lower the per-test timeout to 10 or 15 seconds.** The looping mutants still cost 30 seconds each: 31 mutants over 25 seconds make up 16 of the remaining 55 summed minutes. At 10 seconds that saves about 3 minutes of wall time on 4 cores. I didn't do it because the margin over the slowest tests shrinks to about three times, and on the Mac `full` runs at background priority on the efficiency cores. Worth doing once someone has timed the slowest tests under those conditions.

**Reuse results across full runs (plan Phase 5, decision 2, step 1).** Checked on 2026-12-25 (#161), and not worth building. A verdict is safe to reuse only if nothing that could change it has changed: the function, the tests that reach it, and the functions those tests reach. Between the full runs of 24 and 25 December that was true of 4.0% of the mutants, and 0.6% of the time. What was written here before: still the biggest remaining lever for the everyday case, since most full runs follow small diffs. mutmut 3.8.1 still has the stale test map that made `full` delete `mutmut-stats.json`: an incremental run re-collects stats only for new tests, and editing a test doesn't invalidate cached results (mutmut issue #626, open since 2026-11-04). There is no mutmut release after 3.8.1, so this has to be built in `check.py` as planned.

**Faster tests (step 2).** After the fix, the worst case is dominated by a few end-to-end tests that reach many functions. `test_evidence.py::test_a_fake_agent_that_prints_its_key_and_writes_it_to_a_file_leaves_no_trace_in_the_log` alone is 27% of the worst case, `test_safe_staging.py::test_the_project_is_unchanged_after_a_run` 8%, and the `test_tasks.py::test_the_wrappers_give_todays_score_answers_on_the_same_runs` cases about 26% between them. The plan's profiling (3.6 of 5.5 seconds spent waiting on child processes) still applies.

**Run `full` in CI, sharded.** When this was written, CI ran only the floor guard, so nothing but a developer's machine ran the whole mutation suite; CI now runs `full` weekly ([Next steps](#next-steps)), in eight shards since #161 ([below](#the-full-run-split-into-eight-161)). A GitHub Actions matrix that runs `mutmut run "whitney.<module>*"` per group of modules, then merges the `.meta` files, would take it off the laptop entirely. It costs Actions minutes, and any shard needs the full stats run first, so four shards won't be four times faster.

**`--max-children`.** Peak memory is now 7.3 GB with four workers here. If the Mac still struggles, `check.py` could pass a lower `--max-children` (a command-line flag only, not a config key). Wall time grows in proportion.

**Not worth it here:**

- `mutate_only_covered_lines`: there were no "no tests" mutants, so it would remove nothing.
- `type_check_command`: needs mypy or pyrefly, and the project has no type checker on purpose (CONSTRAINTS.md, "Not covered").
- `process_isolation = "forkserver"`: added in 3.8.0 for fork-unsafe libraries such as gevent. It doesn't claim to be faster or lighter, and nothing here is fork-unsafe.
- `timeout_multiplier`: with the per-test timeout, mutmut's own limit matters only for a hang outside a test, so lowering it buys little.
- Sampling a share of mutants: it changes what the project ratchet means and would need its own decision. Not for the gate.

**Other tools.** None beats mutmut for this suite.

- pytest-gremlins 1.13 (alpha) runs every mutant in a new subprocess since 1.10.1, so each would pay Inspect's import again.
- cosmic-ray 8.8 has no per-mutant test selection: it runs the whole test command for every mutant, which is hours here.
- irradiate 0.4 (alpha, Rust core) is the only one with something mutmut lacks: memory-based worker recycling, `--diff` and sampling. Worth a spike only if mutmut stalls.

## Next steps

Decided 2026-11-09 (Christopher): use GitHub's hosted runners, which are free for this public repository. Every pull request runs `check.py task`, mutating only the touched functions (`.github/workflows/checks.yml`), and `check.py full` runs from scratch weekly and on demand (`.github/workflows/mutation-full.yml`). `check.py` gained `--max-children` for running `full` on a laptop.

Decided 2026-12-18 (Christopher, #151): mutation testing runs only in CI. Local runs use `check.py task --skip-mutation`; the pull request's `Checks` run, a required status check, judges the touched functions and the project score, and a shortfall is fixed before the pull request leaves draft. Why: with several agents working at once, local mutmut runs pushed the Mac's load past 60 and the journey tests timed out. Considered and rejected: running the checks on the self-hosted Hetzner runner box. It has 2 vCPU already shared by three runners, fewer than GitHub's 4 for a public repository, and a self-hosted runner would run code from forks' pull requests.

Decided 2026-12-19 (Christopher, #161): the pull request's mutation run is sharded. `Checks` runs the tests in one job and the mutants of `check.py task` in four, side by side; a final `check.py task` job merges the shards' `.meta` results and judges them. Measured first (#162): a pull request that touched no function spent 620 s of its 14 minutes rerunning the 109 cached survivors. Those survivors, all equivalent mutants, are also to be left out of the rerun by a committed list (the next pull request under #161).

1. Merge the workflows, run "Mutation (full)" once by hand on main, and re-baseline the ratchet from that run in its own commit.
2. Make `Checks / check.py task` a required status check in the branch ruleset.
3. Then step 1 (result reuse) as already planned, and decide on a shorter per-test timeout. (Result reuse was dropped on 2026-12-25: see [Other options](#other-options-and-what-i-recommend).)

## A pull request's run, 2026-12-25 (#161)

Ask: the mutation shards of a pull request's `Checks` run are slow. Everything here was measured on GitHub's runners with the same 1,796 mutants each time: a change that touches large functions in `cli`, `tasks`, `agent` and `report` (#247). The "after" runs include #255, which stops processes that some tests left running.

| | Before | After, run 1 | After, run 2 | After, run 3 |
|---|---|---|---|---|
| Slowest shard | 30.4 min | 11.5 min | 12.7 min | 15.9 min |
| All four shards | 30.4, 26.8, 18.0, 11.4 min | 11.5, 9.6, 8.7, 5.4 min | 11.0, 12.7, 8.4, 5.1 min | 11.4, 15.9, 8.5, 5.1 min |
| Mutant time, summed over workers | 14,697 s | 4,589 s | 5,060 s | 5,405 s |
| Caught by a failing test | 1,731 | 1,731 | 1,731 | 1,731 |
| Caught only by a time limit | 14 | 0 | 0 | 0 |

The same 1,731 mutants were caught each time. The other 14 are all in `scripts/equivalent-mutants.txt`: no test can catch them, and they had counted as caught only because they ran out of time. The runs are 51685454805, 51712080169, 51714011988 and 51737303680; the last is of the finished plugin. Shard 2 had slower runners in runs 2 and 3. Its clean run, the same work each time, took 28, 36 and 43 seconds. The speed work without #255 took 17.6 and 19.2 minutes in its two runs.

### What was slow

- **Tests in the wrong order.** mutmut tries a function's quickest tests first, but leaves a test's setup out of its time. The 13 tests that each started an Inspect run in a fixture counted as instant, so they ran first for the 229 functions they reach.
- **Work before the first mutant.** The clean run went through its tests one at a time, on four cores. The forced-fail run, which stops at the first failure, began with tests that call none of Whitney's functions.
- **Processes the tests left running.** Four tests start a process that writes folders as fast as it can. On Linux it wasn't stopped, and later mutants spent up to 16 seconds deleting what it had made. Some hit their time limit and counted as caught.
- **Drawing tracebacks.** Inspect has rich draw each error's traceback for its log. The time that takes grows with the square of the file's length, and mutmut's copy of `cli.py` has over 50,000 lines.

### What changed

`tests/mutmut_runs.py`, a pytest plugin that acts only in mutmut's runs:

- tries first the tests that caught the function's other mutants;
- counts a test's setup, and a shared fixture's, in its time;
- shares the clean run between the cores, and starts the forced-fail run with tests that reach a function;
- leaves the code out of the tracebacks;
- ends a mutant's test that is still not over 10 seconds after it fails or passes its time limit (below).

The errored-run tests share one Inspect run too. A mutant still survives only once every test that reaches it has passed. The only setting of mutmut's that changed is the list of folders it copies, which its cached verdicts don't depend on, so they stay good. One rare verdict can change ([below](#mutants-that-hang-after-their-time-limit)).

### What limits a shard now

#161 asks for a run of under about 6 minutes. This isn't there yet. What is left:

- **Known equivalents, half of the mutant time.** 65 listed survivors are rerun, because their files have changed since the last `Mutation (full)` run. A full run on main clears that, until the files change again.
- **Tests added since the last full run.** mutmut times all 211 of them before it starts, about a minute in each shard. A full run clears this too.

Calculated from the first two runs, not measured: after a full run the slowest shard would take 6 to 7 minutes, with the functions dealt out by the time they take.

### Dealing the functions out by time

Each shard used to get every fourth function by name, however long it took. On #248 (run 51724133794) one shard drew the three largest slow functions and took 52 minutes, while another took 15. Now the longest function goes first, each to the shard with the least to do, by the times mutmut's cache holds from the last full run. A function with no time yet counts as an average one.

This was worked out from the times of 37 earlier runs, not measured on GitHub. The figures are the busiest shard's mutant time on four workers, without the minutes each shard spends setting up:

| | Every fourth function | By the cached times | If those were exact |
|---|---|---|---|
| All 37 runs, summed | 583 min | 458 min | 383 min |
| #248 (101 functions) | 41 min | 26 min | 20 min |
| #253 (74 functions) | 17 min | 12 min | 12 min |

It was quicker by over a minute in 23 runs and slower by over a minute in 4, by 4 minutes at worst. Those 4 touched 11 functions or fewer, and the cached times of some were far out: `run_process` took 2,840 s where the cache said 722, and `evidence.snapshot` 24 s, with the quicker runs above, where it said 3,064. A full run on main puts the times right. Counting mutants, in place of timing them, came to 515 minutes.

The shards must all work out the same split, or a function could be in none of them. So each records the commit its cache came from and a fingerprint of the split, and the merge stops with an error if they differ.

### Mutants that hang after their time limit

pytest-timeout sets one alarm for each test, and cancels it as soon as the test fails, for any reason. If the clean-up after that waits too, only mutmut's own limit is left: 15 times what all the function's tests take. Two mutants did that in the full run on `main` of 25 December (51784001665), which took 298 of its 300 minutes:

- **`agent._output` 16 took 2,077 s.** It was the last to finish, so the other three workers waited about 33 minutes for it. It abandons a read of a pipe that is then closed, and asyncio never reads the next pipe to get the same number. That depends on when Python collects its garbage, so it may not happen every time.
- **`agent._groups_below` 32 took 712 s.** It loops for ever in a thread that should kill a harness it has already stopped, and `Popen` waits for that harness.

Now a mutant's test has 10 seconds to finish once it fails or passes its time limit. Then its process ends, and the mutant counts as caught, as one that runs out of time already did. The limit covers setup and teardown too, so a test that hangs ends about 40 seconds after it starts. A test with a limit of its own has 10 seconds after that one. A hang outside a test, such as after the last one, isn't covered.

One rare verdict changes. A test can catch the limit's failure and go on, as one that runs Inspect can. If it then passed more than 10 seconds later, its mutant used to survive, and now counts as caught. The slowest test takes 8.5 s on the unchanged code.

Each of the two mutants, made by hand and run on a Mac with only the test that hangs, ended after 41 s. `_output` 16 hung because Python's garbage collector was held off. Without the hard stop they were still running when stopped at 52 and 50 s. `_groups_below` 32 leaves the harness it stopped behind either way; that uses no processor time.

This hasn't been measured on GitHub. The next full run on `main` will show it: compare its survivors with that run's 155, and the two mutants' times with those above. Expect more than 41 s, since a mutant runs other tests before the one that hangs. In the [split run](#the-full-run-split-into-eight-161), made without the hard stop, `_output` 16 didn't hang and `_groups_below` 32 took 580 s.

### Considered and left alone

- **Leave out a listed equivalent whose own function hasn't changed, though its file has.** It would halve the mutant time today, but it loosens the rule from #170, and a full run saves most of the same time.
- **More shards.** Each one repeats two to three minutes of installing and of mutmut's own runs.
- **A shorter limit than 30 seconds a test.** Few mutants reach it, and a shared fixture's setup counts towards it.
- **More pytest workers for the ordinary suite.** Eight in place of four took 278 s down to 221 s, in one run on one machine. The tests aren't what a pull request waits for, and several depend on timing.

## The full run, split into eight (#161)

`Mutation (full)` tested every mutant in one job. On 25 December it took 298 of its 300 minutes (run 51784001665, 22,786 mutants), and a run that is cut off gives no score. Now eight jobs share the mutants, and another merges and judges their results.

| Minutes | One job (51784001665) | Each of eight (51851079898) |
|---|---|---|
| Installing | 1 | 1 to 2 |
| The tests and the other checks | 5 | none: they have a job of their own |
| mutmut's work before the first mutant, such as timing every test one at a time | about 20 | 10 to 13 |
| Testing mutants, on four workers | 246 | 12 to 21 |
| Workers with nothing to do, while one mutant hung | 25 | none: that mutant didn't hang this time |
| Handing out the times, and merging | none | 1 |
| Whole run | 298 | 36 |

The 20 and the 25 weren't measured separately. Together they are what's left of mutmut's 291 minutes after the 246, and the split between them is worked out from each mutant's time. The 10 to 13 is likewise what's left of each job's time.

Both runs tested the same 22,786 mutants and left the same 155 alive, for a score of 99.3%. The quicker test order above halved the testing: the 22,631 mutants caught in both took 403 minutes of one worker's time, where they took 806. All the jobs together took 243 minutes.

The split run was made on the branch, before it had the hard stop above. So three things haven't been seen on GitHub yet: a full run with the hard stop, a job run again after it failed, and the results being saved, which only a run on `main` does.

- **The shares are uneven when the times are out of date.** Dealt by the 24 December run's times, the 25 December run's mutants would have given the quickest job 15 minutes of testing and the slowest 40, where an even share is 31. The split run used the 25 December run's own times, which gave each job 31 minutes, and the jobs still took from 12 to 21. The new test order helps some functions more than others, since a mutant left alive runs every test in any order. Once a split run on `main` has saved its times, the next one should be more even.
- **The merge loses nothing.** The 25 December run's saved results, dealt out to eight shards and merged by `check.py mutation-merge`, came back identical: every verdict and time, 155 survivors, 99.3%.
- **No verdict is reused.** A shard stops if it finds results in `mutants/`. The last run's times are kept in another folder, and one job hands the same ones to every shard, so that they all share the functions out the same way.
- **It fails, and gives no score,** if a shard is missing, if a shard's functions match no mutants, if the shards don't all list the same mutants for every file in `src/`, or if any mutant has no verdict.

More than eight would save little: every job repeats 11 to 14 minutes of installing and of mutmut's own work, and GitHub's free plan runs 20 jobs at once, which pull requests' checks share. What would save more is timing the tests on every core, or once for all the jobs.
