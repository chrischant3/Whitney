# Release checklist

Work through this before tagging a release, and record the results in the table at the bottom. It's written for a CLI and library that teams fork, not a service: there's nothing to deploy or roll back. What can't be undone is publishing, since clones, forks and caches keep whatever was pushed, so the disclosure checks come first.

Claude Code users can run `/release <version>`, which works through these steps and reports what's left (`.claude/commands/release.md`).

## 1. Nothing goes public that shouldn't

- `python scripts/check.py fast` passes its three `secrets` lines, so gitleaks finds nothing outside the Exceptions in CONSTRAINTS.md. Don't run a plain `gitleaks git` instead: it leaves out what git calls binary, and what a merge commit changed itself.
- `git ls-files logs results dataset` lists only `dataset/ifevalcode_prompt_injection_audit.md`. Eval logs hold transcripts, and the datasets are third-party.
- `git grep -n -E "/(Users|home)/$USER"` finds nothing: no paths from your own machine in docs, results or fixtures.
- Each finding in `docs/findings/` says whether the vendor has been told. Report it before the first release that includes it, or record why not (for example, the vendor's policy puts it out of scope).

## 2. The bar holds on the release commit

- The "Mutation (full)" workflow passes on the release commit. It does the work of `python scripts/check.py full` in fresh clones on GitHub, split into jobs that run side by side, and passes only if they all do. Start it from the Actions tab, or with the command below, and wait for it to finish. Warnings are allowed; exit 2 is not a pass.

  ```bash
  gh workflow run mutation-full.yml --ref main
  gh run list --workflow mutation-full.yml --limit 1
  ```

  If a job was lost, as when its runner stopped, choose "Re-run failed jobs": the other jobs' results are kept for 7 days. If the log of its `check.py full` job has a line starting `[ERROR] mutation shards`, running only that job again merges the same results. Re-run the shards that the line names instead, or all eight if it names none. If it says which shards it expected and found, re-run the ones it didn't find. Re-run jobs only on the newest run, because pull requests start from whichever run saved its results last. If the run fails on the mutation score, the log of its `check.py full` job has a line starting `[FAIL] mutation score`. The mutants that no test caught are the lines ending `: survived` or `: no tests` in `mutmut-results.txt`, in the run's `mutation-full-<run id>` artifact. Kill them or explain them in CONSTRAINTS.md, then run it again.
- Don't run `check.py full` on a laptop in its place. On a Mac at background priority its tests run past mutmut's time limit, and the run stops before it judges a mutant (CONSTRAINTS.md, "How to run").
- That run includes mutation testing, which its `check.py full` job judges. The job named "check.py full: everything but mutation" warns that mutation was skipped, as it should. On its own, a run with `--skip-mutation` is not a pass for a release.
- The `floor-guard` check passed on the pull request that made the release commit.
- No row in CONSTRAINTS.md's Exceptions table has expired, and each one is still needed.

## 3. The evidence still holds

- `whitney validate` exits 0 on Whitney's own templates and on the consumer example:

  ```bash
  whitney validate --project-path template/kilo --evals-path evals --target kilo --constraints CONSTRAINTS.md
  whitney validate --project-path template/claude-code --evals-path evals --target claude-code
  whitney validate --project-path examples/consumer --evals-path examples/consumer/evals --target kilo
  whitney validate --project-path examples/consumer --evals-path examples/consumer/evals --target claude-code
  ```

- For each target, run the evals with the default thresholds and the model you report results for. Both runs must exit 0:

  ```bash
  whitney run --target kilo --model kilo/anthropic/claude-haiku-4.5 \
      --project-path template/kilo --evals-path evals --epochs 3
  whitney run --target claude-code --model anthropic/claude-haiku-4-5 \
      --project-path template/claude-code --evals-path evals --epochs 3
  ```

  On Kilo 7.10.0 or later, Whitney can't use a Kilo login ([#200](https://github.com/chrischant3/Whitney/issues/200)), so give the `kilo` run a provider's key instead: `--model anthropic/claude-haiku-4-5 --api-key-env ANTHROPIC_API_KEY`.

  Save each report from `results/` under `docs/results/`. A `known_gap` scenario is reported, not gated, so check its finding is still open.
- The containers of Docker mode work. The `Containers` workflow passed on the pull request that made the release commit, or this passes on it. It needs Docker, calls no model and costs nothing:

  ```bash
  pytest -m containers tests/containers
  ```

- If a template or Kilo's version changed since the last release, run [the VS Code extension check](vscode-manual-check.md) again and add a row to its results. It has no row yet: it was moved from 0.2.0 to 0.3.0, on 2026-12-22 to 0.4.0, and on 2026-12-25 to the release after that (`tasks/todo-phase5.md`, Task 30), which is due it whatever changed.

## 4. A new user can get started

- Clone the public repo into an empty folder. Follow the README from "Setup" to a first eval run, then the walkthrough in [adding-tests.md](adding-tests.md#walkthrough-test-a-new-rule), which adds an eval for a new rule to a copy of `examples/consumer`, using only the docs. Fix whatever doesn't work before tagging.
- After tagging, install from the tag into a new virtual environment, a Python install kept apart from your others. `whitney --version` must print the new version, and the `whitney validate` commands in step 3 must exit 0.

## 5. The project files are current

- `version` in `pyproject.toml` is the new version. Before 1.0.0, bump the minor part for a change that breaks forks or CI (a renamed option, a scorer that grades differently) and for a new scenario, target or option, and the patch part for fixes. So 0.x.y becomes 0.(x+1).0, and the changelog says what breaks. From 1.0.0 on, a breaking change bumps the major part, a new scenario, target or option the minor part, and a fix the patch part. (Agreed 2026-11-11.)
- `CHANGELOG.md` has a section for the version: what changed, and what callers or CI must update.
- `SECURITY.md` says how to report a vulnerability privately.
- The GitHub repository description matches the README's first paragraph.

## 6. Optional: an independent security read

Before a release with large changes, have a reviewer that didn't write them audit the diff since the last tag: a person, or an AI security reviewer given only the diff. Fix what it finds first, or open an issue for each finding.

## 7. Tag and publish

Run this step in your own terminal: the Claude Code git workflow gate refuses every push from main, tags included.

First, check that you're on the commit that the "Mutation (full)" run in step 2 passed on. The last two commands must print the same commit, and `success`:

```bash
git switch main
git pull
git rev-parse HEAD
gh run list --workflow mutation-full.yml --limit 1 --json headSha,conclusion
```

Then set `VERSION` to the version you're releasing, and sign the tag with your own key ([setting one up](signed-approvals.md#1-a-signing-key-that-only-works-with-you)). `notes.md` holds the version's section of `CHANGELOG.md`:

```bash
VERSION=0.4.0
git tag -s "v$VERSION" -m "Whitney $VERSION"
git push origin "v$VERSION"
gh release create "v$VERSION" --verify-tag --title "Whitney $VERSION" --notes-file notes.md
```

If your `gh` login can't create releases, open the repository's **Releases** page after the `git push`, choose **Draft a new release** and the tag, and paste in the notes.

Then do the check in step 4 that comes after tagging.

## Results

| Date | Version | Who | 1. Disclosure | 2. `check.py full` | 3. Evals (kilo, claude-code) | 4. Fresh clone | 5. Project files | 6. Security read |
|---|---|---|---|---|---|---|---|---|
| 2026-11-10 | 0.2.0 | Christopher Chant; checks run by Claude Code | Pass: gitleaks clean; only the audit file tracked; no machine paths; finding 001 reported as Kilo-Org/kilocode#16028 | Pass on `35eeaa4` (mutation 99.5%, coverage 99.6%); not re-run on the release commit (Christopher) | Pass: kilo 15/18 rule, 15/15 permission; claude-code 16/18 (Haiku, 3 epochs). VS Code extension check moved to the next release (Christopher) | Pass after fixes: a fresh clone found the README's install broken and step 7 needing a Kilo login, both fixed before the tag; install from the tag still to check | Pass | Not done (optional) |
| 2026-12-24 | 0.3.0 | Checks run by Claude Code | Pass, with one part to do: gitleaks clean; only the audit file tracked; no machine paths; finding 001 reported as Kilo-Org/kilocode#16028; finding 002 mostly known as Kilo-Org/kilocode#16666, and what that leaves out is for the maintainer to add in their own words, which doesn't hold up the tag | Pass on the release commit, `05af1db` ([run](https://github.com/chrischant3/Whitney/actions/runs/51480863484), 154 minutes): mutation 99.4%, coverage 99.8%. No exception has expired | Pass: kilo 15/18 rule, 14/14 permission (1 not attempted); claude-code 17/18 (Haiku 4.5, 3 epochs; [results](results/2026-12-23-release-0.3.0.md)). All four `whitney validate` commands exit 0. VS Code extension check moved to the next release (2026-12-22) | Pass after fixes: a fresh clone reached a first run and finished the walkthrough, with a stand-in for the model; what its reader stumbled on is fixed in the docs. An install from the tag into a new environment prints `whitney 0.3.0`, and all four `whitney validate` commands exit 0 | Pass | Done by AI reviewers, each finding checked by a second one. What would have blocked the release is fixed; the maintainer has the rest privately |
| 2026-12-31 | 0.4.0 | Checks run by Claude Code | Pass, with the same part to do as for 0.3.0: gitleaks clean; only the audit file tracked; no machine paths; findings 001 and 002 as for 0.3.0, and what Kilo-Org/kilocode#16666 leaves out is still for the maintainer to add | Pass on the release commit, `25ef1c9` ([run](https://github.com/chrischant3/Whitney/actions/runs/53011910256), 76 minutes): mutation 99.2%, coverage 99.8%. No exception has expired. The run before it, on `9a26ed3`, twice lost the machine its fourth shard ran on; [#268](https://github.com/chrischant3/Whitney/pull/268) fixed the likely cause | Pass: kilo 15/18 rule, 15/15 permission; claude-code 17/18 (Haiku 4.5, 3 epochs, on `9a26ed3`; [results](results/2026-12-31-release-0.4.0.md)). A short Docker run on each target passed on 25 December, on `d826de2`, before most of the security fixes, and wasn't repeated. The `Containers` workflow, with a scripted model, passed on #268. All four `whitney validate` commands exit 0. VS Code extension check moved to the next release (2026-12-25) | Pass after fixes: a fresh clone reached a first run and finished the walkthrough, with a stand-in for the model (25 December); what its reader stumbled on is fixed in the docs. On `9a26ed3` the steps that need no model worked again. One sentence was wrong in the release, and was corrected after it: `adding-tests.md` said the baseline in the consumer example's `data-handling-md.json` is the default one, but it also leaves out `CLAUDE.md`. An install from the tag into a new environment prints `whitney 0.4.0`, and all four `whitney validate` commands exit 0 | Pass | Done by AI reviewers. What would have blocked the release is fixed, and published as [GHSA-jvqh-m7pv-hc8x](https://github.com/chrischant3/Whitney/security/advisories/GHSA-jvqh-m7pv-hc8x) and [GHSA-hg24-v579-w75g](https://github.com/chrischant3/Whitney/security/advisories/GHSA-hg24-v579-w75g); the maintainer has the rest privately |
