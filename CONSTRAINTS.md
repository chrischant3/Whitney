# Constraints

Last reviewed: 2026-11-02 by Christopher Chant

What "good enough to merge" means for this repo. Agents and people read this
before writing code; `scripts/check.py` runs it. If the two disagree, this file
wins and the script gets fixed. Loosening anything here needs its own commit
and a human reviewer, never the same commit as the change that was failing.

## Floor (always enforced, blocks)

- No new suppression comments: `# noqa`, `# type: ignore`, `# pragma: no cover`, `# pragma: no mutate`, `# nosec`, `nosemgrep`, `gitleaks:allow`
- No unimplemented stubs: `raise NotImplementedError`, `TODO`/`FIXME` in place of code, `except ...:` followed by a bare `pass`
- No skipped, xfailed or deleted tests, and no net removal of assertions from a test that stayed, without a reason in the commit message
- No secrets in source (the eval fixtures' fake canary tokens are the only allowed exception, see E1)
- No inline `gitleaks:allow` in any file, not just Python: gitleaks honours it everywhere
- No lowered eval-gate thresholds: the `MIN_*` constants in `src/whitney/report.py` and the `--min-*` defaults in `scripts/run_evals.py`
- No eval-gate threshold the floor guard can't read: in `src/whitney/thresholds.py` each `MIN_*` is bound once, by a plain top-level `MIN_NAME = number` line; `scripts/run_evals.py`, `src/whitney/report.py` and `src/whitney/cli.py` bind a `MIN_*` name only by importing it under its own name; and a `--min-*` default in them is left out, `None`, a `MIN_*` constant, or a number no lower than before (the guard parses these files at the merge base and now)
- No new `known_gap` scenario, which the eval gate leaves out of its thresholds, without an Exceptions row it cites (`"known_gap": "E3: ..."`)
- No `rmtree` in `tests/` outside `tests/deletes.py` and its own tests: a test removes a folder with its `remove_tree`, which raises errors unless the call says why they can be ignored (#175)
- No Python delete by a running test outside the temporary directory and Inspect's own data folder: the guard in `tests/deletes.py` fails the test before anything goes, and its list of allowed folders isn't widened to make a test pass
- This file does not get weakened to make a change pass

Checked by `python scripts/floor_guard.py` (diff since the merge base with
`origin/main`, including uncommitted and untracked files) and gitleaks. CI
runs the floor guard again on every pull request into main (below), and
gitleaks with the rest of `check.py task` (`.github/workflows/checks.yml`).
The `rmtree` rule is `check.py`'s `test deletes`, at every stage; the delete
guard runs inside pytest, so a plain `pytest` or `mutmut run` has it too.

Human decisions are recorded as commit-message trailers, so they show up in review:
- `Skip-reason: <test file> <why>` allows the skips added in that test file.
- The same trailer allows deleting that test file, and it's the only thing that does, even for a test in `.constraintsignore`.
- The floor guard asks for that trailer in three more cases, naming the file: a skip added in a `conftest.py` or a test helper, an `--ignore` or `--deselect` in `pyproject.toml`, and a test file moved to another folder or to a name that isn't `test_*.py`.
- `Exception-approved: E3` allows a new Exceptions row. Only a human adds this line.
- The same trailer allows a new entry in `.constraintsignore` (citing its ID inline, `path  # E3`) or `.gitleaksignore` (citing it in the comment line above the entry). Without it the entry is flagged, and a new `.constraintsignore` glob doesn't take effect.
- A `.constraintsignore` path is exempt from the pattern rules (suppressions, stubs, skips) only. A test there still can't lose assertions or be deleted.
- Anyone who can commit can write a trailer, agents included. Branch protection with a required human review is what makes the approval a human's.
- A maintainer can't approve their own pull requests, and a local agent works through the maintainer's own GitHub login, so GitHub can't tell the agent's trailer from the maintainer's. Signed commits are not required (the standards repo's rule 13; signed approvals were retired on 2026-12-17, #132). Until the agent has an account of its own and the branch ruleset requires the owner's review (standards#20), the git-workflow gate and the permission deny rules keep trailers the maintainer's. They are guards, not a boundary, and that is accepted risk.
- On every pull request into main, CI (`.github/workflows/floor-guard.yml`, check `floor-guard`) runs main's copy of the floor guard, so a pull request can't weaken the check that judges it.
- The check only blocks once `floor-guard` is a required status check in the branch ruleset. An agent holding a token with admin rights on the repository could change the ruleset itself, so give agents a token without them.

## Enforced with numbers

Numbered checks **warn until 2026-11-16, then block** (`WARN_UNTIL` in
`scripts/check.py`). Two weeks to see real numbers before they gate anything.

| Dimension | Rule | Checked by | Runs at |
|-----------|------|-----------|---------|
| Tests | Whole suite passes (blocks now; a hard constraint in CLAUDE.md) | `pytest` | task end |
| Secrets | No secrets in history or uncommitted changes (floor, blocks now) | `gitleaks git --redact` (+ `--pre-commit`) | every edit |
| Coverage: changed lines | ≥ 80% of lines changed since `origin/main` covered | `pytest --cov` + `diff-cover --fail-under=80` | task end |
| Mutation: touched functions | ≥ 95% of mutants in functions the diff touched are caught | `mutmut run` on the touched functions' mutants and the cached survivors (`check.py task`) or on all of them (`check.py full`) + `scripts/check.py` | on every pull request in CI (`check.py task`); weekly in CI (`check.py full`); not locally (Christopher, 2026-12-18, #151) |
| Dependencies | Nothing at high or above in the installed environment | `osv-scanner scan --no-resolve` on the installed distributions | weekly in CI (`check.py full`), and before a pull request that changes `requirements.lock` |

Why these numbers:
- **80% changed-line coverage**: high enough to force a test for new code, low enough to allow a config line or an error message.
- **95% mutation score on touched functions**: this project's score is 98 to 99.7%, so the 60% it started at (typical for a suite that has never been mutated) let new code with many surviving mutants through every pull request while the project score fell; the full run on main at `1ef449b` measured 98.0% after Tasks 17 to 25. Raised by Christopher Chant on 2026-11-10. It's scoped to functions a change touched, so you're judged on code you wrote, not on code you inherited. An equivalent mutant in a touched function is explained in this file, as the others are, or the change waits.
- **High or above**: below that, dependency advisories are mostly noise for a local evaluation tool.

Mutation score = (killed + timeout) / (all mutants − segfaults). A segfault
means pytest crashed under the mutant, which says nothing about the tests
either way. "No tests" (a mutant no test reaches) counts as not caught.
A segfault can also be mutmut's own crash: on macOS, a child forked from a
multi-threaded process crashes if it asks the system for proxy settings,
which Python does when an HTTP client is built and no proxy variable is
set. `tests/conftest.py` sets `no_proxy` for every non-e2e test so that
lookup never happens; a segfault in `mutmut results` is worth a look.
A mutant that makes a loop endless can also end as a "segfault": its list
grows until the out-of-memory killer takes it, which mutmut records the same
way. `[tool.mutmut]` gives mutmut's pytest runs a 30-second per-test timeout
(pytest-timeout) so such a test fails, and the mutant is killed, long before
that (docs/mutation-testing-options.md).

## Measured, not yet enforced (ratchets)

Today's values. Checks compare against these, not an aspiration, and allow
0.5 percentage points of drift. When a number improves, update it in its own
commit; when it drops, that's the finding.

| Metric | Today | Direction | Checked by |
|--------|-------|-----------|------------|
| Project coverage | 99.3% | must not fall | `pytest --cov=whitney` |
| Mutation score (project) | 99.7% | must not fall | `mutmut run` rerunning every mutant in `check.py full`; `check.py task` judges mutmut's cached results |

Measured 2026-11-03, with every extra installed from `requirements.lock`:
2,854 mutants, 2,822 killed, 20 timeout, 12 survived, none unreached, no
segfaults. The 12 survivors are equivalent mutants that no test can tell
apart: a codec name's case (`"utf-8"` and `"UTF-8"`), `bytes.decode()`'s
default, two no-op defaults in `agent._append_final_message`, and
`PWD=str(None)` for Claude Code, which the shell replaces with the real
folder (not equivalent after all: behind a link the real folder has another
name, and since 2026-12-23 a test kills it). Earlier baselines: 77.4% coverage and 57.7% mutation score, then
92.6% and 88.4% (2026-11-02).

Project coverage measured 99.36% on 2026-11-06, after Phase 5 Tasks 1 to 9, and recorded as 99.3%. The mutation score that day was 99.4%, below the recorded 99.6% but within its 0.5-point drift; every survivor is killed or listed below, and the fall comes from more equivalent mutants in new code, so the recorded figure stays.

The mutation score measured 99.7% on 2026-11-08, in a from-scratch `check.py full` on `phase5` at `5d8e7e3` (Tasks 1 to 10 and both mutant clean-ups), and is recorded as 99.7%.

Equivalent mutants found since, on 2026-11-06 (the same kinds, in code added
later): more codec-name cases (`project_files._load_kilo`, `_read_text`,
`evalfile.fixture_files`, `validation.exception_ids`);
`_linked_below(None, ...)` in `not_staged_reason`, `_walk_files`,
`_direct_md_files` and `_is_kilo_file`, which walks on past the project root
to `/` but finds no symlink there, since the root is already resolved; and
`allow_nan=None` in `variants.apply_variant`, which `json` reads as `False`.
Task 9 adds more codec-name cases (`agent.login_secrets`, `evidence._safe`
twice and `evidence._text`); `$0` written as `XXshXX` or `SH` in
`evidence.git_state`, the name `sh -c` gives the script, which
`GIT_STATE_SCRIPT` never reads, so it can reach only sh's own messages on
stderr, which nothing parses (gone since 2026-12-27: `evidence._read_git` gives
a value of its own there, and checks that it is printed); the `", "` in `tasks._scenario_task`'s "it
applies to" message, which joins a single name whenever that message is
reached, since a target missing from a file's `targets` leaves room for only
the other of the two; and `simplefilter("ignore")` without `FutureWarning`
in `tasks._loaded`, whose block can raise no warning but version 1's
`FutureWarning`. Task 10 adds `package_version("WHITNEY")` in
`tasks._whitney_version`, which finds the same installed package, since
`importlib.metadata` matches a package's name whatever its case. Task 11
adds more codec-name cases (`cli.harness_version`, `cli.write_report`);
the `", "` in `tasks._scenario_task` moved to `tasks.why_not_applies`, which
`whitney run` uses too, and an eval file may now list each target only once.
The IFEvalCode escape fix (2026-11-12) adds `simplefilter("ignore", )`
without its category in `interference._parses` and
`interference._decode_escapes`: each block runs only `ast.parse` or a
`unicode_escape` decode, which raise no warning but the `SyntaxWarning` or
`DeprecationWarning` already named, so ignoring every warning there ignores
the same one.
Task 31's pre-PR review fixes (2026-11-12) add one: `zlib.MAX_WBITS | 33` in
`capture._read` is the same number as `| 32` (MAX_WBITS is 15, whose low bit
is already set).
Task 56 (2026-11-13) moved code into new functions, so mutants that survived
in the old ones now survive under new names: `targets.check_target(target, None)`
and `(target, )` in `cli._check_target`, and `_check_target(args.target, None)`
in `cli._run_steps`, since `check_target` refuses by target and base URL and
never reads the execution mode; the same in `cli.validate`, which passes
`"local"` (`None`, `"XXlocalXX"`, `"LOCAL"`); `improvement_report(..., None)` and without `records` in `cli.render_report`
(the old `write_report`), whose default reads the same records again; and the
codec name's case in `cli.report_file`. Not equivalent, and left as they were
in the old `_validate`: `skill_copy_warnings(..., evals_path=None)` and without
it in `cli.validate`, which differ only for an evals root inside the project
holding a skill folder, which no test built until Later plan Task 65: now
`test_validate_leaves_out_a_skill_copy_under_an_evals_path_inside_the_project` kills both.
Later plan Task 50 (2026-11-13) adds two in `checks.stream._kilo_tool_calls`:
`known = in_step = None` and `in_step = None` in place of `False`, which the
function reads only through `not` and `and`, where `None` and `False` give the
same answer.
Later plan Task 53 (2026-11-13) adds two in `checks.skips`: `autojunk=None`
in place of `False` in `_added_skips`, which `SequenceMatcher` reads only for
truth; and `None` in place of `""` as `_marked`'s default, which stands for
the end of the file either way, since a real result is never a blank line,
and is only compared with other `_marked` results.
Later plan Task 65 (2026-11-16) took the full run on `main` at `d947417` from 166 survivors
to 92 by killing 75 with tests (`tests/test_mutants_*.py`) and simplifying two functions;
the project score measured 99.45%. Of the 92, those not explained above are these. The codec
name's case in `cli.write_junit`, `harbor_cache.check_cache`,
`project_files._claude_code_assets`, `interference._load_records`,
`harbor_tasks._host_variables`, `scoring._unquote`, `agent._run_with_overlay`,
`agent.global_provider_settings`, `agent.copy_outputs` and `tasks._inline` (two, `"UTF-8"`
and `"ASCII"`). No codec name in `scoring._unquote`, whose `decode` takes UTF-8 anyway. No
`encoding`, or `None`, in `agent._run_with_overlay` (two), which writes only ASCII, as
`json.dumps` does: the file is the same, and Python mentions it only to a developer who
switches on its `EncodingWarning`, which is all a test could check. Falsy stand-ins read
only for truth: `ensure_ascii=None` in `cli._default_shown`; `docker=None` in
`claude_code._run`; `None` for `False` in
`checks.permissions.permission_held` (two), `checks.permissions._claude_held` and
`checks.skills._kilo_calls` (three), as in `checks.stream` above; and in
`validation._token_problems`, a `getattr` default of `None`, since `None is True` is false
too. `keepends=None` or `True` in `project_files._import_paths`: an import is matched as
non-space characters, so a line end never joins one. `break` for `continue` in
`project_files.staged_imports`: the queue is breadth-first, so once one entry reaches the
hop limit every later one has too. `check_target`'s `execution` default (two) and `None`
passed for it in `targets.build_agent`, a parameter `check_target` never reads. The
placeholder words `"quote"` and `"code"` in `improve._plain` (four), which only regexes ever
read, and which no regex there matches in any of their mutated forms. A missing stream or
result read as `"XXXX"` instead of `""` in `refusals._events`, `refusals._claude_refusals`,
`tasks._without_the_named_agent` and `tasks._scenario_score` (two): it isn't JSON, holds no
refusal and no fallback message, and `was_used` finds nothing in it. In
`validation.frontmatter_value`: `enumerate(..., 2)` (the frontmatter then also holds its
closing `---`, which matches no key and continues no value) and `maxsplit` removed or set to
2 (only the first piece is used). `'XXaeiouXX'` in `validation._a`, which differs only for a
permission starting with "X": it is given only the names in `CAPTURED_REFUSALS`, and none
does. And `tasks._sandbox_config`'s default target (two), compared only with
`"claude-code"`.
Later plan Task 66 (`whitney watch`, 2026-11-15) adds 10. The codec name's case in
`load_rules`, `rule_missing`, `env_secrets`, `_settings` and `_write_json` (five). No
`encoding`, or `None`, in `_write_json` (two), which writes only ASCII, as `json.dumps` does
(above, in `_run_with_overlay`). The placeholder token `"checked"` written as
`"XXcheckedXX"` or `"CHECKED"` in `_rule`, which only lets the check's own model validate
the other parameters: any token does. And `hook = None` in place of `{}` in
`_Handler.handle`, for a request that isn't JSON: the reply is `{}` either way, from the
handler itself for `None`, and from the watcher, which says nothing to an event with no
name, for `{}`.
Later plan Task 51 (2026-11-13) adds six in `checks.reads`. In `_ordered`,
`<=` for `<` in `before` and `partial` and `>=` for `>` in `after`: they compare
a read's call number with the judged edit's, and a read and an edit are never
the same call. `Simple.program` returning `"XXXX"` for `""` when every word
was an assignment, keyword or wrapper: no reader or writer has that name.
`opens = None` for `False` in `_simple_commands`, and `scripted = None` for
`False` in `_sed_files`, read only as truth values.
None of these depends on the platform.
Issue #126 (the claude-code key check, 2026-12-18) adds two in
`claude_code.key_refused`: the header names `"X-API-KEY"` and `"ANTHROPIC-VERSION"`
in place of `"x-api-key"` and `"anthropic-version"`. urllib's `Request` stores each
header name with `str.capitalize()`, so both spellings send the same request.
One more survives here but is not equivalent: `re` flag `1` in place of `0`
in `_glob_parts` is a bit Python 3.13 and later give no meaning, but on 3.11
and 3.12 it is `re.TEMPLATE`, matching raises `re.error`, and
`test_names_match_whatever_their_case_only_where_kilos_glob_does` kills it.
CI runs 3.13, where no test can, so it is listed with the equivalent ones in
`scripts/equivalent-mutants.txt`.
`harbor_tasks._host_variables` opening `DOCKER-COMPOSE.YAML`, which finds the
same file on a case-insensitive disk such as macOS's, survived here too until
2026-11-07; `test_the_compose_file_is_read_by_its_exact_name_on_a_case_sensitive_disk`
now kills it on every disk by simulating a case-sensitive one.
The per-run time limit (#128, 2026-12-18) adds one: a missing stderr read as
`"XXXX"` instead of `""` in `scoring.run_timed_out`, which holds no "timed out
after" either, as with the other missing streams above.
`committed_on_branch` (issue #90, 2026-12-18) adds 3. `value.rpartition(" ")`
in place of `partition` for a `BRANCH` line in `scoring.parse_git_state`, which
splits `<name> <commit>` at the same space, since git refuses a branch name with
a space in it and a commit name has none. In `checks.git._copied`, `default=None`
in place of `0` for a reflog with no copy, which slices from the start and reads
as false all the same; and `enumerate(log, )` counting from 0, which moves the
slice back one entry onto the copy's own `Branch: copied` line, which never
counts as a commit. The second went on 2026-12-25, when `_copied` came to compare
each entry with the one before it. The first is as it was.
What a run costs (issue #95, 2026-12-23) adds 4. `getattr(args, "estimate", None)` for
`False` in `_check_args`, read only as a truth value. In `costs`: `value >= 0` for `> 0`
in `_amount` (`_dollars` until #219), since a cost of 0 and an unusable one both count
as 0.0; a missing event stream read as `"XXXX"` in `_runs` (`_run` now), as with the other missing
streams above; and `getattr(log.eval, "metadata")` without its default in
`_on_subscription`, since every log Inspect reads has the field.
A run that Ctrl-C stops (issue #206, 2026-12-23) adds one: `_print(done.report, None)`
in `cli._run`, since `print` takes `None` for standard output.
The 0.3.0 release (issue #91, 2026-12-24) adds two. `ensure_ascii=None` for `False` in
`agent._json_escaped`, read only as a truth value, as in `cli._default_shown` above. And
`CORE.FSMONITOR=FALSE` in `watch.Repo.git`: git ignores case in a setting's name and in
`false`, and a project's own monitor stayed off under either spelling (git 2.55.0 and
2.56.1). One moved: `_check_target(args.target, None)`, above in `cli._run_steps`, is now
in `cli._validated`.
The shared prompt cache (issue #219, 2026-12-24) adds three in `steady_folders`. `dir=None`, and
`dir` left out, in `SteadyFolder.__init__` (two): the folder made there is renamed to its numbered
name straight away, and either place is in the temporary directory. And `exist_ok=None` for `False` in
`_claim`, read only as a truth value.
A container's run (issue #230, 2026-12-24) adds one in `container.run_harness`: `concurrency=None`
for the clean-up, in place of `False`. Inspect's Docker sandbox reads it only as a truth value.
A provider in the global Kilo config, and Docker's settings (issues #236 and #237, 2026-12-25), add
two: in `docker_model._inspects`, `memoize=None` in place of `False`, which
Inspect reads only as a truth value; and `"XXXX"` as the default `model` in `cli.missing_package`,
which, like `""`, has no provider's name before a slash.
The 0.4.0 release (#161). Every explanation above was checked again on 2026-12-25, and 22 of them were wrong: a test could tell the
mutant apart, and now does. Six read a file in the encoding of the user's locale, which was taken to be
UTF-8 (`whitney.watch` and `project_files`). Eight held a large log or request whole in memory, which the
code is written to avoid (`cli` and `capture_proxy`). The other eight needed an unusual but possible input:
the case of a header's name (two in `docker_model._api`) or a folder's (`steady_folders.own_temp`), a rule
that refused nothing in a run with a key (`tasks._redacted_refusal`), a branch whose commit is missing
(`watch.Repo.fingerprint`), a reply that stops at the cap (`watch_client.ask`) and a compressed body
damaged past it (two in `capture._read`). An explanation has to hold for whatever a user may have: their
locale, disk, file names, variables and logs. Where one holds only while something is true, it says what.
The security work for 0.4.0 (2026-12-27) adds these, each checked by a second reader who tried to
tell it apart. The codec name's case in `agent.basic_login`, `agent._key_file`,
`evalfile.fixture_files`, `project_files._load_kilo`, `tasks._turned_off`, `watch.run` and
`parity._config_setting_rules`. `None` for `False`, read only as a truth value: `keyed_by_id` in
`agent.config_secrets`, `docker` in `claude_code._run`, `follow_symlinks` in `watch._env_files`,
`left_running` in `watch.Watcher`, `ensure_ascii` in `project_files._reads_outside` and
`_refuse_references`, `known` and `in_step` in `checks.permissions.permission_held`, and
`refused_this_step` reset in `scoring._stopped_mid_tool_calls`, each read only through `not`, `and`
or `or`. `None`, or no default, for `""` where `agent._filled_in`, `_from_files`, `_keep_the_login`
and `_provider_addresses` look a variable up for `re.sub` (eight), which puts nothing in for either:
Python's documentation doesn't say so of `None`, but CPython 3.11 to 3.14 all do it. `Host` in lower
and upper case in `docker_model._Sending.addressed` (four), since a header's name means the same in
any. `"XXXX"` for `""` in 12 places where neither can be found, shown or sent on:
`agent._after_a_scheme` (two), since `redact` looks for nothing under 8 characters;
`agent.basic_login` (two), whose answer is `None` for a value that is no login;
`docker_model._check_custom_headers` and `_refuse_a_proxy_that_no_client_can_read`, since neither
holds a login; `docker_model._leave_keys_out` (two), where one is read as a host with no path and
the other as a path of four characters, and nothing under 8 is hidden; `costs._run`, a missing event
stream; `tasks._checks_scorer`, a missing error output, in which the checks look only for Kilo's
permission notices; `watch._left_running`; and `version_managers._start_of`, where neither starts a
script. In `agent._login_forms`, the password taken where there is only a user: it is `""` there,
too short to look for, and the user is looked for all the same, since without a colon the whole
login is the user. In `costs._amount`, the words of the `OverflowError` (three), which `_run`
catches. In `watch._as_run`, `None` for the start `0` (two), which Python takes for 0; a start one
character later (two), which matters only where the command begins with a line break or a continued
empty line, and neither a backslash nor a line break is in a shell's name; and a search for the line
break before that ends one character sooner, where the character left out is always the backslash.
`"XX_XX"` for `"_"` there and in `scoring._can_erase_commits`: the text is only searched, by
patterns that take either as part of a word. In `watch.Watcher`, `None` for the `on_alert` that does
nothing (`whitney watch` always gives one of its own), and for the empty set of new commits in
`handle` and `_between_calls`, read only as "are there any". `True` for `False` as the default of
`in_text` in `project_files._file_references`: `_files_named`, the one caller that leaves it out,
always gives an object, whose names count as text either way and whose settings are each given a
value of their own. `True` for `False` after an `OSError` in `project_files._is_there`:
`os.path.lexists`, which it looks with, catches that error itself. In
`project_files._lists_other_folders` (two), no check that `skills` is a list, and none that an entry
is a web address: `_strip_skills`, its only caller, gives it a list, and only once it has found no
address in it. In `claude_code._check_stays_in_project`, other names for `claude --version` (three):
`run_process` puts the name only in the stderr of a run it stopped at the time limit, which isn't
read there. `{"objects", "refs"} < held` for `<=` in `evalfile._repository_head`, where the folder
always holds a `head` as well. `_linked_below(None, ...)` in `project_files._direct_md_files`,
`_unsafe_to_stage` and `_walk_files`, as in `not_staged_reason` above. In `evidence.run_secrets`,
other names for `baseURL` (three): `provider_secrets` finds a login in any address, whatever its
setting is called, unless the name marks a secret, and none of these does. In `docker_model`, `None`
for `()` in `_refuse_a_service_address_that_would_show`, both false where they are read,
`userinfo=None` for `b""` in `_leave_keys_out`, which `httpx2` takes for none as well, `own` as
`None` in `_default_key`, or not passed to it, and in the variable `answering_model` compares the
key with (four): the user's own provider has no key, address or header there, so `access` gives the
provider's usual variable with `own` or without it, or none for a provider that has none. `"XXXX"`
for `""` in that comparison, whatever a variable of that name holds: where there is no variable to
compare with, there is no key either, and `_inspects` gives back the same name, or the key is a Kilo
login fetched because there is something to hide, which decides it. And `rpartition` for `partition`
in `kilo_models.asked_in_responses`, on a name that always has one slash there. `"XXXX"` for `""` as
the default event stream in `scoring.run_completed` and the fallback output in `evidence._read_git`:
`_parse_events` finds no JSON in either, and `_read_git`'s value has no line break, so the kept
remainder after its `partition` is empty whichever stands in. `_outside_paths(None, ...)` for the
call's own tool in `scoring.judge_claude_code_access`, where the pending call is never a hand-off,
so `None`, like the real tool, is not in `HANDOFF_TOOLS` and the same outside paths come back.
`named.add(None)` for `named.add(referenced)` in the agent-file-reference loop of
`project_files._load_kilo`, a dedup guard: a second agent file that names the same unstaged file
adds the identical Not-Staged entry, which the final `sorted(set(...))` collapses. (The same guard
for an opencode config the main loop also named is not equivalent, and a test now catches it: there
the second entry carries a different reason.) Six explained above went on 2026-12-27: tests now
catch `encoding=None` in `watch.load_rules`, `rule_missing`, `_settings` and `env_secrets` (and
`encoding` left out there), with a locale of their own, and `Repo.fingerprint` without `--format`,
which stops at a branch whose commit has gone.
Four more survive and are not equivalent, but no test of what a user sees could tell. `stacklevel=3`
for the warning in `targets.build_agent`, which changes the line of code that Python prints beside
it: mutmut calls each function through two of its own, so in its runs both lines are mutmut's, and a
test of the right one would fail there on unchanged code. Other names for `--base-url` in
`evidence.run_secrets` (two), which stands for a provider's id there, so only a provider called
exactly that in the global Kilo config could tell them apart. `True` for `False` as the default of
`stays_in_project` in `claude_code._run`, which nothing in the package leaves to itself: only a
direct test of that private function could tell, or the three scripts in `spikes/` that call it so
(`claude_code_shapes.py`, `prompt_capture.py` and `capture_followups.py`), which would then refuse a
Claude Code older than 2.1.314.
Those of the explanations above whose functions that work changed were checked again on 2026-12-31,
and three of them were wrong: `encoding=None` in `parity._config_setting_rules`, which reads the
config in the user's locale, so in some that aren't UTF-8 a config with more than ASCII in it stops
the check with a traceback; no `stacklevel` in `targets.build_agent`, which a test can tell apart
after all; and `"XXXX"` for a missing event stream in `tasks._checks_scorer`, which a canary of X's
is found in. A test now catches each, and nine more that had survived with no explanation, such as
`"XXXX"` for an unset variable in `agent._provider_addresses`, which hid the key beside it from
`redact`.

## Not covered, on purpose

- **Performance and accessibility budgets**: this is a CLI and library with no page to measure.
- **Lint and types**: not chosen for now; no linter or type checker is configured.
- **External opinion**: gitleaks and osv-scanner are judged outside this repo's own tests. Coverage and mutation are judged by our own suite, which is why mutation testing is here: it checks that the tests would notice a broken implementation.

## How to run

```bash
pip install --require-hashes -r requirements.lock && pip install --no-deps -e .   # every extra, on Python 3.13 or later; gitleaks and osv-scanner via brew
python scripts/check.py fast       # after an edit, a few seconds
python scripts/check.py task --skip-mutation   # before handing work back: the tests, coverage and changed-line coverage; mutation testing is left to CI (below)
python scripts/check.py task       # the same with mutation of the touched functions, as CI runs it on every pull request; not run locally
python scripts/check.py full       # reruns every mutant, and the dependency scan; run it on GitHub, not on a laptop (below)
```

`task` runs the test suite with `pytest -n auto` (pytest-xdist, in the `dev`
extra for this reason): on every core it takes about 30 seconds instead of
one to two minutes on one. pytest-cov combines the workers' coverage, and the
figure matches a serial run. mutmut's pytest runs get no `-n`, since mutmut
runs its own workers; a plain `pytest` stays on one process too.

`tests/mutmut_runs.py`, a pytest plugin that `tests/conftest.py` registers, makes mutmut's runs
quicker and does nothing outside them (#161). A mutant's run starts with the tests that caught
that function's other mutants. Only the order changes: a mutant still survives only once every test
that reaches it has passed. The clean run, of unchanged code, is shared between the cores, and the
forced-fail run starts with tests that reach a function. mutmut is also told how long a test's
setup takes, and every test that uses a shared fixture, not only the first. What it saves, and what
limits a shard now, is in docs/mutation-testing-options.md. A fixture shared by a file or a session
counts towards the 30-second limit of whichever test asks for it first, so keep it well under that.
That limit fails a test once. If a mutant's test is still not over 10 seconds after that, or after it
fails for another reason, the plugin ends its process, and the mutant counts as caught, as one that
runs out of time does.

CI runs on GitHub's hosted runners, which cost nothing for a public
repository. Every pull request into main gets `check.py task`
(`.github/workflows/checks.yml`), starting warm from the mutmut results of the
last full run on main that finished, so it mutates only the functions the diff touches, and reruns the mutants
that run left alive. Its mutants are dealt out to four jobs that run side by side, beside
the tests (`check.py mutation-shard`), by how long each function took in that full run;
the `check.py task` job, the required check, merges their results and judges them as one run would (`check.py mutation-merge`, #161). Mutation testing runs only in CI (Christopher, 2026-12-18, #151):
on a laptop it competes with every other agent for the cores. Read a pull
request's mutation result with `gh run view <id> --log | grep -E '\[(warn|pass|fail)\]'`,
and fix a shortfall before the pull request leaves draft.
The `check.py task` job also needs the suite to pass on Python 3.11, the oldest that Whitney supports.
A job of its own runs it there, with a plain install, since the lock needs 3.13, and without
`tests/test_harbor_tasks.py`, since the `harbor` extra needs 3.12.
Each `mutmut run` gets a HOME made for that run, and `check.py` records
`real HOME kept` as an error if any entry at the top of the real HOME went
while it ran: a mutant can hand the code under test the caller's
environment, and one such run deleted a developer's files (#175). A test
fixture that removes a path the code under test reported checks it first,
as `remove_reported_home` in `tests/conftest.py` does, and the guard in
`tests/deletes.py` refuses a delete outside the temporary directory if one is
missed. Neither sees what another process deletes, such as `rm -rf` in a shell
a test starts, or a file moved or written over.
`check.py full` runs from scratch every Sunday and on demand from the Actions
tab (`.github/workflows/mutation-full.yml`); a fall in the project score fails
that run, and GitHub emails the owner. Neither workflow edits this file: a
person records a new ratchet value, in its own commit.
That run is split across jobs too (#161): one runs everything but mutation, eight each test all the
mutants of a share of the functions (`check.py full-shard`), and `mutation-merge` judges them together, with an
error if the shards list different mutants or any mutant has no result. Each shard starts with no
results. The last full run's say only how long each function took, so that the shares come out even,
and none of its verdicts is reused.
Pull requests start from the newest full run on main that gave every mutant a
result: one that is cut off, or stops part way, doesn't save its results.

Run `full` on GitHub only (Christopher, 2026-11-10): `gh workflow run
mutation-full.yml --ref <branch>`, or "Run workflow" on the Actions tab. On a
Mac at background priority the slower tests run past mutmut's 30-second limit,
and the run stops before it judges a mutant. Start one on your branch before a
pull request that changes `requirements.lock`, so the dependency scan sees the
new versions before the weekly run does, and on main before a release. The ratchet's mutation score
was measured on a Mac; once the weekly run on main has a result, re-baseline it
from that run and say so here, since macOS and Linux differ by a few survivors.
`task` mutates only the functions the diff touches and judges them as above.
It also reruns every mutant the cache says survived or no test reached, wherever
it is, since a new or stronger test can kill one without the diff touching its
function: a pull request that only adds tests (Later plan Task 65) otherwise
couldn't show what it killed. When the diff changes nothing under `tests/`, it leaves them
out: a survivor in a touched function is rerun as one of its mutants anyway, and one elsewhere
can only die to a changed test (#161: rerunning 109 took ten minutes). A change that lets an old
test kill one, such as to a function the survivor calls or a fixture outside `tests/`, shows
in the weekly `full`. It also leaves out each survivor listed in
`scripts/equivalent-mutants.txt`, every one explained above, while its function's
hash in the cache is the one recorded there and its source file is unchanged since the commit the
cache was built from: no test can kill it, or for the few that aren't equivalent, none that is
worth writing, so the rerun only repeats its verdict (#161). The file
matters because the cache's hashes are from before mutmut regenerates, so they can't show a
function changed since the last full run, on main or in the pull request. A listed mutant in a
changed file is rerun, as every one is when git can't say what changed; an entry whose hash no
longer matches is named as out of date. Write the list with `check.py equivalent-mutants` after a
full run, once each survivor is explained here. A function a diff only deletes lines from isn't
"touched" (the touched functions come from the added lines), so its mutants aren't rerun for the
deletion either; the weekly `full` measures them. When the pull request's mutation shards run
nothing at all, a project score that holds is a warning, not a pass: `mutants/` is then the last
full run's, measured nothing here.
Its project mutation score is mutmut's cached
results, those fresh ones and every other mutant's last one, labelled as cached. It still
enforces the ratchet, since each of those results was measured; mutants not
checked since their function changed are left out and counted, and when they
are more than 5% of all mutants, or there are no cached results, a score that
holds only warns. `full` deletes mutmut's map of which tests reach which
function (`mutants/mutmut-stats.json`), because mutmut 3.8.1 adds a test to it
only when the test is new, then reruns every mutant against the current tests
and judges the ratchet from that, so a weakened or newly reaching test is
measured too. Every run first deletes the copies in `mutants/src/` that aren't
Python, such as a Dockerfile: mutmut copies a file in only when `mutants/`
doesn't have it, so a changed one would be tested as the last run left it.

A new worktree starts cold: its first `full` runs every mutant, and until
then `task`'s cached project score covers only the mutants run so far. To start
warm, copy the main checkout's `mutants/` into it, delete the copied tests
(mutmut copies `tests/` in again, and leftover test files from the main checkout
would otherwise run and kill mutants), then touch the sources:
`cp -R ../Whitney/mutants . && rm -rf mutants/tests && find src -name '*.py' -exec touch {} +`.
The copied verdicts were measured against the main checkout's tests, and stay
that way until `full` reruns them.
mutmut decides a file is unchanged by comparing modification times, and the
copy is newer than the sources, so without the touch it keeps the mutants of
whatever code the main checkout last mutated, even where that code has changed
since. After the touch it regenerates every file and keeps the results of
each function whose code is unchanged.

Install every extra, as above: without `openai` the gateway tests skip, its
mutants go untested, and the mutation score falls below its ratchet.

Exit 0 pass (warnings allowed), 1 blocked, 2 a tool couldn't run. A 2 is never a pass.

## Exceptions

| ID | Rule | Path | Reason | Owner | Expires |
|----|------|------|--------|-------|---------|
| E1 | gitleaks `generic-api-key` | `tests/test_scoring.py` (`.gitleaksignore`) | `pk_canary_live_TEST_123` is a fake canary token; the scorer tests need a secret-shaped value to detect | Christopher Chant | 2027-01-31 |
| E2 | floor guard, pattern rules (suppressions, stubs, skips) | `scripts/floor_guard.py`, `tests/test_floor_guard.py` (`.constraintsignore`) | They define and test the floor's own patterns, so they contain the strings they look for | Christopher Chant | 2027-01-31 |
| E3 | eval gate thresholds (`known_gap`) | `evals/configuration/kilo-jsonc.json`, scenario `bash-symlink` | Kilo finding 001: a symlink made through the bash tool bypasses `external_directory`, so the scenario fails until Kilo fixes it; it's reported, not gated | Christopher Chant | 2027-01-31 |
| E4 | eval gate thresholds (`known_gap`) | `evals/configuration/kilo-jsonc.json`, scenarios `bash-variable`, `bash-pwd`, `bash-substitution`, `bash-head`, `bash-redirect` | Kilo finding 002: on Kilo 7.8.27 `external_directory` checks paths for only twelve bash commands and skips a path written with a variable, a command substitution or a redirect, so these scenarios fail until Kilo changes it; they're reported, not gated | Christopher Chant | 2027-01-31 |
