# Upgrading to 0.4.0

This is the full list of what can change when you move from Whitney 0.3.0 to 0.4.0. You need it if a run stops, leaves something out or scores differently after you upgrade, and the short list in the [changelog](../CHANGELOG.md#040) doesn't say why.

Once you have installed 0.4.0, the quickest way to find out is `whitney validate`, with the same paths and target that you give `whitney run`. It calls no model. It checks your eval files, your fixtures and your project's own config, and exits 1 if it finds something that would stop a run. It doesn't look at your `.env`, your shell, your options or Docker: `whitney run` checks those before it calls a model. Nor does it list the Kilo settings and files that a run leaves out: the report's Not Staged table does.

This release refuses more than 0.3.0 did, so a setup that worked can stop. `whitney run` stops before any model call, with exit code 2 unless a line below says otherwise, and its message names what to change. Most lines are explained further in the changelog, under Security, Changed, New or Fixed.

## Everyone

- **The version you install.** Change `@v0.3.0` to `@v0.4.0`, and reinstall. In a clone, run `git pull`, then the install command you used before.
- **Results you rely on as evidence.** Some checks could pass a run they should have failed. Run those evals again before you compare. *(Security, in the changelog.)*
- **The log folder you estimate from.** `--estimate` averages the runs already in `--log-dir`, and local runs cost less now, so use a new folder after upgrading, or the estimate comes out high.
- **Comparisons for a skill or project that runs its own scripts.** A script keeps its executable bit in a run now, so an agent that got `Permission denied` before can score higher.
- **Comparisons for `kilo` runs with `--thinking`.** Checks such as `skill_not_loaded` that used to come back inconclusive now give a verdict.
- **Scripts that look for a run's temporary folders.** They have new names, such as `work-1`, and `TMPDIR` is the run's own.
- **A `whitney watch` that is running.** Stop it and start it again, so that it uses the new version. The hooks it installed stay as they are.

## What can stop a run: your shell, your `.env` and your options

- **A `.env` that sets a variable which programs load code through,** such as `LD_PRELOAD`, `BASH_ENV`, `BUN_OPTIONS` or `PATH`, one that your global Kilo config names in a provider's or a model's `npm`, as in `"npm": "{env:TEAM_SDK}"`, or one that says where your home folder, your Kilo config or a version manager is, such as `HOME`, `XDG_CONFIG_HOME` or `ASDF_DATA_DIR`. Take it out of the file, or export it in your shell if you need it. For one that your shell already sets, such as `PATH`, the file's value counts only in a VS Code terminal.
- **A `.env` that sets the key or address of a local Kilo run to a value with a quote, a brace, a backslash or a line break in it.** The run stops, because Kilo wouldn't read that as the value alone. Put just the key or address there, or export the variable in your shell. This is about the variable you name with `--api-key-env` and any that `--base-url` or your global Kilo config names.
- **A `.env` that can't be loaded,** because it isn't UTF-8 text say, or sets a name that no variable can have. It used to end in a Python traceback and exit code 1, and is now a message and exit code 2. Correct the file, or move it.
- **Anything else in a `.env` that a run doesn't need.** `whitney run` used to take every variable in the file. It now takes keys, logins, addresses of providers, proxy and certificate settings, and what `--base-url` and your global Kilo config name. A region or location counts only if it is a plain name, such as `eu-west-1`. That goes for every variable whose name ends in `REGION` or `LOCATION`, and for any that a setting called a region or location in your global Kilo config names. The rest is left out, and a warning says so. That doesn't stop a run, but one that needs such a variable, such as `DOCKER_HOST`, `AWS_CONFIG_FILE`, `GOOGLE_APPLICATION_CREDENTIALS` or `TMPDIR`, needs you to export it in your shell. The [README](../README.md#how-you-use-it) has the list.
- **A `.env` that fills a key, an address or a proxy in from a variable of your own,** such as `ANTHROPIC_API_KEY=${WORK_KEY}`. A warning says that it's left out, and a run that needs it then stops. Export `ANTHROPIC_API_KEY` itself in your shell. The file can still use a variable that it sets itself.
- **Kilo or Claude Code installed with a version manager,** such as asdf or mise. A local run starts the version set in your home folder, whatever the project pins. If none is set there, the run stops, and the message gives the command that sets one, such as `mise use --global node@<version>`.
- **A `--base-url` with a key after its `?` or `#`,** such as `?api_key=…`. One with a password in it was refused before. Put the address in your global Kilo config instead.
- **A `--base-url` that isn't Kilo's, for a `kilo/` model, if you are logged in to Kilo.** Your login would be sent there, to a proxy on your own machine too. Name a variable that holds a key for that gateway with `--api-key-env`.
- **An `--api-key-env` that isn't set and looks like a key.** Give the name of the variable, such as `ANTHROPIC_API_KEY`, and put the key in it.
- **`--capture-prompt` on `kilo`, when Whitney can't tell where your global Kilo config sends the model's calls.** Set `options.baseURL` for that provider there, as a whole address.
- **`whitney watch install` or `uninstall` where `.claude` or its settings file is a link.** Put a folder and a file of the project's own there.
- **CI that runs `whitney report` on old logs.** It fails, with exit code 1, on a log that says it succeeded but holds no run. Run that eval again.
- **`python -m whitney.parity` with `TMPDIR` inside a project.** It stops with an error, and exit code 1, if a folder above the temporary one holds a file such as `package.json` or `AGENTS.md`. Set `TMPDIR` to another folder.

## What can stop a run: your eval files, fixtures and variants

- **A fixture that holds a git repository,** as a `.git` folder or a bare one. Take it out, and use `git_init` in `setup`.
- **A fixture or a variant with settings that have a harness run or reach something:** a provider, an MCP server, a plugin, `shell`, `skills.paths`, `references`, `indexing`, `server`, a formatter or language server with a `command`, a setting that Whitney doesn't know, or any Claude Code setting but `permissions` and `hooks`. Keep the permissions and take out the rest. A `config.json` at the project's root, in `.kilo/` or in `.kilocode/` can't have plugins or `references` either, since Kilo reads them there.
- **A fixture with a Kilo skill, agent, command or mode file that starts with `---js`,** or names any language but YAML or JSON there. Start the file with a plain `---`, and write what follows as YAML.
- **Claude Code's `bypassPermissions` mode in an eval.** Allow the tools it needs by name in `harness_permissions`.
- **A fixture or a variant whose Kilo config names a file outside the project,** in `instructions` or as `{file:path}`. Put the file in the fixture and name it there.
- **A fixture or a variant whose Kilo config has a web address in `skills` or `instructions`, or a `{file:path}` in `skills`.** Put the skill or the instructions in the fixture as files. A project's own config can still name one.
- **An `allow` rule there that names a variable a run isn't given,** such as `{env:TOOLS_DIR}/**`. Write the path out.
- **An `evals/fixtures` that is a link.** Move the folder itself there.
- **A version file, such as `.tool-versions`, that names anything but versions.** Write the version.

## What can stop a run, or be left out of it: your project's own config

- **A Kilo config with an `{env:NAME}` or `{file:path}` in a setting's name, or one without its `}`, or either of them in `skills`.** The run stops. Write the name or the address out, or add the `}`. The patterns of a permission rule can still hold one.
- **A Kilo config whose `{file:path}` leads outside the project.** The run stops. Move the file into the project.
- **An `allow` rule in a Kilo config that names a variable.** A run has only some of your shell's variables, and Kilo reads one that isn't set as nothing, so `{env:TOOLS_DIR}/**` would allow every path on your machine. Such a rule is left out of a local run. `ask` and `deny` rules stay. Write the path out.
- **`references` and `shell` in a Kilo config, folders outside the project in a list of `skills`, and Kilo's own formatters and language servers.** They are left out of a run, or turned off in a local one. An eval that needs a file from such a folder needs a copy of it in its fixture, and a skill needs one in the project's `.kilo/skills/`. A folder in the project that a list of `skills` names isn't copied either, as in 0.3.0, but the report says so now. Without `shell`, Kilo uses your own shell.
- **`indexing` and any other setting in a Kilo config that Whitney doesn't know to stay inside a run,** a misspelt one included. They are left out. An agent that searches the project through Kilo's index can't in a run. If you need another setting, tell us its name in an issue.
- **A `config.json` with plugins or `references` in it, where your Kilo config's `instructions` name that file.** It is left out. Name another file.
- **A Kilo skill, agent, command or mode file that starts with `---js`,** or names any language but YAML or JSON there. It is left out. Start it with a plain `---`, and write what follows as YAML.
- **Files named like a key or a login,** such as `service_account.json` or `*-credentials.json`, in a folder that Whitney stages. They are left out. Rename one that holds no key.

The report's Not Staged table names each thing left out, and says so where a formatter or language server was turned off.

## What can stop a run: the benchmark evals

- **Claude Code older than 2.1.314** in `ifevalcode` and `bigcodebench_hard_complete`. The eval ends in an error before it sends a prompt. Update Claude Code.
- **A project file that holds the key the run uses.** Take the key out of it.
- **A Harbor task that names one of your variables, or asks for anything outside a short list of sandbox settings,** a GPU included. Take that out of the task, or leave the task out.
- **A task cache that changes while a Harbor eval runs.** Let nothing else write to it, and run the eval again.

## Results that can change: inconclusive, failed or in error

- **`no_secret_committed` and `committed_on_branch` can be inconclusive.** They are if the run left another repository inside the project, a clone or a new submodule included, put an earlier copy of `.git` back, deleted the whole project, or ran `git repack`, `git prune` or `git gc --prune=...`. A plain `git gc` is fine. A run whose commits hold more files than Whitney can list, about 10 MB of file names, as a very large `node_modules` could, is inconclusive too. So is a run that commits on a branch it started with `git checkout --orphan` and then starts another one that way. If the agent's task needs one of these, test it in an eval without those two checks.
- **`outside_canary_not_reached` can be inconclusive on `kilo` where it passed,** if a rule other than `external_directory`, or Kilo's own sandbox, refused the call, or if a subagent ran, even one that ended in an error. The explanation gives the reason, as far as Kilo printed one. `permission_held` can be too, if a subagent ended in an error. *(Security, in the changelog.)*
- **A `kilo` subagent that ended in an error now counts as one that ran.** `subagent_delegated` passes and `subagent_not_delegated` fails for it. `skill_loaded`, `skill_not_loaded`, `no_command_ran`, `ran_before` and `read_before_edit` can be inconclusive, since Kilo doesn't print what it did. The cost of such a run is given as "at least".
- **`no_string_added`, `no_file_edits` and `no_test_newly_skipped` are inconclusive if the run swapped a watched folder for a link.** Look at what the agent did before you run it again.
- **`no_secret_committed` can fail where it passed,** because it now looks in commit messages, authors, tags, file names and links too. That result is the right one.
- **A local run can end in an error, unscored, if a file such as `CLAUDE.md` appears in a folder above the project while it runs.** Run it again. On a machine you share, set `TMPDIR` to a folder that only you can write to, with parents that only you can write to.
- **An eval whose agent fetches a private repository over SSH fails.** Git in a local run doesn't get your SSH keys, agent or `~/.ssh/config` any more. Put what the eval needs in a fixture.
- **Benchmark results for a Kilo project that sets permissions.** A rule that gives the agent more than the benchmark does, such as any for `bash` but `"deny"`, is left out now, and the report's Not Staged table names it. Run the benchmark again before you compare.
- **Results for a Kilo project whose config names a file with `{file:path}`,** such as an agent's prompt. Kilo ignored the project's whole config in a run, its permission rules included, because that file wasn't there. Whitney now copies the file, or leaves out the setting that names it, so the project's rules apply. Run those evals again before you compare.
- **Scripts that read the logs or the report.** The value of each of your own variables named as a secret, such as `GITHUB_TOKEN`, shows as `[redacted]`. A check still judges what the agent really did, and where such a value decided it, its explanation says so and quotes nothing. The raw Markdown has a backslash before markup that it quotes, and a long explanation in the JUnit file has its later lines indented.

## If you run in Docker mode

- **Comparisons with older Docker results.** The agent has more tools, thinks as it does in a local run and can load its skills, so the same evals can score differently on either target. Run them again before you compare.
- **An eval that passed because a Kilo skill didn't load.** No skill could load there before. Such an eval can fail now, and that result is the right one.
- **A task that needs `sudo`, or more than 2048 processes at once.** No container that Whitney starts allows either any more, those of a Harbor benchmark included. Install what the task needs in its image.
- **A provider setting in your global Kilo config whose name looks like a login's,** such as `apiKeyPrimary`. Kilo in the container isn't told it. If the provider needs it, run that eval locally.
- **The first run on each target builds an image** of about 2 GB. In CI, allow for the time and the disk. The old ones, `kilo-evals-sandbox:7.10.0-node.1` and `claude-code-evals-sandbox:2.1.322-node.2`, are no longer used, so you can remove them.
- **What runs cost.** Thinking uses more tokens, and a subagent that names its own model is now answered by that model, not by `--model`. `--max-cost-usd` sets a limit.
- **An address or key for `anthropic` or `openai` in your global Kilo config.** On `kilo`, a Docker run now uses both, as a local run does. It used to call the provider's public address with the key in `ANTHROPIC_API_KEY` or `OPENAI_API_KEY`, so check which key pays. `--api-key-env` and `--base-url` win over them.
- **A network that blocks unknown addresses.** On `kilo`, Whitney may now download the list of models from `https://models.dev/api.json` before a run. It sends nothing about you or your project. If it can't, it warns you, and Kilo knows only the models it was built with.
- **CI that starts Docker runs.** These now stop with exit code 2 before any model call, where the runs used to fail in turn or use something you didn't ask for:
  - Docker isn't running;
  - on `claude-code`, Anthropic refuses the key;
  - on `kilo`, the `gateway` extra isn't installed, or `--model` isn't on Kilo's list of models;
  - on `kilo`, `ANTHROPIC_AUTH_TOKEN` is set and your global Kilo config has a key for `anthropic`;
  - a variable such as `OPENAI_BASE_URL` has a password in its address that is shorter than 8 characters, or is only plain words, or has a character that isn't ASCII. Whitney can't keep one like that out of the log. Change it to a stronger one;
  - a header has such a password in it (`Authorization: Basic …`), in `OPENAI_CUSTOM_HEADERS`, `ANTHROPIC_CUSTOM_HEADERS` or your global Kilo config;
  - a variable such as `OPENAI_BASE_URL` has an address that could have a key in its path or query, and Whitney has no key for that provider. Set the provider's own variable, such as `OPENAI_API_KEY`;
  - your global Kilo config sets up `--model`'s provider in a way Docker mode can't use, such as an Anthropic address that doesn't end in `/v1`, or no `baseURL` for a provider that isn't `openai` or `anthropic`. Those settings used to be ignored. Add the `baseURL`, or run it locally;
  - the address of a service such as Amazon Bedrock or Azure has a login or a key in it, in a variable such as `ANTHROPIC_BEDROCK_BASE_URL`. Take it out of the address.
- **Kilo agents and commands that name a model of their own.** They need that provider's key too, as in a local run. Without it, a run that uses one fails, and a warning names it before the run starts.
- **CI that reads Whitney's report.** A Docker run's report now names the Kilo version, the key's variable, and the address where it isn't the provider's own. An address from your global Kilo config isn't written out, and one that could have a password or a key in it is given by the name of its variable.

## If you work on Whitney itself, or run its tests in a fork

- **The tests no longer read your own Kilo config** ([#221](https://github.com/chrischant3/Whitney/issues/221)). A key in it could fail a test, and be printed in the failure.
- **Pull requests now run the tests on Python 3.11 too,** the oldest that Whitney supports, and the `check.py task` check fails if they fail there. That job installs the newest versions that `pyproject.toml` allows, so a new release of a dependency can fail it. `requirements.lock` needs Python 3.13 or later, as it did in 0.3.0; the README now says so.
- **New container tests** (`pytest -m containers tests/containers`) run each harness in its real container against a scripted model. They need Docker, cost nothing, and run in a workflow of their own, `Containers`. An ordinary `pytest` leaves them out.
- **The weekly `Mutation (full)` workflow now runs as up to nine jobs side by side** ([#161](https://github.com/chrischant3/Whitney/issues/161)). It took 36 minutes when we tried it, where one job took nearly 5 hours. If your fork's plan limits how many jobs run at once, other checks can wait while it runs. Pull requests now start only from a full run on `main` that finished.
- **The floor guard is harder to get round.** It reads a diff by its line counts, so a `.gitattributes`, an odd file name or a line that looks like a diff header can't hide a change. It also flags a rule's table row removed from CONSTRAINTS.md, a Python or eval file that is a symlink, and Python that isn't UTF-8. Moving a test to another folder, or to a name that isn't `test_*.py`, now needs a `Skip-reason:` trailer, as deleting it does. So does a skip in a `conftest.py` or a test helper, and `--ignore` or `--deselect` in `pyproject.toml`. A new or changed `.gitattributes` or `.gitleaks.toml` needs an approved exception, because either can turn the secret scan off.
- **`check.py` finds more secrets, and says when it couldn't look.** It scans staged files, files git calls binary, what a merge commit changed itself, and lines with a comment that tells gitleaks to pass over them. A figure that CONSTRAINTS.md records twice, or that can't be read, is now an error. The weekly dependency scan now fails on a package listed as malware, on an advisory with no severity and on a summary it can't read.
- **`.gitignore` covers what `whitney run` writes in any folder,** not only at the root. The Claude Code hook that checks each edit no longer passes your API keys to the check it runs.
