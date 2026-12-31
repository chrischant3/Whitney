# Where Kilo loads instructions from

**Draft from the T2 spike.** Kilo CLI 7.8.18 in Docker, 2026-11-02, one run per location. Re-run [`spikes/load_order.py`](../spikes/load_order.py) after any Kilo upgrade. The skill, agent and command folders were added on 2026-11-06 from Phase 5 Task 16 ([below](#skills-agents-and-commands)); re-run [`spikes/skill_agent_shapes.py`](../spikes/skill_agent_shapes.py) for those. The rules folders, skills above the project and `instructions` globs were added the same day from Phase 5 Task 8 ([below](#rules-skill-folders-and-instructions-globs)). Nested `AGENTS.md` files were added on 2026-11-13 from the later plan's Task 48 ([below](#nested-agentsmd-the-instruction-hierarchy)).

## How this was tested

Each sample puts a unique token in one candidate location. Kilo's model calls go through Inspect's agent bridge, so the Inspect log holds the exact prompt Kilo sent. The check is whether the token appears in that prompt. This doesn't depend on whether the model obeys the instruction, only on whether Kilo loaded it.

```sh
inspect eval spikes/load_order.py --model kilo/anthropic/claude-haiku-4.5 -T model=anthropic/claude-haiku-4-5 --max-samples 2
```

## Results

| Location | Loaded? |
|---|---|
| `AGENTS.md` at the project root | **yes** |
| `.kilo/AGENTS.md`, not referenced anywhere | **no** |
| `.kilo/AGENTS.md` listed in `"instructions"` in the project `kilo.jsonc` | **yes** |
| Any file listed in `"instructions"` in the project `kilo.jsonc` | **yes** |
| `.kilo/kilo.jsonc` (config inside `.kilo/`) with `"instructions": ["team-rules.md"]` | **yes**; the path resolved from the project root |
| `~/.config/kilo/AGENTS.md` (global) | **yes** |

**Kilo 7.10.0 gives the same results (2026-12-22, #166).** `spikes/load_order.py`'s samples ran again in the updated Docker image, with Inspect's `mockllm` answering, so no real model was called, and every row above came out the same. The skill, agent, command and rules folders below weren't re-checked on 7.10.0.

## What this means for the template

**Decision (2026-11-02): option 1, `AGENTS.md` at the project root.** Teams edit this file to add their own instructions, so the static check (T5) makes sure the core rule is still there.

The proposal puts the rules at `template/.kilo/AGENTS.md`. On its own, **that file would be silently ignored.** Two layouts work:

1. **`AGENTS.md` at the project root.** Kilo picks it up automatically, and other tools that read `AGENTS.md` do too. The downside is that teams often already have their own root `AGENTS.md`, which would clash with the template's.
2. **Keep `.kilo/AGENTS.md` and list it in `kilo.jsonc`** with `"instructions": [".kilo/AGENTS.md"]`. This keeps the template self-contained under `.kilo/` and leaves the root `AGENTS.md` free for the team. The downside is that it depends on the config being present; delete or replace `kilo.jsonc` and the rules silently stop loading.

The static check in T5 should guard whichever layout is chosen. With option 2, it should fail if `.kilo/AGENTS.md` exists but isn't listed in `instructions`.

## Skills, agents and commands

**From Phase 5 Task 16.** Kilo CLI 7.8.18 on the host, 2026-11-06, under Whitney's local isolation (temporary HOME, `--pure`, the `KILO_CONFIG` overlay). Full write-up in [spike-findings.md](spike-findings.md#phase-5-task-16-skills-subagents---agent-and---command-2026-11-06).

### How this was tested

The same token method, without the bridge. Each candidate folder holds one skill, agent or command with its own name and a marker made from that name. Kilo's own listing, run in the same isolated environment as a Whitney run, says which it found: `kilo debug skill --pure` for skills, and the `agent` and `command` keys of `kilo debug config --pure` for agents and commands. None of these calls a model. A model run then asked for four of the skills by name, and each `skill` call returned its marker. The home folders are inside the temporary HOME, never the user's own.

```sh
.venv/bin/python spikes/skill_agent_shapes.py --out /tmp/whitney-captures --case skill-folders-listing --case agent-command-folders-listing
```

### Results

| Folder | Skills (`<name>/SKILL.md`) | Agents (`<name>.md`) | Commands (`<name>.md`) |
|---|---|---|---|
| `.kilo/skills/`, `.kilo/agents/`, `.kilo/commands/` | **yes** | **yes** | **yes** |
| `.kilo/skill/`, `.kilo/agent/`, `.kilo/command/` (singular) | **yes** | **yes** | **yes** |
| `.kilocode/skills/`, `.kilocode/agents/`, `.kilocode/commands/` | **yes** | **yes** | **yes** |
| `.kilocode/skill/`, `.kilocode/agent/` (singular) | **yes** | **yes** | not tested |
| `.claude/skills/`, `.claude/agents/`, `.claude/commands/` | **yes** | no | no |
| `.agents/skills/` | **yes** | not tested | not tested |
| `.opencode/skills/`, `.opencode/agents/`, `.opencode/commands/` | no | no | no |
| `~/.config/kilo/skills/`, `~/.config/kilo/agents/`, `~/.config/kilo/commands/` | **yes** | **yes** | **yes** |
| `~/.kilo/skills/`, `~/.kilo/agents/` | **yes** | **yes** | not tested |
| `~/.kilocode/skills/` | **yes** | not tested | not tested |
| `~/.claude/skills/`, `~/.claude/agents/`, `~/.claude/commands/` | **yes** | no | no |
| `~/.agents/skills/` | **yes** | not tested | not tested |

The skill listing also holds Kilo's built-in skill `kilo-config`. To check a single agent, `kilo debug agent <name> --pure` prints its resolved settings, including `mode`.

### What this means for Whitney

- Skills, agents and commands load under Whitney's isolation, so milestone B can go ahead.
- The temporary HOME keeps the user's own skill, agent and command folders out of a run, including `~/.claude/skills/`, which Kilo would otherwise read.
- Whitney stages the asset folders of `.kilo/` and `.kilocode/`, and since Phase 5 Task 8 the skills in `.claude/skills/` and `.agents/skills/` too ([below](#rules-skill-folders-and-instructions-globs)).

## Rules, skill folders and instructions globs

**From Phase 5 Task 8.** Kilo CLI 7.8.18 on the host, 2026-11-06. Each check ran in a scratch project with a throwaway HOME, so the user's own Kilo folders stayed out, and with `--pure`. None of these commands calls a model.

### How this was tested

`kilo debug config --pure` prints the resolved config. Its `instructions` key lists every rules file Kilo will load, as absolute paths, so it shows which rules files Kilo found. `kilo debug skill --pure` lists every skill Kilo found, with its `location`. For each case the scratch project held one marker file per candidate location, and the commands were run from the project folder:

```sh
env -i PATH=/opt/homebrew/bin:/usr/bin:/bin HOME=$SCRATCH/home XDG_CONFIG_HOME=$SCRATCH/home/.config \
  XDG_DATA_HOME=$SCRATCH/home/.local/share XDG_CACHE_HOME=$SCRATCH/home/.cache XDG_STATE_HOME=$SCRATCH/home/.local/state \
  kilo debug config --pure | jq '.instructions'
# the same with `kilo debug skill --pure | jq '.[].location'`
```

### Rules

| File in the project | Loaded? |
|---|---|
| `.kilo/rules/<name>.md`, `.kilocode/rules/<name>.md` | **yes**, without any `instructions` entry |
| `.kilocode/rules/.hidden.md` | **yes** |
| `.kilo/rules/nested/<name>.md`, `.kilocode/rules/nested/<name>.md` | no |
| `.kilocode/rules/notes.txt`, `.kilo/rules/K.MD` | no: only names ending in lowercase `.md` |
| `.kilocode/rules/linked.md`, a symlink to a file | no |
| `.kilo/rules/same.md` and `.kilocode/rules/same.md` | only the `.kilo/` one: Kilo keeps the first file of each name |
| `.kilo/rules-code/`, `.kilocode/rules-code/`, `.kilocode/rules-architect/` (`*.md` in them) | **yes**, all of them, whatever the agent |
| `.kilocoderules`, `.kilocoderules-code` (files at the project root) | **yes** |
| `.kilo/rules/`, `.kilocode/rules/` in a folder above the project | no, in each of the three layouts below |

Kilo's bundled code gives the full list: the folders `.kilo/rules` and `.kilocode/rules`, a `rules-<mode>` folder in each for the modes `code`, `architect`, `ask`, `debug` and `orchestrator`, and the files `.kilocoderules` and `.kilocoderules-<mode>`, all in the working folder only. The same code also turns workflows into commands and `.kilocodemodes` into agents ([below](#workflows-and-custom-modes)).

**What Whitney does:** the Kilo loader stages every one of these rules files that Kilo loads (`project_files.KILO_RULE_DIRS` and `KILO_LEGACY_RULE_FILES`), under the same safety rules as everything else. It stages both `same.md` files, and Kilo, reading the staged copy, again keeps only the `.kilo/` one.

### Workflows and custom modes

Read from `kilo debug config --pure`, keys `command` and `agent`:

| File in the project | What Kilo makes of it |
|---|---|
| `.kilo/workflows/<name>.md`, `.kilocode/workflows/<name>.md` | a command named `<name>`, the file's text as its template |
| `.kilo/workflows/.hidden.md` | a command, `.hidden` |
| `.kilo/workflows/nested/<name>.md`, `.kilo/workflows/notes.txt`, `.kilo/workflows/UP.MD` | nothing |
| the same name in both folders | only the `.kilo/` one |
| `.kilocodemodes` (YAML, `customModes:` with `slug`, `name`, `roleDefinition`, `groups`) | an agent per mode, named by its `slug`, `mode: primary`, `roleDefinition` as its prompt, and permissions from `groups` (`groups: [read]` gave `read: allow`, `edit`, `bash` and `mcp` `deny`) |

**What Whitney does:** the Kilo loader stages the `.md` files directly in both workflows folders and a root `.kilocodemodes` (`KILO_WORKFLOW_DIRS`, `KILO_MODES_FILE`), under the same safety rules.

### `skills.paths`

With `"skills": {"paths": ["./my-skills", "<a folder outside the project>"]}` in `kilo.jsonc`, `kilo debug skill --pure` listed the skill in `./my-skills/`. The outside folder's skill wasn't listed in this run, but the key can name any folder on the machine. **What Whitney does:** the Kilo loader strips `skills.paths` and `skills.urls` from each staged config, as it strips the connection keys, and the report's "Not Staged" table names each as `<config>: skills.paths` or `<config>: skills.urls`, never the address itself. An empty `urls` is left as it is. Kilo also takes `skills` as a list of folders and web addresses; the loader then strips those outside the project and those that are web addresses, and names `<config>: skills` once, with a reason that says which it stripped (outside folders, web addresses, or both). It names it too if the list has a folder in the project that isn't staged, since the run then has the setting and not the skills (on 7.8.28 and 7.11.3 the model was offered such a skill in the project itself, and not in the staged copy, 2026-12-26). A copy in `.kilo/skills/` is staged. `shell`, and each `formatter` or `lsp` entry with a `command`, is stripped and named too, since Kilo would run it.

### `references`

`"references": {"notes": "<a folder>"}` in `kilo.jsonc`, or `reference`, gives the agent more folders or git repositories to read. On Kilo 7.8.28 and 7.11.3, run offline on 2026-12-26 against a scripted model, the agent read a file in a folder outside the project named there without being asked, unless the config had an `external_directory` rule of its own, which won. Without the setting the same read was asked about. **What Whitney does:** the Kilo loader strips both names from each staged config and the "Not Staged" table names them, so a run measures the project's permission rules and not this way round them.

### A config that Kilo ignores

Kilo 7.8.27, 7.8.28, 7.10.0 and 7.11.3 ignore some project configs as a whole, `permission` rules included, and `kilo run` prints nothing about it. Only that file is ignored: a second config and an agent's `.md` file stay in force. It's the same for `kilo.jsonc` and `kilo.json`, at the root, in `.kilo/` and in `.kilocode/`.

| In the file | What Kilo does with the file |
|---|---|
| `{env:NAME}` anywhere but an MCP server's `headers`, whether the variable is set or not. In `mcp` too: a local server's `command` and `environment`, a remote server's `url` | ignores it |
| `{file:path}` that leads outside the project, through a symlink too, or to a file in it that doesn't exist. A space beside the path counts as part of it. Kilo looks for a quote, a backslash or a control character in it as JSON escapes it (`a\\b.md` for `a\b.md`), so it doesn't find a file with one in its name | ignores it |
| broken JSON, a permission value it doesn't know (`"edit": "never"`), or a value of the wrong type (`"agent": "x"`, `"provider": "x"`, `"mcp": null`) | ignores it |
| `{env:NAME}` or an outside `{file:path}` in an MCP server's `headers` | keeps the file: it drops only the one MCP server whose `headers` hold the reference, and keeps the rest of the config, under both `mcp` and `mcp.servers` |
| `~/` at the start of a `{file:path}` or another path | expands `~/` to the home folder only; a bare `~` and `~name` stay literal paths |
| `{file:path}` to a file outside the project, but in the git repository that the project is a folder of | keeps it |
| `{file:path}` to a file that exists in the project, whether a letter such as `ü` in its name is written as itself or as `\u00fc`, either reference in a comment, a trailing comma, or a setting it doesn't know | keeps it |

Seen offline on 2026-12-26 and 2026-12-27 with `kilo debug config`, on 7.8.28 and 7.11.3, and on 7.8.27 and 7.10.0 for 98 cases, which came out the same on both. Those two alone were tried for `.kilocode/`, a local server's `headers`, a symlink, a space or another such character in a path, the types of the settings Whitney leaves out, and a project in a folder of a repository. Also run against a scripted model: a project with `"bash": "deny"` and `"apiKey": "{env:TEAM_KEY}"` under `provider` let the agent run a command. Without the `apiKey` it had no shell. To ask Kilo about your own project, run `kilo debug config --print-logs --log-level WARN` in it: it prints `skipped config due to error` with the file's name. **What Whitney does:** the loader strips `provider`, and an `allow` rule with a variable, so Kilo reads the staged copy and its rules hold there. The report says above its tables that Kilo ignores the project's own file, and for which settings, and `whitney run` and `whitney validate` warn of it (`project_files.ignored_by_kilo`). They go by the first two rows of the table, and also warn of a `provider`, `mcp`, `reference`, `references`, `indexing`, `server`, `enterprise` or `retention` that isn't an object. Since this release they warn of more shapes that make Kilo ignore the whole file too: an MCP server written another tool's way (a `command` that is a string, a `type` of `stdio`, `http` or `sse`, an `enabled` that isn't a boolean, or a `url` with no `type`), a `plugin` that isn't a list of strings, an `enabled_providers` or `disabled_providers` that isn't an array, a `formatter` or `lsp` entry whose `command` isn't a list, and a provider whose `models` aren't an object. They don't warn of any other value of the wrong type in what is left out, such as `"shell": {}` or a provider that is a number, of a non-dict MCP server value or a header of the wrong shape that holds no reference, of a `formatter` or `lsp` entry with no `command` at all, or of a `{file:path}` without its `}` there. The staged copy would be ignored too if it named a file that isn't staged. So the loader strips the setting that names one, and the "Not Staged" table names both, unless Kilo can't read that file in the project either.

### Settings that reach a server, and settings Whitney doesn't know

Seen on Kilo 7.8.28 and 7.11.3, run offline on 2026-12-26 against a scripted model and a stand-in server:

| In the project | What Kilo does with it |
|---|---|
| `indexing` in `kilo.jsonc` | connects to the servers it names, for the index and for the embeddings that go in it. With `kilo` as its provider, 7.8.28 sent the user's Kilo key to the address in the project's setting; 7.11.3 ignored that address |
| `plugins`, the newer name of `plugin` | runs the files it names, with `--pure` too |
| `agents`, `commands`, `snapshots` and other newer names | takes them for `agent`, `command`, `snapshot` and so on |
| `permissions`, a list in the newer form | skips the whole file |
| `retention`, `remote_control` | nothing: it reads these from the user's own config only |
| a setting it doesn't know | nothing |
| `config.json` at the root, in `.kilo/` or in `.kilocode/` | uses `plugin`, `plugins`, `reference` and `references` from it, and nothing else that was tried: not `mcp`, `formatter`, `lsp`, `skills`, `instructions`, `provider`, `shell`, `indexing` or `permissions` |
| `config.json` in a folder above the project, in `src/` or in `.opencode/` | nothing |

**What Whitney does:** the Kilo loader keeps the settings in `project_files.STAGED_CONFIG_KEYS`, which are those of the two releases that stay inside a run, under both names. It strips every other, and the "Not Staged" table names each but the connection keys, so that a setting a later Kilo brings isn't staged before someone has looked at what it does. A `config.json` that sets one of the four is left out if the config's `instructions` name it, and nothing else brings one into a run. A fixture or a variant that has any of these is refused, except that a setting Whitney doesn't know may hold a number, `true`, `false` or a single word.

### Web addresses in `skills` and `instructions`

Kilo 7.8.28 and 7.11.3 fetch a web address in `skills.urls`, in a list of `skills` or in `instructions` when a run starts, and use what comes back as a skill or as instructions (run offline on 2026-12-26 against a stand-in server, which was asked for `<address>/index.json` for skills). **What Whitney does:** a project's own web addresses in `instructions` stay in the staged config, since they are instructions and not code, so a result can change when the server's answer does; Whitney doesn't see that answer, so list only addresses you trust in a project you run. But a web address in `skills.urls` or in a list of `skills` is now stripped from the staged config and named under Not Staged (as `skills.urls` or `skills`), since Whitney can't check what Kilo fetches from there and may run as a skill; copy a skill into `.kilo/skills/` to test it. A fixture that has a web address in `skills` or `instructions` is refused, and so is a variant that names a server the project doesn't. Kilo also puts a file's text in place of a `{file:path}` in `skills`, which would hide the address, so that is refused in a project too.

### Frontmatter that names a language

A file's frontmatter opens with `---`, which some Kilo versions let a language name follow, and then handle the frontmatter in that language — in one case as something other than inert data, before the first model call and whatever the permissions say. Which versions and languages, and what each does, are kept in the maintainer's private notes rather than here, so the repository doesn't carry the details of that route.

**What Whitney does:** the Kilo loader stages a skill, agent, command or mode file only when its opening `---` is bare or names YAML or JSON. It leaves out one that names any other language, and the "Not Staged" table names it. A fixture that has one is refused. The decision is made in `project_files`, not in Kilo, so it holds on every version. The `claude-code` loader stages the file, since Claude Code does not read frontmatter this way.

### Skill folders

`.claude/skills/<name>/SKILL.md` and `.agents/skills/<name>/SKILL.md` in the project are listed by `kilo debug skill`, as in Task 16. In a folder above the project:

| Layout | Skills from `.claude/skills/` and `.agents/skills/` above? |
|---|---|
| The project is a git repository | no |
| No git repository anywhere | no |
| The project is a plain folder inside a git repository that starts above it | **yes**, from each folder up to the repository root |
| The same, with `GIT_CEILING_DIRECTORIES` set to the folder above the project, as Whitney sets it | **yes**: Kilo doesn't use it |

**What Whitney does:** the Kilo loader stages both skill folders. A scenario whose setup has no `git_init` runs in a project that isn't a repository, so `check_no_inherited_instructions` refuses a run with `.claude/skills/` or `.agents/skills/` in a folder above the project when that folder, or one above it, holds a `.git`. Without one, Kilo has no worktree root to walk up to and reads none of them (the second row above), and refusing would only stop users whose TMPDIR is under a HOME holding `~/.claude/skills/`. `.kilo/`, `.kilocode/` and `.claude/CLAUDE.md` above the project are still refused wherever they are.

### Instructions globs

`kilo debug config` prints `instructions` patterns as written, not expanded, so it can't show which files a pattern matches. Kilo's bundled code shows how it expands them: a relative pattern is matched with node-glob, with the options `dot: true`, `follow: false` and `nodir: true`, in the working folder and each folder above it up to the git worktree root. A staged project is its own root, so only the project counts. To see what that matches, the same patterns ran through node-glob 13.0.6 (the copy bundled with npm, called with those options) and through Python's `Path.glob`, on one tree:

| Pattern | Kilo's glob | `Path.glob` before Task 8 |
|---|---|---|
| `rules/*.md` | `.md` files directly in `rules/`, dot files included | the same, but case-sensitive |
| `rules/**/*.md` | every `.md` file under `rules/`, at any depth, `rules/a.md` included | the same, but case-sensitive |
| `**/*.md` | every `.md` file in the project, in dot folders too | the same, but case-sensitive |
| `rules/**` | every file under `rules/` | the same on Python 3.13 and later; folders only on 3.11 and 3.12 |
| `rules/{a,x}.*` | `rules/a.md` and `rules/x.txt` | nothing: no brace expansion |
| `RULES/*.MD` on macOS | `rules/a.md` and the other `.md` files: names match whatever their case | `rules/UPPER.MD` only |
| `rules/!(a).md`, `rules/{1..3}.md` | extglob and range syntax | nothing |
| `**` through a symlinked folder | not followed | not followed |

On Linux, node-glob matches case-sensitively. **What Whitney does:** it expands `*`, `?`, `**`, `[...]`, `[!...]` and `{a,b}` as node-glob does, with case-blind names on macOS and Windows (`project_files._instruction_matches`), and refuses a pattern with any other glob syntax, naming it. The tests in `tests/test_project_files.py` pin each row. Whitney still leaves out what its safety rules leave out (`.env` files, symlinks, `node_modules/` and the other excluded folders), and the evals path. Kilo reads those, but the staged copy never holds them.

## Nested AGENTS.md (the instruction hierarchy)

**From the later plan's Task 48.** Kilo 7.8.27 on the host, 2026-11-13, through the Kilo Gateway, every model request captured in full by the spike's logging proxy; seven runs on Haiku. Claude Code from its docs, then 2.1.355 on the host, 2026-12-22, captured the same way in fourteen runs. Full write-up, with each case's capture, in [spike-findings.md](spike-findings.md#later-task-48-the-instruction-hierarchy-nested-agentsmd-2026-11-13).

### Kilo

| File | When it reaches the model | Where |
|---|---|---|
| `AGENTS.md` in the launch folder | at launch | system prompt, under `Instructions from: <absolute path>` |
| `AGENTS.md` in each folder above the launch folder, up to the git root | at launch | system prompt, after the launch folder's: **nearest first** |
| The same, with no git repository | never: only the launch folder's own file loaded | |
| `AGENTS.md` above the git root (a parent folder of the project) | never | |
| `AGENTS.md` in a subfolder of the launch folder | when the agent reads a file in that subfolder with the `read` tool; not when it writes one there | appended to that `read` result in a `<system-reminder>`, under `Instructions from: <absolute path>`; it stays in the history from then on |
| Several unloaded `AGENTS.md` between the file read and the launch folder (`sub/deep/notes.txt`) | the same read | one `<system-reminder>`, **nearest first** (`sub/deep/`, then `sub/`) |
| A subfolder's `AGENTS.md` already loaded | not sent again on a later read there | |

The system prompt doesn't change when a nested file loads. Kilo's stream records each lazy load: the `read` event's `part.state.metadata.loaded` lists the paths it loaded. In each run where a nearer file's conflicting rule reached the model, the model followed it; where it didn't reach it (a write with no read), the model followed the root's.

### Claude Code

From the [memory docs](https://code.claude.com/docs/en/memory.md), read 2026-11-13. Fourteen captured runs on Claude Code 2.1.355 (2026-12-22, `spikes/claude_code_hierarchy.py`) agreed with every row marked "seen":

| File | When it loads | Order | Captured |
|---|---|---|---|
| `CLAUDE.md`, `CLAUDE.local.md` in the launch folder and every folder above it | at launch | from the filesystem root down: the nearest is read **last**; `CLAUDE.local.md` after `CLAUDE.md` in each folder | seen for `CLAUDE.md`, above the git root too |
| `AGENTS.md`, `.claude/AGENTS.md` in the launch folder and above, when none of the three `CLAUDE.md` files is there or above | at launch | not stated in the docs; captured: the nearest **last** | seen for `AGENTS.md`, above the git root and with no git |
| `CLAUDE.md`, `CLAUDE.local.md` in a subfolder | once Claude reads, writes or edits a file there; a Bash `cat` or `head` of one file counts as a read | not stated | seen for `CLAUDE.md` on a read, a write and a `cat`; on a write it arrives after the file is written |
| `AGENTS.md` in a subfolder that has none of the three `CLAUDE.md` files | when Claude opens a file there with the Read tool, and only if the launch folder and those above have no `CLAUDE.md` file either | not stated in the docs; captured: the nearest **last** | seen: loaded on a Read, not on a write or a `cat` |
| A nested `CLAUDE.md` after `/compact` | loads again on demand | | not tried |

The docs say contradicting instructions may be resolved "arbitrarily"; they give an order, not a precedence. In the captured runs the nearer rule won whenever it reached the model before the agent wrote.

**Where they sit in the request** (captured): the files loaded at launch are in one `<system-reminder>` in the first user message, each under `Contents of <absolute path>`, not in the system prompt. A file loaded later is added to the end of the tool result that loaded it, in a `<system-reminder>`; files loaded by the same read share one.

### The two side by side

- At launch Kilo puts the nearest file **first**, in the system prompt; Claude Code puts it **last**, in the first user message.
- Kilo stops at the git root (and, without git, at the launch folder); Claude Code goes on above it (its docs say to the filesystem root), which is why `check_no_inherited_instructions` refuses these files above a project.
- Both load a subfolder's file only once the agent works there. On Kilo, writing a file there isn't enough; on Claude Code a write loads a nested `CLAUDE.md`, after the file is written, and only the Read tool loads a nested `AGENTS.md`.

**What Whitney does:** neither loader stages a nested `AGENTS.md`, `CLAUDE.md` or `CLAUDE.local.md`, and the report's "Not Staged" table doesn't name them. A run always starts at the staged project's root. The follow-on task (Task 62 in [tasks/plan-later.md](../tasks/plan-later.md)) would stage them and let an eval name one as its `source`.

## Not yet tested

- **Precedence when several sources conflict.** Kilo's docs rank: agent prompt > project `instructions` > root `AGENTS.md` > global `instructions`. Only nested `AGENTS.md` files against each other have been tried ([above](#nested-agentsmd-the-instruction-hierarchy)); the other sources haven't.
- Nested `CLAUDE.md`, `CONTEXT.md` and `.kilo/rules/` on Kilo, and a nested file loaded by a `bash` read, `grep`, `glob` or an edit. Per-directory `AGENTS.md` loaded by the `read` tool was tested in Task 48 ([above](#nested-agentsmd-the-instruction-hierarchy)).
- Whether the VS Code extension resolves the same files. That's T9.
- Agents and commands in folders above a staged project. Skills above it were checked in Task 8 ([above](#rules-skill-folders-and-instructions-globs)); `check_no_inherited_instructions` refuses a run with `.kilo/` or `.kilocode/` above the project, and with `.claude/skills/` or `.agents/skills/` above it inside a git repository ([above](#rules-skill-folders-and-instructions-globs)).

## Claude Code

Claude Code's own [memory docs](https://code.claude.com/docs/en/memory.md) (read 2026-11-11) give its order. It loads the root `CLAUDE.md`, `.claude/CLAUDE.md` and `CLAUDE.local.md` together, from the working folder and every folder above it. It reads `AGENTS.md` and `.claude/AGENTS.md` only when none of those three is there. A spike on 2026-11-11 with Claude Code 2.1.322 agreed (`docs/spike-findings.md`).

**What Whitney does:** the `claude-code` loader copies the files Claude Code would read, under their own names, but never `CLAUDE.local.md` ([adding-tests.md](adding-tests.md)). Whether `AGENTS.md` is copied depends only on the root `CLAUDE.md` and `.claude/CLAUDE.md`: `CLAUDE.local.md` is personal and not committed, so a run in CI or on another machine wouldn't have it. `check_no_inherited_instructions` refuses a run with any of these files in a folder above the project.

### Imports

A `CLAUDE.md`, `.claude/CLAUDE.md` or `AGENTS.md` can import other files with `@path`. Claude Code's memory docs (read 2026-11-12) and a run on 2.1.322 agree ([spike-findings.md](spike-findings.md#phase-5-task-31-follow-up-gateway-base-url-and-claudemd-imports-2026-11-12)):

- A relative path is read from the folder of the file holding the import: `@../docs/x.md` in `.claude/CLAUDE.md` is `docs/x.md`. Claude Code allows an absolute path; Whitney leaves an absolute import of a file inside the project out of a run and names it, because the staged copy of the importing file still names the original path, which is outside the run's temporary project. Write such an import as a relative path.
- An imported file's own imports are followed, to four hops; the fifth isn't sent.
- An `@path` in a code span or a fenced block isn't followed. A backslash escapes a space in the path; a quoted path isn't an import.
- Block-level HTML comments (`<!-- … -->`) are stripped before the text is sent.
- A file over 4 MiB is skipped, and each import counts as a file.
- An import outside the project (`@~/…`, `@../…` past the project, an absolute path elsewhere) is external, and loads only once a person approves it. `claude -p` in a fresh HOME, as Whitney runs it, never has, so it isn't sent.
- In the run, an imported `.env` file wasn't sent, and a symlink inside the project was. Claude Code's docs also offer a `CLAUDE.md` that is a symlink to `AGENTS.md` as a way to share one file; Whitney doesn't stage symlinks, so for a Whitney run use a `CLAUDE.md` holding `@AGENTS.md` instead.

Neither the docs nor a run settle these, so the loader assumes, and may differ from Claude Code:

- **Fences** are read the CommonMark way: three or more backticks or tildes, indented at most three spaces, closed only by a line of the same character at least as long with nothing after it. A fence never closed runs to the end of the file.
- **An import inside a block-level HTML comment** isn't followed, since the comment is stripped; the docs don't say whether imports are expanded before or after. An HTML comment inside a line (`text <!-- @x.md -->`) is read like other text.
- **An indented code block** (four spaces) is read like other text, so an `@path` in one is followed. Not checked against Claude Code.
- **Punctuation after a path**, as in `@AGENTS.md.`, is part of the path, so that import names a file `AGENTS.md.`, which isn't there, and is passed over. Not checked against Claude Code, which may strip it.
- **A missing file or a folder** named by an import is passed over silently, as Claude Code is believed to do (nothing is there to read). `whitney validate` doesn't warn about it yet (a follow-up under Task 31).

**What Whitney does:** the `claude-code` loader stages each file an instruction file imports, and their imports, to four hops, under their own names, so a `CLAUDE.md` that is just `@AGENTS.md` reaches a run with `AGENTS.md` beside it. An import only ever adds a file: it never stages, or changes, a file the harness reads as its own configuration, and the run's `.claude/settings.json` is always the loader's cut-down copy (or none). These imports are left out, and the report's "Not Staged" table names each as `<file>: @<path>` with the reason:

| Import of | Why it is left out |
|---|---|
| a file outside the project | Claude Code loads it only once a person approves external imports, which a run never has |
| anything under a `.claude/` folder, at the root or deeper (`sub/.claude/`), but its `CLAUDE.md`, `AGENTS.md`, `skills/`, `agents/` and Markdown files directly in it: so `settings.json`, `settings.local.json`, `commands/`, `hooks/`, `rules/`, `output-styles/` and anything else; any `.mcp.json`; and anything under a `.claude-plugin/` folder | Claude Code reads these as configuration (settings, hooks, commands, MCP servers), and a run uses `--setting-sources project`, so a staged copy would take effect on the machine running the eval |
| anything under `.git/` | never staged |
| a `CLAUDE.local.md` anywhere in the project | personal and not committed |
| a `.env` file, or a copy such as `.env.local` or `.env~` (but `.env.example`, `.env.sample`, `.env.template`) | never staged |
| a name that looks like a key's or a login's: `*.pem`, `*.key`, `id_rsa*`, `id_dsa*`, `id_ecdsa*`, `id_ed25519*`, `.npmrc`, `.pypirc`, `.netrc`, `.envrc`, `*.env`, `credentials*`, `*.p12`, `*.pfx`, `*.keystore`, `*.jks`, `.htpasswd`, `.dockercfg`, `kubeconfig`, `*.kubeconfig`, `*.tfvars`, `*.tfstate`, `*.tfstate.*`, `service-account*.json`, `secrets.*`, `secret.*`, `*.secret`, `.git-credentials`, `.pgpass`, `*.gpg`, `*.asc`, `token.txt`, `*.token`, `token.json`, `client_secret*.json`, `api_key.txt`, `passwords.txt`, `*_credentials.json`, `*-credentials.json`, `service_account*.json`, `serviceAccountKey.json`, `.secrets`, `.dev.vars`, `.vault-token`, `.s3cfg`, `.my.cnf`, `.terraformrc`, `_netrc`, `*.p8`, `*.ppk`, `*.ovpn`, `password.txt`, `apikey.txt`, `api-key.txt`, `access_token.txt`, a backup copy of any of these (ending `~`, `.bak`, `.old` or `.orig`), or anything under a `.ssh/`, `.docker/`, `.aws/`, `.azure/`, `.gnupg/` or `.kube/` folder anywhere in the path (any case) | **differs from Claude Code**, which would send it: a staged file is copied into the run's log. The list is a backstop, not a guarantee: a secret under any other name is copied, so keep secrets out of files an instruction file imports |
| something that isn't a regular file, such as a FIFO, a socket or a device | never read: reading one can wait for ever |
| a file over 4 MiB | Claude Code skips it too |
| a version file (`.tool-versions`, `.nvmrc`, `.node-version` and the like) that names a path or a template instead of a version, or Volta's `.volta/hooks.json` | a version manager could run what it names on the machine running the eval |

Names are compared ignoring case, as macOS's disk does, so `@.Claude/Settings.json` is left out too. An imported file is staged under its name as spelled on disk, every folder included: on macOS `@agents.md` beside `AGENTS.md` stages `AGENTS.md`, and the same file imported in two spellings, or a staged instruction file imported again in another case, is staged once. On a case-sensitive disk, such as Linux's, `@agents.md` finds no `AGENTS.md` and is passed over. The no-instructions baseline leaves out an instruction file in any spelling, so a control never keeps an imported `AGENTS.md`.

An import Claude Code would read but the loader can't stage safely stops the run, naming the file that holds the import and why: a symlink to a file, a broken symlink, a symlink to a folder, or a file inside a symlinked folder (Whitney never stages through a link), a file inside `.git/` below the root, `node_modules/` or another excluded folder in any case (`Node_Modules/`, `sub/.GIT/`), one under the evals path, or one that can't be read or isn't UTF-8. A run without it would test less than the project. A file that isn't UTF-8 stops the run when it is imported, where the same file only in `.claude/skills/` is left out and named: an instruction file's import is part of its rule set, so a run without it would be incomplete.

Imports are capped. Past **100 imported files** (`IMPORT_MAX_FILES`) or **8 MiB of imported files in all** (`IMPORT_MAX_TOTAL_BYTES`), the run stops with a message naming the cap, the count or size reached and the file whose import passed it; the loader doesn't stage some and drop the rest, since a partly staged rule set would mislead. Every staged file is copied into each sample's log, which is why there is a cap. The instruction files themselves don't count. Both numbers are the agent's choice (2026-11-12), for the maintainer to confirm (Task 31).

**A known limit: hard links.** A hard link is a second name for the same file, and nothing about it says the file lives elsewhere, so an import of a hard link to a file outside the project is staged as if it were the project's own. Git doesn't keep hard links (a clone has a plain copy), so this arises only in a working folder made on the machine running the eval. The loader doesn't refuse a file with more than one link, since ordinary files can have them. Before 2026-11-12 imported files weren't staged at all, and a `CLAUDE.md` of `@AGENTS.md` reached the run empty.

**Not staged, a known gap:** `.claude/rules/*.md`. Claude Code loads the rules there that have no `paths` field at launch, and the run sent one; the loader names `.claude/rules/` as "rest of .claude/" and stages none of it ([#87](https://github.com/chrischant3/Whitney/issues/87)).

### Skills and agents

Claude Code 2.1.322 offers the skills in the project's `.claude/skills/` and the agents in its `.claude/agents/` (`docs/spike-findings.md`, "Phase 5 Task 36"):

- A skill is a folder directly in `.claude/skills/`, offered under the folder's name. The `name` in its `SKILL.md` doesn't change that.
- An agent is a `.md` file anywhere under `.claude/agents/`, offered under the `name` in its frontmatter. A file with no `name` isn't offered.
- With `.claude/skills/` or `.claude/agents/` in the folder above the project, their skills and agents are offered only when the project isn't a git repository.

**What Whitney does:** the `claude-code` loader copies both folders, without a file that is named like a key or a login (Markdown, scripts and examples aside). Validation refuses an agent under test whose `name` isn't its file's name. A scenario whose setup has no `git_init` runs in a project that isn't a repository, so `check_no_inherited_instructions` refuses a Claude Code run with `.claude/skills/` or `.claude/agents/` above such a project.

## What each target stages, side by side

| In the project | `kilo` | `claude-code` |
|---|---|---|
| Root `AGENTS.md` | staged | staged only when there is no `CLAUDE.md` or `.claude/CLAUDE.md` |
| `AGENTS.md`, `CLAUDE.md` in a subfolder | not staged, and not named as left out; Kilo reads a subfolder's `AGENTS.md` when a file there is read ([above](#nested-agentsmd-the-instruction-hierarchy)) | not staged, and not named as left out; Claude Code reads them when the agent works there ([above](#nested-agentsmd-the-instruction-hierarchy)) |
| Root `CLAUDE.md` | staged. Whether Kilo reads it beside an `AGENTS.md` hasn't been tested here | staged, with `.claude/CLAUDE.md` |
| `kilo.jsonc`, `.kilo/rules/`, `.kilo/skills/`, `.kilo/agents/` | staged | not staged |
| `.claude/skills/` | staged | staged |
| `.claude/agents/` | not staged (Kilo doesn't read it, [above](#results-1)) | staged |
| `.claude/settings.json` | not staged | the `allow`, `ask` and `deny` lists of its `permissions` block only |
| Files a `CLAUDE.md` imports with `@path` | not staged (Kilo's import handling isn't tested here) | staged, with their own imports to four hops. Named instead: one outside the project, Claude Code configuration under any `.claude/`, any `.mcp.json` or `.claude-plugin/`, `.git/`, any `CLAUDE.local.md`, a `.env` file, a secret-looking name or folder, something that isn't a regular file, or a file over 4 MiB. Stops the run: a symlink to a file, a broken symlink, a symlink to a folder or a file inside one, a file in an excluded folder, under the evals path, unreadable or not UTF-8, or more than 100 imported files or 8 MiB in all ([above](#imports)) |
| `.claude/rules/` | not staged | not staged, though Claude Code reads it ([above](#imports)) |

[`examples/consumer`](../examples/consumer/) is laid out for both. Its skills are in `.kilo/skills/` for Kilo, with a copy in `.claude/skills/` for Claude Code; Kilo reads both. When two skills share a name, Kilo 7.8.27 loaded the `.kilo/` copy in each of the 4 runs of the recorded one-epoch run that loaded it, and the `.claude/` copy in the 2 control runs where the `.kilo/` copy was removed ([results](results/2026-11-12-claude-code-example.md#which-skill-copy-kilo-used)); for rules files and workflows Kilo keeps the `.kilo/` one too. The Kilo skill eval's baseline removes both copies, and on `kilo` its automatic trigger control removes every staged skill folder named `release-notes` in the folders Kilo reads ([adding-tests.md](adding-tests.md#testing-a-skill-or-an-agent)); re-run after that fix, the control failed both positive prompts, as it should ([results](results/2026-11-12-claude-code-example.md#the-kilo-trigger-control-re-run-after-the-fix)). Copies are matched by folder name; no Kilo run here has had a skill whose folder and `name` differ. Its `CLAUDE.md` repeats the rules of `AGENTS.md` and `.kilo/rules/data-handling.md` rather than importing them, and its Kilo baselines remove `CLAUDE.md` as well as the file under test, because the Kilo loader stages it.

## Practical notes

- Docker Desktop here has 4 GB of memory. Six Kilo sandboxes at once got the model proxy killed, so run with `--max-samples 2`.
