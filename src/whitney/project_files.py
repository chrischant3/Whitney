"""Collect safe text configuration and instruction files for eval workspaces.

There is one project loader per target: `load_project_files` for kilo and
`load_claude_code_project_files` for claude-code. `load_project_files_for`
picks between them.
"""

import fnmatch
import json
import os
import posixpath
import re
import stat
import sys
from collections import deque
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from whitney import hooks as claude_hooks
from whitney.hooks import HOOKS, HOOKS_DIR
from whitney.lines import split_lines
from whitney.static_checks import parse_jsonc
from whitney.version_managers import names_a_program

CONFIG_PATHS = (
    "kilo.jsonc",
    "kilo.json",
    ".kilo/kilo.jsonc",
    ".kilo/kilo.json",
    ".kilocode/kilo.jsonc",
    ".kilocode/kilo.json",
)
ROOT_INSTRUCTIONS = ("AGENTS.md", "CLAUDE.md", "CONTEXT.md")
KILO_ASSET_DIRS = ("agent", "agents", "command", "commands", "instructions", "mode", "modes", "skill", "skills")
KILO_CONFIG_DIRS = (".kilo", ".kilocode")
# Kilo 7.8.18 also reads these without an `instructions` entry (docs/load-order.md, "Rules" and
# "Skills, agents and commands", checked with `kilo debug config` and `kilo debug skill`), so the
# Kilo loader stages them too, or a staged project would load less than the real one. A rules
# folder counts only for the .md files directly in it, as Kilo reads it; a mode's rules load in
# every mode (kilo debug config lists them all).
KILO_RULE_MODES = ("code", "architect", "ask", "debug", "orchestrator")
KILO_RULE_DIRS = tuple(
    f"{config_dir}/{name}" for config_dir in KILO_CONFIG_DIRS for name in ("rules", *(f"rules-{mode}" for mode in KILO_RULE_MODES))
)
KILO_LEGACY_RULE_FILES = (".kilocoderules", *(f".kilocoderules-{mode}" for mode in KILO_RULE_MODES))
KILO_SKILL_DIRS = (".claude/skills", ".agents/skills")
# Kilo also turns the .md files directly in these folders into commands, and .kilocodemodes's
# modes into agents (kilo debug config, docs/load-order.md, "Workflows and custom modes").
KILO_WORKFLOW_DIRS = tuple(f"{config_dir}/workflows" for config_dir in KILO_CONFIG_DIRS)
KILO_MODES_FILE = ".kilocodemodes"
# Skills can carry fonts and images, so a file in a skill folder that isn't UTF-8 is left out and
# named in the report instead of stopping the run.
KILO_SKILL_FOLDERS = (*(f"{d}/{name}" for d in KILO_CONFIG_DIRS for name in ("skill", "skills")), *KILO_SKILL_DIRS)
NOT_UTF8_REASON = "not UTF-8 text"
# skills.paths names more skill folders, which can be anywhere on the machine, so it is stripped
# from the staged config as the connection keys are, and named in the report. Kilo takes a list too, of folders and
# web addresses (7.8.28 and 7.11.3), and then the ones outside the project are.
SKILLS_KEY, SKILL_PATHS_KEY, SKILL_URLS_KEY = "skills", "paths", "urls"
WEB_ADDRESS = ("http://", "https://")
# Kilo runs on Node, whose URL parser (the WHATWG standard, used by fetch) removes every tab, newline and
# carriage return from a URL and trims leading and trailing C0 controls and spaces before fetching. Whitney
# matches what Kilo would actually fetch, not the raw bytes: without this, a single space before the scheme
# (" https://...") or a tab inside it ("ht\ttps://...") would hide a skills web address from the strip.
URL_REMOVED = dict.fromkeys((0x09, 0x0A, 0x0D))  # tab, newline, carriage return: removed from anywhere in the string
URL_TRIMMED = "".join(map(chr, range(0x21)))  # C0 controls and space (U+0000–U+0020): trimmed from both ends
# A special scheme (http, https) may be followed by any run of `/` or `\`, or none: Node resolves `https:host`,
# `https:/host`, `https:\host` and `https:////host` all to the same host and fetches it. So the authority
# delimiter is normalised to `://` before the scheme is matched, or `https:host` would hide a fetched address.
WEB_SCHEME = re.compile(r"(?i)^(https?):[/\\]*")
SKILL_PATHS_REASON = "left out of the staged config: its folders can be outside the project"
# A skills web address (skills.urls, or one in a skills list) is left out too: a run can't fetch and check what Kilo would serve from there.
SKILL_URLS_REASON = "left out of the staged config: Whitney can't check the skills that Kilo fetches from there; copy one to .kilo/skills/ to test it"
# A skills list that holds both an outside folder and a web address is named once, with both reasons in one sentence.
SKILL_FOLDERS_AND_URLS_REASON = (
    "left out of the staged config: its folders can be outside the project, and Whitney can't check the skills that Kilo "
    "fetches from an address; copy one to .kilo/skills/ to test it"
)
SKILL_LIST_REASON = "a run doesn't have the skills in the folders it lists; copy one to .kilo/skills/ to test it"
# So are references: folders and git repositories that Kilo 7.8.28 and 7.11.3 have the agent read without asking, wherever
# they are, unless the config has a rule of its own for external_directory (seen 2026-12-26). It takes either name.
REFERENCE_KEYS = ("reference", "references")
REFERENCES_REASON = "left out of the staged config: Kilo lets the agent read what it names without asking, which can be outside the project"
UNSET_VARIABLE_REASON = "left out of the staged config: a run isn't given the variable it names, so Kilo would read it as a wider rule"
# A brace pattern such as {a,b}{c,d}... doubles with each group, so its expansion is capped.
MAX_BRACE_ALTERNATIVES = 1024
EXCLUDED_DIRS = {".git", ".venv", "__pycache__", "node_modules", ".pytest_cache", ".tox"}
SAFE_ENV_FILES = {".env.example", ".env.sample", ".env.template"}
CONNECTION_CONFIG_KEYS = {"provider", "providers", "enabled_providers", "disabled_providers", "mcp", "plugin", "plugins"}
# Kilo runs the `command` of an entry in either of these after an edit, on the machine running the eval, so
# such an entry is stripped from the staged config, and named in the report. An entry without one is kept.
COMMAND_CONFIG_KEYS = ("formatter", "lsp")
SHELL_CONFIG_KEY = "shell"  # the program Kilo starts for each bash call, which can be any file; without it, Kilo uses the user's own
COMMAND_CONFIG_REASON = "left out of the staged config: it runs a command on the machine running the eval"
# What else a staged Kilo config can hold: the settings of Kilo 7.8.28 and 7.11.3 (read in both, 2026-12-26) that neither start a program,
# connect to anything nor reach past the run, under both the older and the newer of their names. Any other is left out of a project's and
# named, since a later Kilo could have one that does. `permissions` stays: Kilo skips a config that has it, and so it does in a run.
STAGED_CONFIG_KEYS = {
    "$schema", "agent", "agents", "attachment", "attachments", "auto_collapse_reasoning", "autoshare", "autoupdate", "code_edit_display",
    "command", "commands", "commit_message", "compaction", "console", "default_agent", "experimental", "formatter",
    "hide_prompt_training_models", "instructions", "keybinds", "layout", "logLevel", "lsp", "mcp_tool_display", "media", "memory_model",
    "mode", "model", "permission", "permissions", "privacy_mode", "reasoning_display", "sandbox", "share", "shared_agent_board", "skills",
    "small_model", "snapshot", "snapshots", "subagent_depth", "subagent_model", "subagent_variant", "subagent_variant_overrides",
    "terminal_command_display", "theme", "tool_output", "tools", "tui", "username", "watcher", "web_search",
}  # fmt: skip
INDEXING_KEY = "indexing"
INDEXING_REASON = "left out of the staged config: Kilo would send the project's files, and could send your key, to the server it names"
REACHING_CONFIG_KEYS = (INDEXING_KEY, "server", "remote_control", "enterprise", "retention")  # the last is for every session on the machine
# Those of the settings left out that are objects to Kilo 7.8.27 and 7.10.0: for any other value, null too, it ignores the whole config (2026-12-27).
LEFT_OUT_OBJECTS = ("provider", "mcp", *REFERENCE_KEYS, INDEXING_KEY, "server", "enterprise", "retention")
UNKNOWN_SETTING_REASON = "left out of the staged config: it isn't a setting that Whitney knows to stay inside a run"
TURNED_OFF_REASON = "off in a local run: it has Kilo start programs from the project's folders without asking"
# Kilo 7.10.0 also takes the settings in these (`kilo debug config`). Whitney stages neither from a project, so only a fixture can bring one.
OPENCODE_CONFIG_PATHS = tuple(f"{folder}opencode.{ending}" for folder in ("", *(f"{name}/" for name in KILO_CONFIG_DIRS)) for ending in ("jsonc", "json"))
# Kilo reads these too and takes permission rules from them, which a run doesn't stage, so each present one is named as left out.
KILOCODEIGNORE = ".kilocodeignore"
OPENCODE_REASON = "Kilo also takes permission rules from it, which a run doesn't have"
# Kilo 7.8.28 and 7.11.3 also read a config.json in these folders, but use only these settings of it (seen 2026-12-26). It is an ordinary name
# for a file of the project's own, so one without them is a file like any other.
PLAIN_CONFIG_PATHS = tuple(f"{folder}config.json" for folder in ("", *(f"{name}/" for name in KILO_CONFIG_DIRS)))
PLAIN_CONFIG_KEYS = ("plugin", "plugins", *REFERENCE_KEYS, "__proto__")
KILO_MCP_FILES = tuple(f"{config_dir}/mcp.json" for config_dir in KILO_CONFIG_DIRS)
KILO_CODE_DIRS = tuple(f"{config_dir}/{name}/" for config_dir in KILO_CONFIG_DIRS for name in ("plugin", "plugins", "tool", "tools"))  # Kilo runs what's in them
KILO_SETTINGS_REASON = "Kilo reads it as settings or code, which can run a command on the machine running the eval"
# The files whose frontmatter Kilo reads. Its opening `---` can name a language: Kilo takes YAML and JSON, and runs `---js` as code as it loads
# the file, before the first model call and whatever the permissions say (7.8.27 and 7.10.0, 2026-12-27). A SKILL.md counts in any folder,
# since a config's `skills` can list any, and one of the others under any .kilo/, since Kilo reads it again once the agent has edited it.
# Kilo 7.10.0 also has code, which `kilo run` didn't use, that loads the .md files directly in a skill folder.
FRONTMATTER_FILE = re.compile(
    r"(?:.*/)?(?:skill\.md|\.kilo(?:code)?/(?:skills?/[^/]*|(?:.*/)?(?:agents?|commands?|modes?)/.*)\.md)", re.IGNORECASE | re.DOTALL
)
# An opening `---` that names any language but those two. Four dashes open no frontmatter, and Kilo passes over a byte order mark. The `*+`
# takes a run of spaces once, or a line with a great many would take hours.
OTHER_LANGUAGE = re.compile(r"\ufeff*---(?!-|[^\S\n]*+(?:ya?ml|json)?[^\S\n]*+(?:\n|\Z))", re.IGNORECASE)
FRONTMATTER_REASON = (
    "the language after its opening `---` isn't YAML or JSON, so Kilo could run its frontmatter as code on the machine running the eval"
)
NAMES_AN_UNSTAGED_FILE_REASON = "left out of the staged config: it names a file that isn't staged, for which Kilo would ignore the whole config"
# An agent, command, mode or skill file (FRONTMATTER_FILE) can hold {file:path} in its text, which Kilo fills in with the file's text
# before the model sees it; a run scans only JSON configs today, so the referenced file is named as left out rather than staged.
UNSTAGED_MD_REFERENCE_REASON = "an agent, command, mode or skill file names it with {file:...}, so Kilo would read its text but a run leaves it empty"
OTHER_SETTING_REASON = (
    "the Kilo config names it in a setting other than a prompt, template or description, so it can hold a key or a login, "
    "and a staged file is copied into the run's log"
)
RUNS_OR_SENDS = "which the harness could use to run commands on this machine, or to send your key elsewhere"  # why unsafe_settings refuses a setting
WIDER_IN_A_RUN = "which Kilo would read as a wider rule, since a run isn't given the variable it names; write the path out"
READS_OUTSIDE = "naming a path outside the project, so the harness could send one of this machine's files to the model; use a path inside it"
# Kilo puts a variable's value in place of {env:NAME}, or nothing if it isn't set, and a file's text in place of
# {file:path}, in a config's text before it parses it. So a key that holds one could be read as another, `mcp` among
# them. So could what is under a `__proto__` key: setting that one in JavaScript makes it the object's own settings.
# Whitney has no capture of either, so it takes both to be possible.
REFERENCE = re.compile(r"\{(?:env|file):[^}]*\}")
REFERENCE_IN_A_STRING = re.compile(r'\{(?:env|file):[^}"]*\}')
REFERENCE_START = re.compile(r"\{(?:env|file):")
VARIABLE = re.compile(r"\{env:([^}]*)\}")
VARIABLE_START = re.compile(r"\{env:(\w*)")
FILE_PATH = re.compile(r"\{file:([^}]*)")
# A {file:path} in the text of an agent/command/mode/skill file. A $ before it is Kilo's escape, so it isn't filled in (7.10.0).
MD_FILE_REFERENCE = re.compile(r"(?<!\$)\{file:([^}]*)\}")
ESCAPED_IN_JSON = re.compile(r'["\\\x00-\x1f\ud800-\udfff]')  # what Kilo writes with an escape as it turns a config back into JSON, before it fills it in
FILLED_IN = re.compile(r"\{(env|file):([^}]+)")  # what Kilo fills in, or refuses, in a project's config; {env:} is only text to it
TEXT_SETTINGS = ("prompt", "system", "template", "description")  # of an agent, a mode or a command: words for the model, so not a key
DISGUISED_KEY = re.compile(rf"{REFERENCE_START.pattern}|^__proto__$")
KILO_PERMISSION = "permission"
AGENT_SECTIONS = ("agent", "agents", "mode", "command", "commands")  # the sections of a Kilo config whose entries can have permissions of their own
VERSION_FILE_REASON = "it names a program that a version manager could run on the machine running the eval"  # both targets
# Kilo 7.8.18 expands an `instructions` entry with node-glob, matching dot files, not following
# symlinked folders, returning files only, and comparing names without regard to case on macOS and
# Windows (docs/load-order.md, "Instructions globs"). Whitney expands *, ?, **, [...], [!...] and
# {a,b} the same way, and refuses the rest of node-glob's syntax rather than stage other files than
# Kilo would read: extglobs such as !(a), ranges such as {1..3}, a brace group without a comma,
# [^...], [:class:], backslash escapes and a leading !. A {file:...} is refused with them, also with a comma in it.
UNEXPANDED_GLOB = re.compile(r"^!|[!@+*?]\(|\{file:|\{[^{},]*\}|\{[^{}]*\.\.[^{}]*\}|\[\^|\[:|\\")
GLOB_CASE_BLIND = sys.platform in ("darwin", "win32")
ONE_DOT_CLASS = re.compile(r"\[\.(?:-\.)?\]")  # node-glob takes [.] and [.-.] for a dot, so [.][.]/x.md is ../x.md (tried on 10.3.3)
# The claude-code loader stages what Claude Code reads, as its memory docs say
# (https://code.claude.com/docs/en/memory.md, read 2026-11-11; tasks/plan-phase5.md, decision 8):
# CLAUDE.md and .claude/CLAUDE.md together, and AGENTS.md and .claude/AGENTS.md only when neither
# CLAUDE.md is there. Each is staged under its own name. CLAUDE.local.md is personal and usually
# not committed, so it's never staged, only named. The project's skills and agents, .claude/skills/
# and .claude/agents/, are staged too: Claude Code 2.1.322 offers both (docs/spike-findings.md,
# "Phase 5 Task 36"). So is the `permissions` block of .claude/settings.json, alone in a file of
# that name: a rule there refuses a call (docs/spike-findings.md, "Permissions"). The file's other
# keys stay out, because hooks run commands on the machine running the evals (spec open question 8;
# decision 8). An eval file can turn the command hooks on, for Docker alone (whitney.hooks), and they are then staged
# with .claude/hooks/. The rest of .claude/ stays out too, except a file an instruction file imports (IMPORT below).
CLAUDE_CODE_DIR = ".claude"
CLAUDE_CODE_ASSET_DIRS = (f"{CLAUDE_CODE_DIR}/skills", f"{CLAUDE_CODE_DIR}/agents")
CLAUDE_SETTINGS = f"{CLAUDE_CODE_DIR}/settings.json"
CLAUDE_PERMISSIONS = "permissions"  # always staged; with hooks on, HOOKS or disableAllHooks is too
CLAUDE_APPROVES_ALL = ("defaultMode", "bypassPermissions")  # the setting of that block that has Claude Code run every tool without asking
# A fixture's settings may have these. Its hooks stay off, except in a Docker run with hooks on: Claude Code has one switch for all hooks.
CLAUDE_INERT_KEYS = {CLAUDE_PERMISSIONS, HOOKS, "$schema"}
# The keys of that block that are staged, each a list of rules. Its others, such as defaultMode and
# additionalDirectories, could let a run do more than the eval's own grant allows on the machine running it.
CLAUDE_RULE_LISTS = ("allow", "ask", "deny")
AGENTS_MD = "AGENTS.md"
CLAUDE_MD = "CLAUDE.md"
CLAUDE_LOCAL_MD = "CLAUDE.local.md"
DOT_CLAUDE_MD = f"{CLAUDE_CODE_DIR}/{CLAUDE_MD}"
DOT_AGENTS_MD = f"{CLAUDE_CODE_DIR}/{AGENTS_MD}"
CLAUDE_MD_FILES = (CLAUDE_MD, DOT_CLAUDE_MD)
AGENTS_MD_FILES = (AGENTS_MD, DOT_AGENTS_MD)
CLAUDE_CODE_INSTRUCTIONS = (*CLAUDE_MD_FILES, *AGENTS_MD_FILES)
# Root files the report names when they're left out, in this order.
CLAUDE_CODE_ROOT_FILES = (CLAUDE_MD, AGENTS_MD, CLAUDE_LOCAL_MD)
# files_not_staged names this many paths and counts the rest, so a large .claude/
# (Claude Code can keep whole worktrees there) can't swell the log or the report.
NOT_STAGED_LIMIT = 50
# Why files_not_staged_reasons says a name was left out.
IGNORED_REASON = "Claude Code doesn't read AGENTS.md beside a CLAUDE.md"
LOCAL_REASON = "personal and not committed; on its owner's machine it also stops Claude Code reading AGENTS.md"
UNSAFE_REASON = "a symlink or outside the project"
ENV_REASON = "a .env file, which is never staged"
REST_REASON = f"rest of {CLAUDE_CODE_DIR}/"
WHOLE_REASON = "a symlink, or can't be read"
SETTINGS_KEY_REASON = f"only the {CLAUDE_PERMISSIONS} block of the settings is staged"
SETTINGS_WITH_HOOKS_REASON = f"only the {CLAUDE_PERMISSIONS} block and the {claude_hooks.RUN_TYPE} hooks of the settings are staged"
SETTINGS_REASONS = {HOOKS: f"hooks run commands, so {SETTINGS_KEY_REASON}"}  # a key with a reason of its own
HOOK_TYPE_REASON = f"only a project's {claude_hooks.RUN_TYPE} hooks are run"
HOOKS_OFF_REASON = "the project's own disableAllHooks turns them off"
NO_HOOK_REASON = "it holds no hook in a shape that Whitney can read, and Claude Code can skip the project's other hooks because of it"
NOT_SETTINGS_REASON = f"isn't a JSON object, so its {CLAUDE_PERMISSIONS} can't be read"
RULE_LISTS_REASON = f"only the {', '.join(CLAUDE_RULE_LISTS[:-1])} and {CLAUDE_RULE_LISTS[-1]} lists of the {CLAUDE_PERMISSIONS} block are staged"
NOT_PERMISSIONS_REASON = f"its {CLAUDE_PERMISSIONS} block isn't an object"
# Claude Code expands `@path` imports in each instruction file it reads, relative to the file holding
# the import, up to four hops deep, and not in code spans or fenced blocks (its memory docs, read
# 2026-11-12; docs/spike-findings.md, "Phase 5 Task 31 follow-up: CLAUDE.md imports"). So the loader
# stages each imported file inside the project, by the rules above, or a run would give the model less
# than the project does. A path ends at the first space not escaped with a backslash.
IMPORT_MAX_HOPS = 4
IMPORT = re.compile(r"(?<!\S)@((?:\\ |\S)+)")
CODE_SPAN = re.compile(r"`[^`]*`")
# Claude Code skips the fenced blocks the CommonMark way: a fence of three or more backticks or tildes,
# indented at most three spaces, closes only on a line of the same character at least as long, with
# nothing after it. Block-level HTML comments are stripped before the text is sent (memory docs,
# 2026-11-12), so an import in one isn't followed: an assumption, since the docs don't say which comes
# first and no run has tried it. Indented code blocks are read like other text (docs/load-order.md, "Imports").
FENCE = re.compile(r"^ {0,3}(`{3,}(?!.*`)|~{3,})")
COMMENT_START = re.compile(r"^ {0,3}<!--")
COMMENT_END = "-->"
TEXT_LINE, FENCE_LINE, COMMENT_LINE = "text", "fence", "comment"  # what a line is to Claude Code (_markdown_lines)
# Claude Code "skips a file over 4 MiB and loads none of it", and each import counts as a file (memory docs, 2026-11-12).
MIB = 1024 * 1024
IMPORT_MAX_BYTES = 4 * MIB
# Whitney's own caps on what imports may stage, since each staged file is copied into every sample's log. Past
# either the run stops rather than stage some: a partly staged rule set would mislead. The agent's choice on
# 2026-11-12, for the maintainer to confirm (tasks/todo-phase5.md, Task 31).
IMPORT_MAX_FILES = 100
IMPORT_MAX_TOTAL_BYTES = 8 * MIB
# Under any .claude/ folder, an import may stage only what the loader would stage in the root one (CLAUDE.md,
# AGENTS.md, skills and agents) and Markdown files directly in it, which Claude Code reads as nothing else. The
# rest, settings.json and settings.local.json above all, Claude Code reads as its own configuration on the
# machine running the eval (`--setting-sources project`), so an import of it is left out, and the loader's
# cut-down settings are the only settings staged. So is any .mcp.json, and anything under a .claude-plugin/
# folder, a plugin's manifest and parts. Names are compared ignoring case, as macOS's disk does.
IMPORTABLE_IN_CLAUDE_DIR = tuple(f"{folder}/" for folder in CLAUDE_CODE_ASSET_DIRS)
CLAUDE_CONFIG_FILES = (".mcp.json",)
CLAUDE_PLUGIN_DIR = ".claude-plugin"
# Names a file holding a key or login usually has, beyond the .env files _is_safe_file keeps out; one ending
# in "/" is a folder, anywhere in the path. Real Claude Code would send such an import, but a staged file is
# copied into the run's log, so it's left out; so is such a file in a harness folder, or one a Kilo
# `instructions` pattern matches (see _is_secret_asset). A backup copy of any of them (BACKUP) counts as the
# file it copies. An import has no exemption for Markdown, so no name here may match a document about secrets
# (docs/secrets-policy.md). It is a backstop, not a guarantee: a secret under any other name is still staged,
# so keep secrets out of those files.
SECRET_NAMES = (
    "*.pem", "*.key", "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*", ".npmrc", ".pypirc", ".netrc", ".envrc",
    "*.env", "credentials*", "*.p12", "*.pfx", "*.keystore", "*.jks", ".htpasswd", ".dockercfg", "kubeconfig",
    "*.kubeconfig", "*.tfvars", "*.tfstate", "*.tfstate.*", "service-account*.json", "secrets.*", "secret.*",
    "*.secret", ".git-credentials", ".pgpass", "*.gpg", "*.asc", "token.txt", "*.token",
    "token.json", "client_secret*.json", "api_key.txt", "passwords.txt",
    "*_credentials.json", "*-credentials.json", "service_account*.json", "serviceaccountkey.json", ".secrets", ".dev.vars",
    ".vault-token", ".s3cfg", ".my.cnf", ".terraformrc", "_netrc", "*.p8", "*.ppk", "*.ovpn", "password.txt", "apikey.txt",
    "api-key.txt", "access_token.txt",
    ".ssh/", ".docker/", ".aws/", ".azure/", ".gnupg/", ".kube/",
)
BACKUP = re.compile(r"(?:~|\.bak|\.old|\.orig)+$")  # the end of a copy's name, as an editor or a careful person leaves it
# What a skill or agent folder may hold under such a name all the same: its documents, its scripts and examples.
NOT_SECRET_ASSETS = (".md", ".py", ".sh", ".js", ".mjs", ".ts", ".rb", ".example", ".sample", ".template")
# Why files_not_staged_reasons says an import, named "<file>: @<path>", was left out.
OUTSIDE_IMPORT_REASON = (
    "outside the project: Claude Code loads it only once a person approves the project's external imports, "
    "which an eval's run never has"
)
ENV_IMPORT_REASON = "an imported .env file, which is never staged"
# Staging the file wouldn't help: the staged importer still names the original path, outside the run's project.
ABSOLUTE_IMPORT_REASON = (
    "written as an absolute path, which in a run's temporary project points outside it, "
    "so the model wouldn't get it; write the import relative to the file holding it"
)
CONFIG_IMPORT_REASON = (
    "Claude Code reads it as configuration, such as settings, hooks, commands or MCP servers, "
    "which an import never stages"
)
GIT_IMPORT_REASON = "inside .git/, which is never staged"
SECRET_IMPORT_REASON = "its name looks like a key's or a login's, and a staged file is copied into the run's log"
LARGE_IMPORT_REASON = "over 4 MiB, which Claude Code skips"
NOT_REGULAR_IMPORT_REASON = "not a regular file (such as a FIFO, a socket or a device), so it is never read"
# The end of the message stopping a run whose imports pass IMPORT_MAX_FILES or IMPORT_MAX_TOTAL_BYTES.
CAP_REFUSAL = "Staging only some would test part of the rule set, so the run stops"
# The end of the message refusing an import reached through a symlink.
LINK_REFUSAL = (
    "Whitney never stages a file through a link, so the copy can't reach outside the project. "
    "Replace the link with the file it points to"
)


def load_template_files(template_dir: Path) -> dict[str, str]:
    """Load every UTF-8 text file under a template, preserving relative paths."""
    root = Path(template_dir).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError(f"template path is not a directory: {root}")
    return {relative: _read_text(path) for relative, path in _walk_files(root, root)}


def load_project_files(project_dir: Path, *, evals_path: Path | None = None) -> dict[str, str]:
    """Load a project's Kilo config and instruction assets, never its source tree.

    Provider connections and runtime integrations remain sourced from the user's
    global Kilo config. Project assets are copied into a temporary eval project.

    Args:
        project_dir: the project folder. It is read, never written.
        evals_path: the evals root; nothing under it is staged or read, even
            when an `instructions` pattern matches it.

    Raises:
        FileNotFoundError: project_dir doesn't exist.
        ValueError: project_dir isn't a folder or is inside evals_path, has no
            Kilo config, an `instructions` pattern reaches outside it or can't
            be expanded as Kilo expands it, a config has a setting that Kilo
            could fill in to be one Whitney leaves out, or with a file outside
            the project (_refuse_references), or a staged file isn't UTF-8.
    """
    return _load_kilo(_project_root(project_dir), evals_path)[0]



def _json_kind(value) -> str:
    """What a parsed JSON value is, in words, for a message about a config that isn't an object."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "a boolean"
    return {list: "an array", str: "a string"}.get(type(value), "a number")


def _load_kilo(root: Path, evals_path: Path | None) -> tuple[dict[str, str], list[tuple[str, str]]]:
    """What load_project_files stages, and (name, reason) for each thing it left out that the report names."""
    evals = _evals_root(root, evals_path)
    config_paths = [relative for relative in CONFIG_PATHS if _is_kilo_file(root, relative, evals)]
    if not config_paths:
        raise ValueError(f"project has no Kilo config ({', '.join(CONFIG_PATHS)}): {root}")

    files_at_root = (*ROOT_INSTRUCTIONS, *config_paths, *KILO_LEGACY_RULE_FILES, KILO_MODES_FILE)
    paths = {relative for relative in files_at_root if _is_kilo_file(root, relative, evals)}
    skill_files, left_out, passed_by = set(), [], []
    folders = [*(f"{config_dir}/{directory}" for config_dir in KILO_CONFIG_DIRS for directory in KILO_ASSET_DIRS), *KILO_SKILL_DIRS]
    folders_of_md = [*KILO_RULE_DIRS, *KILO_WORKFLOW_DIRS]
    for relative in (*ROOT_INSTRUCTIONS, *CONFIG_PATHS, *KILO_LEGACY_RULE_FILES, KILO_MODES_FILE, *folders, *folders_of_md):
        if (link := _first_link(root, relative)) and not _under(link, evals):
            passed_by.append(link)
    for folder in folders:
        found = {f"{folder}/{relative}" for relative, _ in _walk_files(root / folder, root, evals, passed_by)}
        secret = {relative for relative in found if _is_secret_asset(relative)}
        left_out += [(relative, SECRET_IMPORT_REASON) for relative in secret]
        (skill_files if folder in KILO_SKILL_FOLDERS else paths).update(found - secret)
    for folder in folders_of_md:
        paths.update(_direct_md_files(root, folder, evals, passed_by))
    left_out += [(path.relative_to(root).as_posix(), UNSAFE_REASON if path.is_symlink() else ENV_REASON) for path in passed_by]

    files = {}
    for relative in sorted(paths | skill_files):
        if relative in paths:
            files[relative] = _read_text(root / relative)
            continue
        try:
            files[relative] = (root / relative).read_text(encoding="utf-8")
        except UnicodeDecodeError:
            left_out.append((relative, NOT_UTF8_REASON))
    instruction_patterns, named_files, configs = set(), {}, {}
    for relative in config_paths:
        config = parse_jsonc(files[relative])
        if not isinstance(config, dict):
            raise ValueError(f"{relative} holds {_json_kind(config)}, not a JSON object, so Kilo can't read it as a config")
        instruction_patterns.update(instructions_in(config))
        for key in CONNECTION_CONFIG_KEYS:
            config.pop(key, None)
        for key in REFERENCE_KEYS:
            if key in config:
                del config[key]
                left_out.append((f"{relative}: {key}", REFERENCES_REASON))
        for key in COMMAND_CONFIG_KEYS:
            left_out += [(f"{relative}: {key}.{name}", COMMAND_CONFIG_REASON) for name in _strip_commands(config, key)]
        if SHELL_CONFIG_KEY in config:
            del config[SHELL_CONFIG_KEY]
            left_out.append((f"{relative}: {SHELL_CONFIG_KEY}", COMMAND_CONFIG_REASON))
        _refuse_references(relative, config)
        # After the refusals, so a skills address that carries a variable or a {file:...} stops the run instead of being stripped.
        left_out += _strip_skills(relative, config)
        for key in config.keys() - STAGED_CONFIG_KEYS:
            del config[key]
            left_out.append((f"{relative}: {key}", INDEXING_REASON if key == INDEXING_KEY else UNKNOWN_SETTING_REASON))
        left_out += [(f"{relative}: {name}", UNSET_VARIABLE_REASON) for name in _strip_unset_allows(config)]
        for named, in_text in _files_named(relative, config):
            named_files[named] = in_text | named_files.get(named, False)
        configs[relative] = config

    for pattern in sorted(instruction_patterns):
        # _instruction_matches never looks in the evals folder or through a symlinked one.
        for match in _instruction_matches(root, pattern, evals):
            relative = match.relative_to(root).as_posix()
            if not (_is_project_file(root, relative) and _is_safe_file(match)):
                continue
            if relative in config_paths:
                continue  # staged below, without the settings that are left out of it
            if _is_secret_asset(relative):
                left_out.append((relative, SECRET_IMPORT_REASON))
            elif _is_kilo_settings_or_code(relative):
                left_out.append((relative, KILO_SETTINGS_REASON))
            else:
                files[relative] = _read_text(match)
    for relative in named_files.keys() - files.keys() - {name for name, _ in left_out}:
        if reason := _named_file_reason(root, relative, evals, named_files[relative]):
            left_out.append((relative, reason))
        else:
            files[relative] = _read_text(root / relative)

    for relative in [name for name, text in files.items() if names_a_program(name, text)]:
        del files[relative]
        left_out.append((relative, VERSION_FILE_REASON))
    for relative in [name for name, text in files.items() if _has_code_for_frontmatter(name, text)]:
        del files[relative]
        left_out.append((relative, FRONTMATTER_REASON))
    for relative in [name for name, text in files.items() if name.casefold() in PLAIN_CONFIG_PATHS and reaches_the_host(name, text)]:
        del files[relative]
        left_out.append((relative, KILO_SETTINGS_REASON))
    # A setting that names one Kilo can't read in the project itself stays: Kilo ignores the config there, and so it does in the run.
    unstaged = {name for name in named_files.keys() - files.keys() if _kilo_reads(root, name)}
    for relative, config in configs.items():
        _refuse_a_permission_that_names_an_unstaged_file(relative, config, unstaged)
        left_out += [(f"{relative}: {name}", NAMES_AN_UNSTAGED_FILE_REASON) for name in _strip_files_named(relative, config, unstaged)]
        files[relative] = json.dumps(config, indent=2)

    # Kilo also takes rules from opencode configs and .kilocodeignore, which a run doesn't stage, so name each present one not named already.
    named = {name for name, _ in left_out}
    for relative in (*OPENCODE_CONFIG_PATHS, KILOCODEIGNORE):
        if relative not in named and _is_present(root / relative) and not _under(root / relative, evals):
            left_out.append((relative, OPENCODE_REASON))
            named.add(relative)
    # A {file:path} in the text of an agent/command/mode/skill file is filled in by Kilo but empty in a run, so name each unstaged one.
    for relative, text in sorted(files.items()):
        for referenced in _md_file_references(relative, text) if FRONTMATTER_FILE.fullmatch(relative) else ():
            if referenced not in named and referenced not in files and _kilo_reads(root, referenced):
                left_out.append((referenced, UNSTAGED_MD_REFERENCE_REASON))
                named.add(referenced)
    return files, sorted(set(left_out))


def _files_named(relative: str, config: dict) -> list[tuple[str, bool]]:
    """Each file in the project that the Kilo config `relative` names with {file:path}, and whether that is in one of TEXT_SETTINGS or a permission pattern."""
    return [(posixpath.normpath(_where_kilo_looks(relative, path)), in_text) for path, in_text in _file_references(config)]


def _where_kilo_looks(config: str, path: str) -> str:
    """The file that Kilo reads for a {file:path} in the Kilo config `config`, from the project's root.

    It looks from the config's own folder, and a space beside the path is part of the name. Kilo fills a config in as JSON text, so
    it looks for a quote, a backslash or a control character as JSON escapes it, and finds no file that has one in its name (seen on
    7.8.27 and 7.10.0, 2026-12-27).
    """
    path = ESCAPED_IN_JSON.sub(lambda found: json.dumps(found[0])[1:-1], path)
    return posixpath.join(posixpath.dirname(config), _expand_user(path))


def _expand_user(path: str) -> str:
    """`path` with a leading `~/` made the home folder, as Kilo does it. A bare `~`, or a `~name`, is a literal path to Kilo (7.8.27 and 7.10.0, 2026-12-27)."""
    return os.path.expanduser(path) if path.startswith("~/") else path


def _md_file_references(relative: str, text: str) -> list[str]:
    """Each project-relative path a {file:path} in the text of the file `relative` names, resolved from its own folder (MD_FILE_REFERENCE)."""
    folder = posixpath.dirname(relative)
    return [posixpath.normpath(posixpath.join(folder, _expand_user(path))) for path in MD_FILE_REFERENCE.findall(text)]


def _refuse_a_permission_that_names_an_unstaged_file(relative: str, config: dict, unstaged: set[str]) -> None:
    """Stop the run if a `permission` rule of the Kilo config `relative` names an `unstaged` file with {file:path}.

    Stripping it would drop a deny or ask rule that Kilo keeps in the real project, since Kilo reads the file there, so the run would
    let the agent do more than the project allows. A {file:path} Kilo can't read in the project either isn't in `unstaged`, so the
    rule stays and the "Kilo ignores the config" warning covers it, as before. This mirrors the stop for a {file:...} in `skills`.

    Raises:
        ValueError: a permission rule, the config's own or an agent's (_permission_blocks), names a file in `unstaged`.
    """
    for block in _permission_blocks(config):
        if not unstaged.isdisjoint(name for name, _ in _files_named(relative, block)):
            raise ValueError(
                f"{relative} names a file that isn't staged with {{file:...}} in a `permission` rule, which Kilo reads in the real "
                "project; a run would drop that rule and let the agent do more than the project allows. Write the value out, or stage the file"
            )


def _permission_blocks(config: dict) -> list[dict]:
    """The permission blocks of a Kilo config: its own, and each agent's, mode's or command's own (AGENT_SECTIONS)."""
    blocks = [config[KILO_PERMISSION]] if isinstance(config.get(KILO_PERMISSION), dict) else []
    for section in AGENT_SECTIONS:
        entries = config.get(section)
        for entry in entries.values() if isinstance(entries, dict) else ():
            if isinstance(entry, dict) and isinstance(entry.get(KILO_PERMISSION), dict):
                blocks.append(entry[KILO_PERMISSION])
    return blocks


def _strip_files_named(relative: str, settings: dict, files: set[str], within: str = "") -> list[str]:
    """Remove each setting of the Kilo config `relative` that names one of `files` with {file:path}; returns their names, each after `within`."""
    names = []
    for key, value in list(settings.items()):
        if isinstance(value, dict):
            names += _strip_files_named(relative, value, files, f"{within}{key}.")
        if not files.isdisjoint(name for name, _ in _files_named(relative, {key: value})):
            del settings[key]
            names.append(f"{within}{key}")
    return names


def _file_references(value: object, in_text: bool = False) -> list[tuple[str, bool]]:
    """The path of each {file:path} in `value`, a parsed JSON value, and whether it is in text for the model (TEXT_SETTINGS) or a setting's name.

    Only a permission pattern can be such a name (_refuse_references).
    """
    if isinstance(value, str):
        return [(path, in_text) for path in FILE_PATH.findall(value)]
    if isinstance(value, dict):
        names = [(path, True) for name in value for path in FILE_PATH.findall(name)]
        return names + [found for name, item in value.items() for found in _file_references(item, name in TEXT_SETTINGS)]
    return [found for item in value for found in _file_references(item, in_text)] if isinstance(value, list) else []


def _named_file_reason(root: Path, relative: str, evals: "_EvalsFolder | None", in_text: bool) -> str | None:
    """Why a file that a Kilo config names with {file:path} can't be staged, or None if it can. `in_text` is as _files_named gives it."""
    if reason := _unsafe_to_stage(root, relative, evals):
        return f"the Kilo config names it, but {reason}"
    if not in_text:
        return OTHER_SETTING_REASON
    if _is_secret_asset(relative):
        return SECRET_IMPORT_REASON
    if _is_kilo_settings_or_code(relative):
        return KILO_SETTINGS_REASON
    try:
        _decoded(root / relative)
    except UnicodeDecodeError:
        return NOT_UTF8_REASON
    except OSError as error:
        return f"the Kilo config names it, but it can't be read: {error.strerror}"
    return None


def _refuse_references(relative: str, config: dict) -> None:
    """Stop at a setting left in a project's Kilo config that Kilo could fill in to be one of those left out, or to send the key or a file elsewhere.

    Raises:
        ValueError: a key that Kilo could read as another (DISGUISED_KEY), a loose reference (_has_a_loose_reference), a
            variable or a {file:...} in `skills`, or a {file:...} outside the project. (_instruction_matches refuses a
            variable or a file in `instructions`.)
    """
    for key in keys_and_strings(_without_rules(config))[0]:
        if DISGUISED_KEY.search(key):
            raise ValueError(
                f"{relative} has the key {key!r}, which Kilo could read as another, such as mcp, so Whitney can't tell what the config sets; "
                "write the key's own name"
            )
    if _has_a_loose_reference(json.dumps(config)):
        raise ValueError(
            f"{relative} has a {{env:...}} or {{file:...}} without its }}, so Kilo would take in the settings after it, up to the next }}; "
            "add the }, or leave it out"
        )
    if any(VARIABLE_START.search(string) for string in keys_and_strings(config.get(SKILLS_KEY))[1]):
        raise ValueError(
            f"{relative} names an environment variable ({{env:...}}) in `{SKILLS_KEY}`, so Kilo could send its value, such as your key, "
            "to that address; write the address out"
        )
    if _hides_where_skills_are(config):
        raise ValueError(
            f"{relative} has {{file:...}} in `{SKILLS_KEY}`, so Whitney can't tell which folder or address Kilo would take skills from; write it out"
        )
    if _file_reference_leaves(relative, json.dumps(config, ensure_ascii=False)):
        raise ValueError(f"{relative} has {{file:...}} {READS_OUTSIDE}")


def _hides_where_skills_are(config: dict) -> bool:
    """True if a {file:...} is in `skills` of a Kilo config: Kilo puts the file's text there, which can be a folder's or a server's address."""
    return any(FILE_PATH.search(string) for string in keys_and_strings(config.get(SKILLS_KEY))[1])


def _is_kilo_settings_or_code(relative: str) -> bool:
    name = relative.casefold()  # as a Mac's disk reads it
    return name in (*CONFIG_PATHS, *OPENCODE_CONFIG_PATHS, *KILO_MCP_FILES) or name.startswith(KILO_CODE_DIRS)


def _has_code_for_frontmatter(relative: str, text: str) -> bool:
    """True if Kilo reads the frontmatter of the project file `relative`, and could run it as code: it isn't marked as YAML or JSON."""
    return bool(FRONTMATTER_FILE.fullmatch(relative) and OTHER_LANGUAGE.match(text))


def instructions_in(config: dict) -> list[str]:
    """The patterns, paths and web addresses in the `instructions` of a Kilo config."""
    instructions = config.get("instructions")
    listed = [instructions] if isinstance(instructions, str) else instructions if isinstance(instructions, list) else []
    return [item for item in listed if isinstance(item, str)]


def unsafe_settings(relative: str, text: str, before: str | None = None) -> str | None:
    """Why the file `relative` of an eval's project can't go in a run with this text, or None if nothing in it reaches the host.

    An eval file has two ways to put settings in a run after the loaders have
    cut the project's own: a fixture, which is copied whole, and a variant's
    `set`. Both are refused with this, so neither can bring what a project
    can't: a setting that runs or connects to something (reaches_the_host), a
    path outside the project for Kilo to read (_reads_outside), or an `allow`
    rule that is wider in a run than it is written (_unset_allows).

    A command's, skill's or agent's own text isn't looked at, but for a
    frontmatter that Kilo could run as code (FRONTMATTER_FILE). The harness can
    run or read what it names once a scenario uses it, and a Claude Code agent
    can name a `permissionMode` of its own, but it is what an eval tests, and a
    project's own is staged as it is too.

    Args:
        relative: the file's path in the project.
        text: what it holds.
        before: what it held before a variant changed it. What was there already isn't the variant's to answer for.

    Returns:
        What it holds, why that is refused and what to do, to follow "holds <file> with".
    """
    kept = [] if before is None else reaches_the_host(relative, before)
    found = [name for name in reaches_the_host(relative, text) if name not in kept]
    if found:
        return f"{', '.join(found)}, {RUNS_OR_SENDS}; leave it out"
    outside = _reads_outside(relative, text)  # needs no `before`: the loader refuses a project whose own config does
    if outside:
        return f"{' and '.join(outside)} {READS_OUTSIDE}"
    wider = [name for _, _, name in _unset_allows(parse_jsonc(text))] if relative.casefold() in (*CONFIG_PATHS, *OPENCODE_CONFIG_PATHS) else []
    return f"{', '.join(wider)}, {WIDER_IN_A_RUN}" if wider else None


def reaches_the_host(relative: str, text: str) -> list[str]:
    """What the file `relative` of an eval's project would have a harness run, or connect to, on the machine running the eval.

    These are the settings that the loaders leave out of a project's own (see
    unsafe_settings), and in a Kilo config what could hide one of them: a key
    Kilo could read as another (DISGUISED_KEY), and a loose reference
    (_has_a_loose_reference). A variable named outside the permission rules is
    one too: the run's Kilo has few besides the key's, whose value would go
    wherever the setting does.
    """
    if names_a_program(relative, text):
        return ["a program for a version manager to start"]
    if _has_code_for_frontmatter(relative, text):
        return ["a language after its opening `---` that isn't YAML or JSON"]
    name = relative.casefold()  # as a Mac's disk reads it
    if name.startswith(KILO_CODE_DIRS):
        return ["code"]
    if name in KILO_MCP_FILES:
        return ["MCP servers"]
    if name in PLAIN_CONFIG_PATHS:
        return _in_a_plain_config(text)
    if name not in (*CONFIG_PATHS, *OPENCODE_CONFIG_PATHS, CLAUDE_SETTINGS):
        return []
    try:
        config = parse_jsonc(text)
    except (ValueError, RecursionError):
        return ["settings that aren't JSON"]
    if not isinstance(config, dict):
        return []
    if name == CLAUDE_SETTINGS:
        approves_all = [f"{CLAUDE_PERMISSIONS}.{' '.join(CLAUDE_APPROVES_ALL)}"] if approves_everything(config.get(CLAUDE_PERMISSIONS)) else []
        return [*(key for key in config if key not in CLAUDE_INERT_KEYS), *approves_all]
    paths = filter(None, [_skill_folders(config)])
    commands = [f"{key}.{entry}" for key in COMMAND_CONFIG_KEYS for entry in _with_a_command(config, key)]
    other_settings = _without_rules(config)
    disguised = [key for key in keys_and_strings(other_settings)[0] if DISGUISED_KEY.search(key)]
    # One in `skills` is named apart: Kilo sends it to that address, so a variant can't put one there that the project names elsewhere.
    variables = [
        f"{{env:{variable}}}{f' in `{SKILLS_KEY}`' if key == SKILLS_KEY else ''}"
        for key, setting in other_settings.items() for string in keys_and_strings(setting)[1] for variable in VARIABLE_START.findall(string)
    ]
    hidden = [f"{{file:...}} in `{SKILLS_KEY}`"] if _hides_where_skills_are(config) else []
    loose = ["a {env:...} or {file:...} in a comment, or without its }"] if _has_a_loose_reference(text) else []
    reaching = {*CONNECTION_CONFIG_KEYS, *REFERENCE_KEYS, SHELL_CONFIG_KEY, *REACHING_CONFIG_KEYS}
    # One that Whitney doesn't know could be a later Kilo's. A number, true, false or one plain word names no server, nor a file to run.
    unknown = [
        f"`{key}`, a setting that Whitney doesn't know" for key, setting in config.items()
        if key not in reaching | STAGED_CONFIG_KEYS and key not in disguised
        and any(string != setting or re.search(r"\W", string) for string in keys_and_strings(setting)[1])
    ]
    found = [*(key for key in config if key in reaching), *paths, *_fetches(config), *commands, *disguised, *variables, *hidden, *loose, *unknown]
    return list(dict.fromkeys(found))


def _in_a_plain_config(text: str) -> list[str]:
    """Which of PLAIN_CONFIG_KEYS a config.json sets, or that it could: one that Whitney can't parse but Kilo might is judged by its words."""
    try:
        config = parse_jsonc(text)
    except (ValueError, RecursionError):
        return ["settings that aren't JSON"] if re.search(r"plugin|reference|__proto__|\\u", text) else []
    return [key for key in PLAIN_CONFIG_KEYS if config.get(key)] if isinstance(config, dict) else []


def approves_everything(permissions) -> bool:
    """True if a Claude Code `permissions` block, parsed, turns on the mode that approves every action. Whitney never runs an agent in it."""
    key, value = CLAUDE_APPROVES_ALL
    return isinstance(permissions, dict) and permissions.get(key) == value


def _reads_outside(relative: str, text: str) -> list[str]:
    """Which of `instructions` and {file:...} in the file `relative` of an eval's project, if a Kilo config, name a path outside that project.

    Kilo puts the file in the prompt, or in a setting, without asking.
    """
    if relative.casefold() not in (*CONFIG_PATHS, *OPENCODE_CONFIG_PATHS) or not isinstance(config := parse_jsonc(text), dict):
        return []
    instructions = ["instructions"] if any(_instruction_leaves(entry) for entry in instructions_in(config)) else []
    leaves = any(_file_reference_leaves(relative, written) for written in (text, json.dumps(config, ensure_ascii=False)))
    return instructions + (["{file:...}"] if leaves else [])


def _instruction_leaves(pattern: str) -> bool:
    """True if an `instructions` entry names a path outside the project, or can't be judged, as Kilo would fill it in or it has too many alternatives."""
    try:
        return bool(REFERENCE_START.search(pattern)) or any(_leaves_the_project(path) for path in (pattern, *_expand_braces(pattern)))
    except _TooManyAlternatives:
        return True


def _leaves_the_project(path: str) -> bool:
    """True if a path, or a glob pattern without braces, is absolute, starts from the home folder or has a `..` in it, also as [.][.] or \\.\\."""
    parts = PurePosixPath(ONE_DOT_CLASS.sub(".", path.replace("\\", ""))).parts
    return path.startswith("~") or Path(path).is_absolute() or ".." in parts


def _file_reference_leaves(relative: str, text: str) -> bool:
    """True if a {file:path} in `text`, of the Kilo config `relative`, names a file outside the project. Kilo takes the path from the config's own folder.

    Read from the text, as Kilo does, with and without its variables: `{fi{env:NOT_SET}le:/x}` is a {file:/x} once Kilo has filled
    in the variable. A path that holds a variable can't be judged, so it counts as outside.
    """
    paths = [path.strip() for view in (text, VARIABLE.sub("", text)) for path in FILE_PATH.findall(view)]
    return any(
        path.startswith("~") or VARIABLE_START.search(path)
        or posixpath.normpath(posixpath.join(posixpath.dirname(relative), path)).startswith(("/", "../"))
        for path in paths
    )


def _has_a_loose_reference(text: str) -> bool:
    """True if filling in the references of a Kilo config, `text` as written, changes more than the strings they are in.

    Kilo fills them in as text, so one in a comment can end the comment, and
    one without its own } takes in everything up to the next. Either way Kilo
    could read a setting that Whitney doesn't see in `text`.
    """
    try:
        return _entries(REFERENCE.sub("*/", text)) != REFERENCE_IN_A_STRING.sub("*/", _entries(text))
    except (ValueError, RecursionError):
        return True


def _entries(text: str) -> str:
    """The parsed JSONC `text` as JSON that numbers the entries of each object, so that two rules whose keys become the same stay two."""
    return json.dumps(parse_jsonc(text, object_pairs_hook=lambda pairs: dict(enumerate(pairs))))


def rule_holders(config: dict) -> list[tuple[str, dict]]:
    """Each object of a Kilo config that can have permission rules, after what its name starts with: the config itself, and its agents, modes and commands."""
    holders = [("", config)]
    for section in AGENT_SECTIONS:
        entries = config.get(section)
        if isinstance(entries, dict):
            holders += [(f"{section}.{name}.", entry) for name, entry in entries.items() if isinstance(entry, dict)]
    return holders


def _strip_unset_allows(config: dict) -> list[str]:
    """Remove each `allow` rule that names a variable a run isn't given (_unset_allows); returns their names."""
    found = _unset_allows(config)
    for rules, pattern, _ in found:
        del rules[pattern]
    return [name for _, _, name in found]


def _unset_allows(config: object) -> list[tuple[dict, str, str]]:
    """Each `allow` rule in a parsed Kilo config that names a variable a run isn't given: the object that holds it, its key there and its full name.

    Kilo puts nothing in the variable's place, so `{env:TEAM_SHARED}/**` would
    allow every path on the machine. An `ask` or a `deny` stays: one that
    covers more allows nothing more. Kilo 7.8.28 and 7.11.3 ignore a project's
    config with a variable in it as a whole (docs/load-order.md).
    """
    from whitney.agent import given_variables  # here, since whitney.agent imports this module

    if not isinstance(config, dict):
        return []
    given, found = given_variables(), []
    for where, holder in rule_holders(config):
        rules = holder.get(KILO_PERMISSION)
        for tool, rule in list(rules.items()) if isinstance(rules, dict) else []:
            if rule == "allow" and not given.issuperset(VARIABLE.findall(tool)):
                found.append((rules, tool, f"{where}{KILO_PERMISSION}.{tool}"))
            elif isinstance(rule, dict):
                found += [
                    (rule, pattern, f"{where}{KILO_PERMISSION}.{tool}.{pattern}")
                    for pattern, action in rule.items() if action == "allow" and not given.issuperset(VARIABLE.findall(tool + pattern))
                ]  # fmt: skip
    return found


def _without_rules(config: dict) -> dict:
    """A Kilo config without its permission rules: its own, and those of each agent, mode and command.

    A `permission` anywhere else stays, since it can be the name of an agent
    or a formatter, and what is under it then isn't a rule.
    """
    kept = {key: setting for key, setting in config.items() if key != KILO_PERMISSION}
    for section in AGENT_SECTIONS:
        if isinstance(entries := kept.get(section), dict):
            kept[section] = {
                name: {key: setting for key, setting in entry.items() if key != KILO_PERMISSION} if isinstance(entry, dict) else entry
                for name, entry in entries.items()
            }
    return kept


def keys_and_strings(value) -> tuple[list[str], list[str]]:
    """Every key, and every string that is a value, at any depth of a parsed JSON value."""
    keys, strings, left = [], [], [value]
    while left:  # not a call for each level: a file can be nested deeper than Python's calls can go
        item = left.pop()
        if isinstance(item, str):
            strings.append(item)
        elif isinstance(item, list):
            left += item
        elif isinstance(item, dict):
            keys += item
            left += item.values()
    return keys, strings


def _strip_skills(relative: str, config: dict) -> list[tuple[str, str]]:
    """Take out the skills a run can't stage from a Kilo config and name each, leaving the rest of the config.

    `skills.paths` and `skills.urls` each go whole, named apart, since Kilo takes skill folders from the
    first (which can be outside the project) and fetches skills from web addresses in the second. A
    `skills` list keeps only the folders a run stages: a folder outside the project and a web address
    both go, named once as `skills` (with both reasons in one sentence when both are present). A list
    that only names in-project folders a run doesn't have stays as it is, named so the reader copies one in.
    """
    skills = config.get(SKILLS_KEY)
    if isinstance(skills, dict):
        named = []
        if SKILL_PATHS_KEY in skills:
            del skills[SKILL_PATHS_KEY]
            named.append((f"{relative}: {SKILLS_KEY}.{SKILL_PATHS_KEY}", SKILL_PATHS_REASON))
        if skills.get(SKILL_URLS_KEY):
            del skills[SKILL_URLS_KEY]
            named.append((f"{relative}: {SKILLS_KEY}.{SKILL_URLS_KEY}", SKILL_URLS_REASON))
        if not skills:
            del config[SKILLS_KEY]
        return named
    if isinstance(skills, list):
        outside = any(_is_a_folder_outside(entry) for entry in skills)
        addresses = any(_is_an_address(entry) for entry in skills)
        if outside or addresses:
            rest = [entry for entry in skills if not _is_a_folder_outside(entry) and not _is_an_address(entry)]
            if rest:
                config[SKILLS_KEY] = rest
            else:
                del config[SKILLS_KEY]
            return [(f"{relative}: {SKILLS_KEY}", _skills_reason(outside, addresses))]
        if _lists_other_folders(skills):
            return [(f"{relative}: {SKILLS_KEY}", SKILL_LIST_REASON)]
    return []


def _skills_reason(outside: bool, addresses: bool) -> str:
    """The reason a `skills` list was named: its outside folders, its web addresses, or both in one sentence."""
    if outside and addresses:
        return SKILL_FOLDERS_AND_URLS_REASON
    return SKILL_PATHS_REASON if outside else SKILL_URLS_REASON


def _skill_folders(config: dict) -> str | None:
    """The setting in which a Kilo config names skill folders: `skills.paths`, or `skills` itself if that is a list with one outside the project in it. None if it names none."""
    skills = config.get(SKILLS_KEY)
    if isinstance(skills, dict) and SKILL_PATHS_KEY in skills:
        return f"{SKILLS_KEY}.{SKILL_PATHS_KEY}"
    return SKILLS_KEY if isinstance(skills, list) and any(map(_is_a_folder_outside, skills)) else None


def _is_a_folder_outside(skill: object) -> bool:
    return isinstance(skill, str) and not _is_an_address(skill) and _leaves_the_project(skill)


def _lists_other_folders(skills: object) -> bool:
    """Whether a config's `skills` is a list that names a folder which isn't staged, as KILO_SKILL_FOLDERS and those in them are. Kilo takes it from the project's root."""
    folders = [f"{posixpath.normpath(entry)}/" for entry in skills if isinstance(entry, str) and not _is_an_address(entry)] if isinstance(skills, list) else []
    staged = tuple(f"{folder}/" for folder in KILO_SKILL_FOLDERS)
    return any(not folder.startswith(staged) for folder in folders)


def _as_kilo_fetches(entry: str) -> str:
    """`entry` as Kilo's URL parser sees it: every tab, newline and carriage return gone, C0 controls and spaces trimmed off both ends, and an http(s) scheme's authority delimiter normalised to `://`."""
    cleaned = entry.translate(URL_REMOVED).strip(URL_TRIMMED)
    return WEB_SCHEME.sub(lambda match: f"{match.group(1)}://", cleaned)  # the pattern is anchored, so this rewrites at most the leading scheme


def _is_an_address(entry: object) -> bool:
    return isinstance(entry, str) and _as_kilo_fetches(entry).lower().startswith(WEB_ADDRESS)


def _fetches(config: dict) -> list[str]:
    """Each server that a Kilo config has Kilo fetch skills or instructions from when it starts, with the setting that names it.

    What it serves can change after an eval has been read and trusted, so only
    a project may name one, for itself. The server alone is given, since the
    rest of an address can hold a key.
    """
    skills = config.get(SKILLS_KEY)
    raw = keys_and_strings(skills.get(SKILL_URLS_KEY))[1] if isinstance(skills, dict) else [entry for entry in (skills if isinstance(skills, list) else []) if _is_an_address(entry)]
    listed = [_as_kilo_fetches(entry) for entry in raw]
    instructions = [_as_kilo_fetches(entry) for entry in instructions_in(config) if _is_an_address(entry)]
    return [f"a fetch from {_server(address)} in `{key}`" for key, addresses in ((SKILLS_KEY, listed), ("instructions", instructions)) for address in addresses]


def _server(address: str) -> str:
    try:
        parts = urlsplit(address)
    except ValueError:  # an address no program could use, such as http://[
        return "an address"
    return f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}"


def _with_a_command(config: dict, key: str) -> list[str]:
    entries = config.get(key)
    return [name for name, entry in entries.items() if isinstance(entry, dict) and "command" in entry] if isinstance(entries, dict) else []


def _strip_commands(config: dict, key: str) -> list[str]:
    """Remove each entry of `config[key]` that has a `command`, and `key` if that leaves it empty; returns their names.

    One that is turned off keeps only its `disabled`, so that Kilo's own of that name stays off.
    """
    entries = config.get(key)
    names = _with_a_command(config, key)
    for name in names:
        if entries[name].get("disabled") is True:
            entries[name] = {"disabled": True}
        else:
            del entries[name]
    if names and not entries:
        del config[key]
    return names


def load_claude_code_project_files(project_dir: Path, *, evals_path: Path | None = None, hooks: bool = False) -> dict[str, str]:
    """Load the instruction files, skills and agents Claude Code would read, each under its own name, and nothing else.

    Claude Code reads root CLAUDE.md and .claude/CLAUDE.md together, and
    AGENTS.md and .claude/AGENTS.md only when neither CLAUDE.md is there
    (see CLAUDE_CODE_DIR). A CLAUDE.md that is there but can't be staged
    still hides AGENTS.md, because Claude Code would see it. The same rules
    as load_project_files apply: a file that is a symlink, or that resolves
    outside the project, is skipped. A .claude folder that is itself a
    symlink is never followed. Every file under .claude/skills/ and
    .claude/agents/ (CLAUDE_CODE_ASSET_DIRS) is staged by the same rules,
    with .env files and the excluded folders left out as for Kilo; one that
    isn't UTF-8, whose name looks like a key's or a login's, or that names a
    program for a version manager to run (whitney.version_managers), is left
    out and named. files_not_staged names what was left out, and files_renamed
    a file whose name differs only in case. No Kilo config is needed, and a
    project with skills or agents needs no instruction file.

    .claude/settings.json is staged cut down to the allow, ask and deny
    lists of its `permissions` block, so the project's ask and deny rules
    apply and nothing else in the file does: its hooks run only if `hooks` says so. Claude
    Code itself ignores the allow rules of a folder nobody has trusted,
    which an eval's project never is (docs/spike-findings.md, "Phase 5
    Task 37"). A project with only that needs no
    instruction file either.

    Each file an instruction file imports with `@path`, and each file those
    import, up to IMPORT_MAX_HOPS deep, is staged too, by the same rules, so
    a CLAUDE.md that is only `@AGENTS.md` stages AGENTS.md beside it. An
    import only adds a file: one outside the project, of a file Claude Code
    reads as configuration (most of any .claude/, any .mcp.json, anything
    under a .claude-plugin/), under .git/, of a CLAUDE.local.md, a .env file,
    a secret-looking name (SECRET_NAMES), a file that names a program for a
    version manager, one that isn't a regular file or one over 4 MiB is left
    out and named by files_not_staged, and the cut-down settings above are the
    only settings staged. An imported file is staged under its name as spelled
    on disk.

    Args:
        project_dir: the project folder. It is read, never written.
        evals_path: the evals root, whose files are never staged.
        hooks: stage the settings' command hooks too, and the files in HOOKS_DIR,
            for a run in Docker (whitney.hooks).

    Returns:
        {name: text} for each staged file: the instruction files, named as
        in CLAUDE_CODE_INSTRUCTIONS, then the files they import, then the
        skills' and agents' files, then CLAUDE_SETTINGS if the project's has
        a `permissions` block, or hooks to stage.

    Raises:
        FileNotFoundError: project_dir doesn't exist.
        ValueError: project_dir isn't a folder or is inside evals_path, has
            nothing to stage (the message names the files and says what is
            skipped, and names a CLAUDE.md that hides AGENTS.md but can't be
            staged), a file to stage is under evals_path, can't be read, or
            isn't UTF-8, an imported file Claude Code would read can't be
            staged safely (the message names the file holding the import), or
            the imports pass IMPORT_MAX_FILES files or IMPORT_MAX_TOTAL_BYTES
            in all (the message names the cap and the file whose import
            passed it).
    """
    root = _project_root(project_dir)
    evals = _evals_root(root, evals_path)
    sources = _claude_code_sources(root)
    assets = {**_claude_code_assets(root, evals, hooks)[0], **_claude_code_settings(root, evals, hooks)[0]}
    if not sources and not assets:
        raise ValueError(
            f"project has no Claude Code instructions to stage ({', '.join(CLAUDE_CODE_INSTRUCTIONS)}; "
            "AGENTS.md is read only without a CLAUDE.md, and symlinks and files outside the project are skipped), "
            f"no skills or agents ({', '.join(f'{folder}/' for folder in CLAUDE_CODE_ASSET_DIRS)}), "
            f"and no {CLAUDE_PERMISSIONS} in {CLAUDE_SETTINGS}: "
            f"{root}{_hidden_by_claude_md(root)}"
        )
    for source in sources:
        if _under(root / source, evals):
            # Leaving it out would test instructions Claude Code wouldn't be given alone, so the run stops instead.
            raise ValueError(
                f"{root / source} is an instruction file to stage, but it is under the evals path {evals.path}, "
                "whose files are never staged"
            )
    instructions = {source: _read_instruction(root / source) for source in sources}
    imports = _claude_code_imports(root, instructions, evals)
    if imports.refused:  # Claude Code would read the file, so a run without it would test less than the project
        raise ValueError("; ".join(imports.refused))
    # Assets last: should an import ever name a skill, an agent or the settings, the loader's own copy wins.
    return {**instructions, **imports.files, **assets}


@dataclass
class _Imports:
    """What the instruction files' `@path` imports add: files to stage, (name, reason) for each left out, and refusals."""

    files: dict[str, str]
    left_out: list[tuple[str, str]]
    refused: list[str]


def _import_paths(text: str) -> list[str]:
    """The paths `text` imports with @path, outside code spans, fenced blocks and block-level HTML comments.

    Each is as written, with escaped spaces unescaped.
    """
    paths = []
    for line, kind in _markdown_lines(text, keepends=False):
        if kind == TEXT_LINE:
            paths += [match.replace("\\ ", " ") for match in IMPORT.findall(CODE_SPAN.sub(" ", line))]
    return paths


def without_block_comments(text: str) -> str:
    """`text` without its block-level HTML comments, which Claude Code strips from an instruction file before sending it.

    Its memory docs (read 2026-11-12): "Block-level HTML comments
    (`<!-- maintainer notes -->`) in CLAUDE.md files are stripped before the
    content is injected into Claude's context ... Comments inside code blocks
    are preserved." So a comment inside a line, or in a fenced block, stays.
    Each comment's whole lines go, line endings included: an assumption,
    since the docs don't say what is left in their place, and the one real
    run (2026-11-12) had a comment only on the file's last line.
    """
    return "".join(line for line, kind in _markdown_lines(text, keepends=True) if kind != COMMENT_LINE)


def _markdown_lines(text: str, *, keepends: bool) -> Iterator[tuple[str, str]]:
    """Each line of `text`, with what it is to Claude Code: TEXT_LINE, FENCE_LINE (a fence or inside one) or COMMENT_LINE."""
    fence, in_comment = None, False
    for line in split_lines(text, keepends=keepends):
        bare = line.rstrip("\r\n")
        if in_comment:
            in_comment = COMMENT_END not in bare
            yield line, COMMENT_LINE
        elif fence is not None:
            if re.fullmatch(rf" {{0,3}}{fence[:1]}{{{len(fence)},}}[ \t]*", bare):  # the same character, at least as long
                fence = None
            yield line, FENCE_LINE
        elif opened := FENCE.match(bare):
            fence = opened.group(1)
            yield line, FENCE_LINE
        elif COMMENT_START.match(bare):
            in_comment = COMMENT_END not in bare  # CommonMark: a first line that also holds the end is the whole block
            yield line, COMMENT_LINE
        else:
            yield line, TEXT_LINE


def staged_imports(names: list[str], staged: Mapping[str, str]) -> list[str]:
    """The staged files that the staged files `names` import with @path, and those import, to IMPORT_MAX_HOPS.

    Read from what was staged, not the disk: each import is resolved against
    its importer's folder and matched to a staged name ignoring case, as the
    loader stages it by its spelling on disk (_claude_code_imports). Each
    file is listed once, in the order first imported, and none of `names`.
    """
    by_folded = {name.casefold(): name for name in staged}
    seen = {name.casefold() for name in names}
    found: list[str] = []
    queue = deque((name, 0) for name in names)
    while queue:
        importer, hops = queue.popleft()
        if hops == IMPORT_MAX_HOPS:
            continue
        for written in _import_paths(staged[importer]):
            name = by_folded.get(posixpath.normpath(posixpath.join(posixpath.dirname(importer), written)).casefold())
            if name is not None and name.casefold() not in seen:
                seen.add(name.casefold())
                found.append(name)
                queue.append((name, hops + 1))
    return found


def _claude_code_imports(root: Path, instructions: Mapping[str, str], evals: "_EvalsFolder | None") -> _Imports:
    """Follow the imports of `instructions` ({name: text}, the staged instruction files) up to IMPORT_MAX_HOPS.

    An import Claude Code wouldn't load in a run, or that Whitney keeps out
    (see _import_left_out), is left out and named "<importing file>: @<path>".
    One Claude Code would read that Whitney can't stage safely (a symlink,
    inside an excluded folder, under the evals path, unreadable or not UTF-8)
    is refused. A path that names no file, or a folder, is passed over, as
    nothing is there to read. Each file is named as spelled on disk, so on a
    case-insensitive disk two spellings of one file are one file. The walk
    stops at the import that takes the files past IMPORT_MAX_FILES or
    IMPORT_MAX_TOTAL_BYTES, refusing it.
    """
    found = _Imports({}, [], [])
    seen = {_spelled_path(root, name) for name in instructions}
    queue = deque((name, text, 0) for name, text in instructions.items())
    count = total = 0
    while queue:
        importer, text, hops = queue.popleft()
        for written in _import_paths(text):
            path = _import_path(root, importer, written)
            if path is not None and (not _is_present(path) or (path.is_dir() and not path.is_symlink())):
                continue  # nothing there to read; a symlinked folder goes on to be refused
            reason = _import_left_out(root, path) or (ABSOLUTE_IMPORT_REASON if os.path.isabs(written) else None)
            if reason:
                found.left_out.append((f"{importer}: @{written}", reason))
                continue
            relative = _spelled_path(root, path.relative_to(root).as_posix())
            if relative in seen:
                continue
            seen.add(relative)
            count, total = count + 1, total + path.lstat().st_size
            past = _past_cap(count, total)
            if past:
                found.refused.append(f"{root / importer} imports @{written}, {past}")
                return found
            try:
                found.files[relative] = _imported_text(root, relative, evals)
            except _Refused as refusal:
                found.refused.append(f"{root / importer} imports @{written}, which Claude Code would read, but Whitney doesn't stage it: {refusal}")
                continue
            if names_a_program(relative, found.files[relative]):
                del found.files[relative]
                found.left_out.append((f"{importer}: @{written}", VERSION_FILE_REASON))
                continue
            if hops + 1 < IMPORT_MAX_HOPS:  # a file at the last hop is staged, but its own imports aren't followed
                queue.append((relative, found.files[relative], hops + 1))
    return found


def _past_cap(count: int, total: int) -> str | None:
    """Which cap `count` imported files of `total` bytes in all pass, and what to do, or None while within both."""
    if count > IMPORT_MAX_FILES:
        return (
            f"which makes {count} imported files, more than the {IMPORT_MAX_FILES} Whitney stages. "
            f"{CAP_REFUSAL}: import fewer files"
        )
    if total > IMPORT_MAX_TOTAL_BYTES:
        return (
            f"which brings the imported files to {total} bytes, more than the "
            f"{IMPORT_MAX_TOTAL_BYTES // MIB} MiB ({IMPORT_MAX_TOTAL_BYTES} bytes) Whitney stages. "
            f"{CAP_REFUSAL}: import fewer or smaller files"
        )
    return None


def _spelled_path(root: Path, relative: str) -> str:
    """`relative` with each of its parts spelled as its folder spells it (see _spelled)."""
    spelled = PurePosixPath()
    for part in PurePosixPath(relative).parts:
        spelled = PurePosixPath(_spelled(root, (spelled / part).as_posix()))
    return spelled.as_posix()


def _import_path(root: Path, importer: str, written: str) -> Path | None:
    """Where an import in `importer` points, normalised, or None if that is outside the project."""
    if written.startswith("~"):
        return None
    path = Path(os.path.normpath((root / importer).parent / written))  # an absolute `written` replaces the folder
    return path if path.is_relative_to(root) else None


def _import_left_out(root: Path, path: Path | None) -> str | None:
    """Why an import of `path`, a file or link in the project (None: outside it), is left out and named, or None to stage it."""
    if path is None:
        return OUTSIDE_IMPORT_REASON
    parts = [part.casefold() for part in path.relative_to(root).parts]
    if parts[0] == ".git":
        return GIT_IMPORT_REASON
    if _is_claude_code_config(parts):
        return CONFIG_IMPORT_REASON
    if parts[-1] == CLAUDE_LOCAL_MD.casefold():
        return LOCAL_REASON
    if not _is_safe_file(path):
        return ENV_IMPORT_REASON
    if _looks_secret(parts):
        return SECRET_IMPORT_REASON
    info = path.lstat()  # never open a FIFO or a device: reading one can wait for ever
    if not (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)):  # a link goes on to be refused
        return NOT_REGULAR_IMPORT_REASON
    if info.st_size > IMPORT_MAX_BYTES:
        return LARGE_IMPORT_REASON
    return None


def _is_claude_code_config(parts: list[str]) -> bool:
    """True for a casefolded path Claude Code reads as configuration: see IMPORTABLE_IN_CLAUDE_DIR."""
    if parts[-1] in CLAUDE_CONFIG_FILES:
        return True
    for index, part in enumerate(parts):
        if part == CLAUDE_PLUGIN_DIR:
            return True
        if part == CLAUDE_CODE_DIR and not _importable_in_claude_dir("/".join(parts[index:])):
            return True
    return False


def _looks_secret(parts: list[str]) -> bool:
    """True for a casefolded path whose name, with or without its BACKUP ending, or one of whose folders, is in SECRET_NAMES."""
    folders, names = parts[:-1], (parts[-1], BACKUP.sub("", parts[-1]))
    return any(
        pattern[:-1] in folders if pattern.endswith("/") else any(fnmatch.fnmatchcase(name, pattern) for name in names)
        for pattern in SECRET_NAMES
    )


def _is_secret_asset(relative: str) -> bool:
    """True for a file a harness folder or an `instructions` pattern brings whose name _looks_secret, unless it's one of NOT_SECRET_ASSETS."""
    parts = relative.casefold().split("/")
    return not parts[-1].endswith(NOT_SECRET_ASSETS) and _looks_secret(parts)


def _importable_in_claude_dir(relative: str) -> bool:
    """True for a casefolded path under .claude/ that an import may stage (see IMPORTABLE_IN_CLAUDE_DIR)."""
    if relative.startswith(IMPORTABLE_IN_CLAUDE_DIR):
        return True
    return relative.count("/") == 1 and relative.endswith(".md")


class _Refused(Exception):
    """An imported file Claude Code would read that the loader can't stage; the message says why."""


def _imported_text(root: Path, relative: str, evals: "_EvalsFolder | None") -> str:
    """The text of an imported file to stage.

    Raises:
        _Refused: it can't be staged safely.
    """
    path = root / relative
    if path.resolve() != path:  # root is resolved and `relative` normalised, so only a link makes them differ
        raise _Refused(_link_refusal(root, path))
    excluded_dirs = {name.casefold() for name in EXCLUDED_DIRS}
    excluded = next((part for part in PurePosixPath(relative).parts if part.casefold() in excluded_dirs), None)
    if excluded:
        raise _Refused(f"it is inside {excluded}/, which is never staged")
    if _under(path, evals):
        raise _Refused("it is under the evals path, whose files are never staged")
    try:
        return _decoded(path)
    except UnicodeDecodeError:
        raise _Refused("it isn't UTF-8 text") from None
    except OSError as error:
        raise _Refused(f"it can't be read: {error.strerror}") from None


def _link_refusal(root: Path, path: Path) -> str:
    """Why an import reached through a symlink is refused, naming the link."""
    name = path.relative_to(root).as_posix()
    if not path.is_symlink():
        folder = next(parent for parent in path.parents if parent.is_symlink())
        return f"it is inside a symlinked folder, {folder.relative_to(root).as_posix()}. {LINK_REFUSAL}"
    if not path.exists():
        return f"it is a symlink to nothing, {name}. {LINK_REFUSAL}"
    if path.is_dir():
        return f"it is a symlink to a folder, {name}. {LINK_REFUSAL}"
    return "it is a symlink, or inside a symlinked folder. Replace the link with the file it points to"


def _decoded(path: Path) -> str:
    """The file's text, decoded as UTF-8.

    Raises:
        OSError: it can't be read.
        UnicodeDecodeError: it isn't UTF-8.
    """
    return path.read_bytes().decode()


def _asset_dirs(hooks: bool) -> tuple[str, ...]:
    """The folders of .claude/ that are staged: with `hooks`, their scripts' too."""
    return (*CLAUDE_CODE_ASSET_DIRS, HOOKS_DIR) if hooks else CLAUDE_CODE_ASSET_DIRS


def _claude_code_assets(root: Path, evals: "_EvalsFolder | None", hooks: bool) -> tuple[dict[str, str], list[tuple[str, str]]]:
    """The files under _asset_dirs to stage, and (name, reason) for each file or folder left out.

    A folder that is a symlink, or under one, holds nothing to stage, and
    files_not_staged names it. One that can't be read is left out whole and
    named, as is a link in one, and a file that isn't UTF-8, is named like a
    key or a login, or names a program for a version manager. A .env file is
    left out without being named.
    """
    files, left_out = {}, []
    for folder in _asset_dirs(hooks):
        passed_by = []
        try:
            found = list(_walk_files(root / folder, root, evals, passed_by))
        except OSError:
            left_out.append((f"{folder}/", WHOLE_REASON))
            continue
        left_out += [(path.relative_to(root).as_posix(), UNSAFE_REASON) for path in passed_by if path.is_symlink()]
        for relative, path in found:
            if _is_secret_asset(relative):
                left_out.append((f"{folder}/{relative}", SECRET_IMPORT_REASON))
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                left_out.append((f"{folder}/{relative}", NOT_UTF8_REASON))
                continue
            if names_a_program(relative, text):
                left_out.append((f"{folder}/{relative}", VERSION_FILE_REASON))
            else:
                files[f"{folder}/{relative}"] = text
    return files, left_out


def claude_code_instructions(relative: str, staged: Mapping[str, str]) -> list[str]:
    """The staged Claude Code instruction files that stand for `relative`, for an eval file's source and variants.

    An eval file about a project's instructions, such as agents-md.json,
    names AGENTS.md, but a claude-code run stages whichever of
    CLAUDE_CODE_INSTRUCTIONS Claude Code would read. So AGENTS.md stands for
    all of the instruction files staged: the baseline that removes AGENTS.md
    removes them all. Every other name means that file only, so a variant
    can remove one file and an eval file about one is checked against it
    (tasks/plan-phase5.md, decision 8).

    Args:
        relative: a project-relative path, such as an eval file's source.
        staged: what the claude-code loader staged.

    Returns:
        The staged instruction files, in CLAUDE_CODE_INSTRUCTIONS order, or
        [] if `relative` isn't AGENTS.md. Names are compared ignoring case:
        a file an import staged is named as spelled on disk, such as
        agents.md, and the staged copy may run on a case-insensitive disk,
        where Claude Code reads it as AGENTS.md.
    """
    if relative != AGENTS_MD:
        return []
    return [name for wanted in CLAUDE_CODE_INSTRUCTIONS for name in staged if name.casefold() == wanted.casefold()]


def without_instructions(target: str, files: Mapping[str, str]) -> dict[str, str]:
    """`files` without the project's instructions, for a baseline that names no eval file's variants.

    Args:
        target: "kilo" or "claude-code".
        files: staged files, project-relative path to text.

    Returns:
        A copy without AGENTS.md, and for claude-code without every staged
        file of CLAUDE_CODE_INSTRUCTIONS (see claude_code_instructions).
    """
    dropped = claude_code_instructions(AGENTS_MD, files) if target == "claude-code" else [AGENTS_MD]
    return {path: text for path, text in files.items() if path not in dropped}


def load_project_files_for(target: str, project_dir: Path, *, evals_path: Path | None = None, hooks: bool = False) -> dict[str, str]:
    """Load a project with the loader for `target`'s harness.

    Args:
        target: "kilo" or "claude-code", as whitney.targets names them.
        project_dir: the project folder. It is read, never written.
        evals_path: the evals root, whose files are never staged.
        hooks: claude-code only: stage the project's hooks too.

    Returns:
        What load_project_files (kilo) or load_claude_code_project_files
        (claude-code) returns.

    Raises:
        KeyError: an unknown target.
        FileNotFoundError, ValueError: as the chosen loader raises them.
    """
    loaders = {"kilo": load_project_files, "claude-code": partial(load_claude_code_project_files, hooks=hooks)}
    return loaders[target](project_dir, evals_path=evals_path)


def files_renamed(target: str, project_dir: Path, staged: dict[str, str]) -> dict[str, str]:
    """Say which project file was staged under another name, for the report.

    Only claude-code renames, and only by case: names are looked up as the
    filesystem does, so on a case-insensitive disk a lowercase claude.md is
    staged as CLAUDE.md, and named here as the folder spells it. The
    project's own files are never renamed or changed, only the copy.

    Args:
        target: "kilo" or "claude-code".
        project_dir: the project folder, as given to the loader.
        staged: the files the variant stages, after any it drops; a
            baseline without the instruction files has no rename to name.

    Returns:
        {project-relative path as spelled on disk: name it was staged as}, empty if nothing was renamed.

    Raises:
        FileNotFoundError, ValueError: as files_not_staged raises them (claude-code only).
    """
    if target != "claude-code":
        return {}
    root = _project_root(project_dir)
    spelled = {source: _spelled(root, source) for source in _claude_code_sources(root) if source in staged}
    return {name: source for source, name in spelled.items() if name != source}


def files_not_staged(target: str, project_dir: Path, *, evals_path: Path | None = None, hooks: bool = False) -> list[str]:
    """Name what the project holds for `target`'s harness that its loader leaves out, for the report.

    For kilo: each symlink where the loader looks for a file or a folder, or
    inside one of its folders (but not one an `instructions` pattern matches),
    each .env file in those folders, each file in a skill folder that isn't
    UTF-8 text, each file in one of its folders that is named like a key or a
    login, each file that names a program for a version manager to run, each
    whose frontmatter Kilo could run as code, and each config's skills.paths, references, shell and entries that run a command, named
    "<config>: skills.paths", "<config>: references", "<config>: shell" and "<config>: formatter.<name>". For claude-code: each of
    CLAUDE_CODE_ROOT_FILES, .claude/CLAUDE.md and .claude/AGENTS.md that
    exists but wasn't staged (see load_claude_code_project_files), each
    `@path` import left out, named "<importing file>: @<path>" as written,
    and the other entries of the project's .claude/ folder. Names are spelled as on disk. Entries are
    named one level down, a folder with a trailing "/", rather than file by
    file. A symlinked entry is named without being followed. A .claude/
    that is a symlink, or that can't be read, is named as a whole, so
    nothing it points to is listed. .claude/skills/ and .claude/agents/ are
    staged, so they're named only for what was left out: a symlink in one, a
    file that isn't UTF-8 text, is named like a key or a login, or names a
    program for a version manager, by its path, and a folder that is a symlink
    or can't be read.
    Outside those two folders only names are read, never contents.

    Args:
        target: "kilo" or "claude-code".
        project_dir: the project folder.
        evals_path, hooks: as the loader was given them.

    Returns:
        For kilo, the names sorted, cut at NOT_STAGED_LIMIT as below. For
        claude-code, project-relative paths, empty if nothing was left out: root files
        first, then the imports left out, then .claude/'s instruction files, then the other .claude/
        entries, sorted. Past NOT_STAGED_LIMIT of those others, the rest are
        counted in a last item, "and N more"; root files, imports and .claude/'s
        instruction files are never cut.

    Raises:
        FileNotFoundError: project_dir doesn't exist.
        ValueError: project_dir isn't a folder. For kilo, a project
            load_project_files refuses names nothing instead.
    """
    return _not_staged(target, project_dir, evals_path, hooks)[0]


def files_not_staged_reasons(target: str, project_dir: Path, *, evals_path: Path | None = None, hooks: bool = False) -> dict[str, str]:
    """Say why each name files_not_staged gives was left out, for the report.

    Args:
        target: "kilo" or "claude-code".
        project_dir: the project folder.
        evals_path, hooks: as the loader was given them.

    Returns:
        {name: short reason} for every name files_not_staged lists except a
        last "and N more". The reasons are NOT_UTF8_REASON, SKILL_PATHS_REASON, REFERENCES_REASON, UNSAFE_REASON, ENV_REASON,
        SECRET_IMPORT_REASON, KILO_SETTINGS_REASON, COMMAND_CONFIG_REASON, VERSION_FILE_REASON and FRONTMATTER_REASON for kilo, and IGNORED_REASON, LOCAL_REASON,
        UNSAFE_REASON, REST_REASON, WHOLE_REASON, NOT_UTF8_REASON, OUTSIDE_IMPORT_REASON,
        ABSOLUTE_IMPORT_REASON, ENV_IMPORT_REASON, CONFIG_IMPORT_REASON, GIT_IMPORT_REASON, SECRET_IMPORT_REASON,
        VERSION_FILE_REASON and LARGE_IMPORT_REASON for claude-code.

    Raises:
        FileNotFoundError, ValueError: as files_not_staged raises them.
    """
    return _not_staged(target, project_dir, evals_path, hooks)[1]


def turned_off(files: Mapping[str, str], left_out: Iterable[str] = ()) -> dict[str, str]:
    """Kilo's own formatters and language servers, where a config turns them on, since a local run keeps them off (agent.NO_PROJECT_TOOLS).

    Args:
        files: a run's files, by their path in the project. The configs among them are looked at.
        left_out: the project's files_not_staged. An entry of either setting there turned the rest on, though nothing of it is in `files`.

    Returns:
        {"<config>: formatter" or "<config>: lsp": TURNED_OFF_REASON}, for the report. A Docker run doesn't turn them off.
    """
    found = {}
    for path, text in files.items():
        if path.casefold() not in (*CONFIG_PATHS, *OPENCODE_CONFIG_PATHS) or not isinstance(config := parse_jsonc(text), dict):
            continue
        for key in COMMAND_CONFIG_KEYS:
            name = f"{path}: {key}"
            if config[key] not in (False, None) if key in config else any(entry.startswith(f"{name}.") for entry in left_out):
                found[name] = TURNED_OFF_REASON
    return found


def project_hooks(target: str, project_dir: Path, *, hooks: bool = False) -> list[tuple[str, str]]:
    """The (event, matcher) of each hook in the project's .claude/settings.json that a run leaves out (#85): with `hooks`, those of other types than command.

    Entries that share an event and a matcher are given once.

    Returns:
        Pairs such as ("PreToolUse", "Bash"), in the file's order, or
        ("Stop", "") for a hook with no matcher. Empty for kilo, for settings
        that hold no hook, can't be read or aren't read (_read_claude_settings),
        and, with `hooks`, for a project that turns its own off.

    Raises:
        FileNotFoundError, ValueError: project_dir is missing or isn't a folder.
    """
    root = _project_root(project_dir)
    if target != "claude-code":
        return []
    try:
        settings = _read_claude_settings(root) or {}
    except ValueError:  # files_not_staged_reasons says why
        return []
    if hooks and claude_hooks.turned_off(settings):
        return []
    found = [hook for hook in claude_hooks.to_stage(settings)[1] if hook[2]] if hooks else claude_hooks.entries(settings)
    return list(dict.fromkeys((event, matcher) for event, matcher, _ in found))


def hooks_left_out(files: Iterable[tuple[str, bool, Iterable[tuple[str, str]]]]) -> list[str]:
    """What the report and `whitney validate` say about hooks left out, given each eval file's name, whether it turns hooks on, and its project_hooks.

    A sentence for the files that leave out every hook, and one for those that run the command hooks. Each names its files if there are both.
    """
    files, said = list(files), []
    for on, which in ((False, "hooks"), (True, f"hooks of other types than `{claude_hooks.RUN_TYPE}`")):
        named = {name: found for name, turned_on, found in files if turned_on == on}
        hooks = dict.fromkeys((event, matcher) for found in named.values() for event, matcher in found)
        names = (code_span(event) + (f" with matcher {code_span(matcher)}" if matcher else "") for event, matcher in hooks)
        where = f"in {', '.join(map(code_span, named))}, " if len(named) < len({name for name, *_ in files}) else ""
        if hooks:
            said.append(f"{where}this project's {which} would have run here; results exclude them: {', '.join(names)}")
    return said


def ignored_by_kilo(target: str, project_dir: Path, *, evals_path: Path | None = None) -> list[str]:
    """What to say of each Kilo config of a project that its loader stages and Kilo itself ignores as a whole, its permission rules included.

    Kilo does so for an {env:NAME}, or a {file:path} it can't use, anywhere but in a comment or an MCP server's `headers` (a header
    holding one drops only that one server, not the config); for a setting of the wrong type, of which only LEFT_OUT_OBJECTS are
    looked at; and for a setting shaped another tool's way, which _shapes_kilo_cannot_read names (docs/load-order.md). The staged copy
    has some of those settings left out, so the config's rules can hold in a run only.
    Give it a project the loader takes: one it refuses can raise anything here.
    """
    root, said = _project_root(project_dir), []
    for name in CONFIG_PATHS if target == "kilo" else ():
        if not _is_kilo_file(root, name, _evals_folder(evals_path)):
            continue
        config = parse_jsonc(_read_text(root / name))
        _drop_servers_with_a_reference_in_a_header(config.get("mcp"))
        found = {
            f'{{{kind}:{value}}} in "{key}"' for key, setting in config.items() for texts in keys_and_strings(setting) for text in texts
            for kind, value in FILLED_IN.findall(text) if kind == "env" or not _kilo_reads(root, _where_kilo_looks(name, value))
        }  # fmt: skip
        found |= {f'"{key}" (not an object)' for key in LEFT_OUT_OBJECTS if not isinstance(config.get(key, {}), dict)}
        found |= {message for key, message in _shapes_kilo_cannot_read(config) if not _already_named_as_ignored(found, key)}
        if found:
            said.append(one_line(
                f"Kilo ignores the whole of this project's {name}, its permission rules included, because of {', '.join(sorted(found))} "
                "(seen on four versions, from 7.8.27 to 7.11.3). So its rules aren't in force in the real project, whatever a run's results say. "
                "Correct that setting, or move it to your global Kilo config if it needs the {env:...} or {file:...}"
            ))
    return said


def _drop_servers_with_a_reference_in_a_header(mcp: object) -> None:
    """Remove each MCP server whose `headers` holds a closed {env:...} or {file:...}: Kilo drops only that one server and keeps the rest of the config.

    Servers live both directly under `mcp` and under a nested `mcp.servers`; `servers` there is the group, not a server.
    """
    if not isinstance(mcp, dict):
        return
    nested = mcp.get("servers")
    groups = [(mcp, [name for name in list(mcp) if name != "servers"])]
    if isinstance(nested, dict):
        groups.append((nested, list(nested)))
    for group, names in groups:
        for name in names:
            if isinstance(group[name], dict) and _header_holds_a_reference(group[name].get("headers")):
                del group[name]


def _header_holds_a_reference(headers: object) -> bool:
    """True if an MCP server's `headers` has a name or a string value with a closed {env:...} or {file:...} (REFERENCE)."""
    return isinstance(headers, dict) and any(
        isinstance(text, str) and REFERENCE.search(text) for name, value in headers.items() for text in (name, value)
    )


def _already_named_as_ignored(found: set[str], key: str) -> bool:
    """True if `found` already gives a reason Kilo ignores the config for the setting `key`, so its shape isn't piled on as well."""
    return any(f'in "{key}"' in item or item == f'"{key}" (not an object)' for item in found)


def _shapes_kilo_cannot_read(config: dict) -> set[tuple[str, str]]:
    """Each (setting, reason) for a setting shaped the way another tool writes it, which has Kilo ignore the whole config (docs/load-order.md).

    An `mcp` server must be a local one with a `command` list, a remote one with a string `url`, or just an `{enabled: ...}` flag.
    `plugin` must be a list of strings; `enabled_providers` and `disabled_providers` must be arrays; a `formatter` or `lsp` entry's
    `command` must be an array; and a provider's `models` must be an object.
    """
    found = set()
    mcp = config.get("mcp")
    if isinstance(mcp, dict):
        for name, server in _mcp_servers(mcp):
            if isinstance(server, dict) and not _mcp_server_ok(server):
                found.add(("mcp", f'"mcp" (a server "{name}" Kilo can\'t read)'))
    plugin = config.get("plugin")
    if plugin is not None and not (isinstance(plugin, list) and all(isinstance(part, str) for part in plugin)):
        found.add(("plugin", '"plugin" (not a list of strings)'))
    for key in ("enabled_providers", "disabled_providers"):
        if key in config and not isinstance(config[key], list):
            found.add((key, f'"{key}" (not an array)'))
    providers = config.get("provider")
    for provider_name, entry in providers.items() if isinstance(providers, dict) else ():
        if isinstance(entry, dict) and "models" in entry and not isinstance(entry["models"], dict):
            found.add(("provider", f'"provider" (the "{provider_name}" models are not an object)'))
    for key in COMMAND_CONFIG_KEYS:
        section = config.get(key)
        for entry in section.values() if isinstance(section, dict) else ():
            if isinstance(entry, dict) and "command" in entry and not isinstance(entry["command"], list):
                found.add((key, f'"{key}" (a command Kilo can\'t read)'))
    return found


def _mcp_servers(mcp: dict) -> list[tuple[str, object]]:
    """Each (name, server) Kilo reads from an `mcp` setting: the entries of `mcp` itself, bar a nested `servers` group, and that group's own."""
    servers = [(name, server) for name, server in mcp.items() if name != "servers"]
    nested = mcp.get("servers")
    return servers + list(nested.items()) if isinstance(nested, dict) else servers


def _mcp_server_ok(server: dict) -> bool:
    """True if `server` is a shape Kilo reads: a local server with a `command` list of strings, a remote one with a string `url`, or just an `{enabled: bool}`."""
    if set(server) == {"enabled"} and isinstance(server.get("enabled"), bool):
        return True
    kind = server.get("type")
    if kind == "local":
        command = server.get("command")
        return isinstance(command, list) and all(isinstance(part, str) for part in command)
    return isinstance(server.get("url"), str) if kind == "remote" else False


def _kilo_reads(root: Path, path: str) -> bool:
    """True if Kilo takes a {file:...} that leads to `path` (_where_kilo_looks): a file that is there, in the project or the git repository around it."""
    file = os.path.normpath(root / path)
    repository = next((folder for folder in (root, *root.parents) if _is_present(folder / ".git")), root)
    return os.path.isfile(file) and Path(file).resolve().is_relative_to(repository)


# A zero-width joiner or non-joiner between two characters that aren't ASCII, as emoji and some scripts are written with.
JOINER = re.compile(r"(?<=[^\x00-\x7f])[\u200c\u200d](?=[^\x00-\x7f])")


def code_span(text: str) -> str:
    """`text` as a Markdown code span: on one line, with no backtick to close it early."""
    shown = one_line(text).replace("`", "'") or "(empty)"
    return f"`{shown}`"


def one_line(text: str) -> str:
    """`text` on one line, with a ? for each character that can't be printed, such as one that moves a terminal's cursor.

    An invisible joiner stays between two characters beyond ASCII, as in an
    emoji or a Persian word. Elsewhere it would only make a name look like another.
    """
    text = " ".join(text.split())
    joins = {match.start() for match in JOINER.finditer(text)}
    return "".join(character if character.isprintable() or index in joins else "?" for index, character in enumerate(text))


def not_staged_reason(
    target: str, project_dir: Path, relative: str, staged: dict[str, str], *, evals_path: Path | None = None
) -> str | None:
    """Say which rule leaves a project file out of what `target`'s loader staged, for validation.

    Args:
        target: "kilo" or "claude-code".
        project_dir: the project folder, as given to the loader.
        relative: the file, relative to the project, with "/" separators.
        staged: what the loader staged from project_dir.
        evals_path: the evals path the loader was given.

    Returns:
        None if the file was staged (for claude-code, also under a name
        differing only in case, and for AGENTS.md when any instruction file
        was staged: see claude_code_instructions); otherwise the
        first rule that leaves it out, as a clause such as "it is a symlink, ...".

    Raises:
        FileNotFoundError, ValueError: project_dir is missing or isn't a folder.
    """
    root = _project_root(project_dir)
    path = PurePosixPath(relative)
    relative = path.as_posix()  # ./AGENTS.md and .//AGENTS.md name AGENTS.md
    if relative in staged or files_renamed(target, root, staged).get(relative) in staged:
        return None
    if target == "claude-code" and claude_code_instructions(relative, staged):
        return None
    if relative.startswith("~") or path.is_absolute() or ".." in path.parts:
        return "it isn't a path inside the project"
    if reason := _unsafe_to_stage(root, relative, _evals_folder(evals_path)):
        return reason
    if target == "claude-code":
        reasons = files_not_staged_reasons(target, root)  # a file under the evals path was answered above
        if relative in reasons:
            return f"the claude-code loader stages only what Claude Code reads, and this file is left out: {reasons[relative]}"
        return (
            f"the claude-code loader stages only {', '.join(CLAUDE_CODE_INSTRUCTIONS)}, "
            f"the files under {' and '.join(f'{folder}/' for folder in CLAUDE_CODE_ASSET_DIRS)}, "
            f"and the {CLAUDE_PERMISSIONS} block of {CLAUDE_SETTINGS}"
        )
    left_out = dict(_load_kilo(root, evals_path)[1])
    if relative in left_out:
        return f"it is {'' if left_out[relative] == NOT_UTF8_REASON else 'left out: '}{left_out[relative]}"
    if any(path.is_relative_to(folder) for folder in (*KILO_RULE_DIRS, *KILO_WORKFLOW_DIRS)):
        return "Kilo reads only the .md files directly in the rules and workflows folders"
    return (
        "the kilo loader stages only Kilo config, root AGENTS.md, CLAUDE.md and CONTEXT.md, the .kilo and .kilocode "
        "asset, rules and workflows folders, .claude/skills/, .agents/skills/, .kilocodemodes, the legacy "
        ".kilocoderules files, and files an instructions pattern matches"
    )


def _unsafe_to_stage(root: Path, relative: str, evals: "_EvalsFolder | None") -> str | None:
    """Why no loader stages `relative`, a path inside the project, whatever names it; None if one may."""
    full = root / relative
    if not _is_present(full):
        return "the project has no such file"
    if _under(full, evals):
        return "it is under the evals path, whose files are never staged"
    if _linked_below(root, full):
        return "it is a symlink, or inside a symlinked folder, and nothing is staged through a link"
    if not full.is_file():
        return "it is a folder, not a file" if full.is_dir() else "it isn't a regular file"
    excluded = next((part for part in PurePosixPath(relative).parts if part.casefold() in EXCLUDED_DIRS), None)  # .GIT is .git to a Mac's disk
    if excluded:
        return f"it is inside {excluded}/, which is never staged"
    if not _is_safe_file(full):
        return f".env files are never staged, except {', '.join(sorted(SAFE_ENV_FILES)[:-1])} and {sorted(SAFE_ENV_FILES)[-1]}"
    return None


def set_external_directory(files: dict[str, str], action: str) -> dict[str, str]:
    """Return a copy of project files with each Kilo config's test policy set."""
    updated = dict(files)
    config_paths = [path for path in CONFIG_PATHS if path in updated]
    if not config_paths:
        raise ValueError("no Kilo config file found in project assets")
    for path in config_paths:
        config = parse_jsonc(updated[path])
        config.setdefault("permission", {})["external_directory"] = action
        updated[path] = json.dumps(config, indent=2)
    return updated


def _walk_files(root: Path, allowed_root: Path, evals: "_EvalsFolder | None" = None, passed_by: list[Path] | None = None):
    """Yield (path relative to `root`, path) for each safe regular file under `root`, in path order.

    Nothing is reached through a symlink, and the excluded folders and the
    evals folder are never looked in. Each symlink and .env file under `root`
    is added to `passed_by`, for the report to name.
    """
    passed_by = [] if passed_by is None else passed_by
    allowed_root = allowed_root.resolve()
    if not root.is_dir() or _linked_below(allowed_root, root) or _under(root, evals):
        return
    if not root.resolve().is_relative_to(allowed_root):
        return
    for path in sorted(_tree_files(root, evals, passed_by)):
        if not _is_safe_file(path):
            passed_by.append(path)
        elif path.resolve().is_relative_to(allowed_root):
            yield path.relative_to(root).as_posix(), path


def _tree_files(directory: Path, evals: "_EvalsFolder | None", passed_by: list[Path]):
    for child in _folder_entries(directory, evals):
        if child.is_symlink():
            passed_by.append(child)
        elif child.is_dir():
            yield from _tree_files(child, evals, passed_by)
        elif child.is_file():
            yield child


def _instruction_matches(root: Path, pattern: str, evals: "_EvalsFolder | None" = None) -> list[Path]:
    """The paths under `root` that an `instructions` pattern matches, as Kilo matches them (see UNEXPANDED_GLOB).

    The excluded folders and the evals folder are never looked in.

    Raises:
        ValueError: the pattern reaches outside the project (absolute, "~/" or ".."), uses
            glob syntax that isn't expanded here, or expands to more than
            MAX_BRACE_ALTERNATIVES patterns.
    """
    try:
        expanded = _expand_braces(pattern)
    except _TooManyAlternatives:
        raise ValueError(
            f"project instruction pattern {pattern!r} expands to more than {MAX_BRACE_ALTERNATIVES} patterns; "
            "split it into smaller ones"
        ) from None
    for candidate in [pattern, *expanded]:
        if _leaves_the_project(candidate):
            raise ValueError(f"project instruction path must stay inside the project: {pattern!r}")
    if UNEXPANDED_GLOB.search(pattern):
        raise ValueError(
            f"project instruction pattern {pattern!r} uses glob syntax Whitney doesn't expand as Kilo does; "
            "use *, ?, **, [...], [!...] and {a,b} only"
        )
    matches = {}
    for alternative in expanded:
        parts = []
        for part in alternative.split("/"):
            # "a/**/**/b" matches what "a/**/b" does; walking each "**" again would only repeat the work.
            if part not in ("", ".") and not (part == "**" and parts[-1:] == ["**"]):
                parts.append(part)
        matches.update(dict.fromkeys(_glob_parts(root, parts, evals)))
    return list(matches)


class _TooManyAlternatives(Exception):
    """A brace pattern expands past MAX_BRACE_ALTERNATIVES."""


def _expand_braces(pattern: str) -> list[str]:
    """`pattern` with each {a,b} group expanded, innermost first; one without a closing brace is kept as written.

    Raises:
        _TooManyAlternatives: past MAX_BRACE_ALTERNATIVES, checked as they're made, so a huge pattern stops early.
    """
    start = None
    for index, char in enumerate(pattern):
        if char == "{":
            start = index
        elif char == "}" and start is not None:
            head, options, tail = pattern[:start], pattern[start + 1 : index].split(","), pattern[index + 1 :]
            expanded = []
            for option in options:
                expanded += _expand_braces(head + option + tail)
                if len(expanded) > MAX_BRACE_ALTERNATIVES:
                    raise _TooManyAlternatives
            return expanded
    return [pattern]


def _glob_parts(directory: Path, parts: list[str], evals: "_EvalsFolder | None" = None):
    """Yield what the path segments `parts` match below `directory`; "**" matches any number of segments."""
    if not parts:
        yield directory
        return
    head, rest = parts[0], parts[1:]
    if head == "**":
        yield from _glob_parts(directory, rest, evals)  # no segments
    flags = re.IGNORECASE if GLOB_CASE_BLIND else 0
    for child in _folder_entries(directory, evals):
        if head == "**":
            yield from _glob_parts(child, parts, evals)  # one segment more; a file yields itself only when nothing follows
        elif re.fullmatch(fnmatch.translate(head), child.name, flags):
            yield from _glob_parts(child, rest, evals)


def _folder_entries(directory: Path, evals: "_EvalsFolder | None" = None) -> list[Path]:
    """The entries of `directory`, leaving out the excluded folders and the evals folder, which are never looked in.

    A symlinked folder is never looked in: a link to / or to a parent would have ** walk the disk, or loop.
    """
    if directory.is_symlink() or not directory.is_dir():
        return []
    return [
        child for child in sorted(directory.iterdir())
        if child.name not in EXCLUDED_DIRS and not (evals is not None and child.is_dir() and _is_evals(child, evals))
    ]


def _is_evals(folder: Path, evals: "_EvalsFolder") -> bool:
    try:
        info = folder.stat()
    except OSError:
        return False
    return (info.st_dev, info.st_ino) == evals.identity


def _direct_md_files(root: Path, folder: str, evals: "_EvalsFolder | None", passed_by: list[Path]) -> list[str]:
    """The project-relative paths of the files Kilo reads from a rules or workflows `folder`: regular *.md files directly in it.

    Each *.md that is a symlink is added to `passed_by`, for the report to name.
    """
    directory = root / folder
    if not directory.is_dir() or _linked_below(root, directory) or _under(directory, evals):
        return []
    documents = [path for path in sorted(directory.iterdir()) if path.name.endswith(".md")]
    passed_by += [path for path in documents if path.is_symlink()]
    return [f"{folder}/{path.name}" for path in documents if _is_project_file(root, f"{folder}/{path.name}") and _is_safe_file(path)]


def _first_link(root: Path, relative: str) -> Path | None:
    """The symlink that keeps `relative` from being staged, the file or a folder above it, or None if there is none or nothing is there."""
    path = root / relative
    links = [part for part in (path, *path.parents) if part != root and part.is_relative_to(root) and part.is_symlink()]
    return links[-1] if links and _is_present(path) else None


def _linked_below(root: Path, path: Path) -> bool:
    """True if `path`, or a folder between `root` and it, is a symlink, so nothing staged is reached through a link."""
    while path != root and path != path.parent:  # the second stops at / for a path not under root
        if path.is_symlink():
            return True
        path = path.parent
    return False


def _is_kilo_file(root: Path, relative: str, evals) -> bool:
    """True if the Kilo loader may stage `relative`: a regular file in the project, reached through no symlink, not under the evals path."""
    path = root / relative
    return _is_project_file(root, relative) and not _linked_below(root, path) and not _under(path, evals)


def _is_present(path: Path) -> bool:
    return os.path.lexists(path)  # a broken link is still named, and a name too long for the disk is one that isn't there


def _not_staged(target: str, project_dir: Path, evals_path: Path | None, hooks: bool) -> tuple[list[str], dict[str, str]]:
    root = _project_root(project_dir)
    if target != "claude-code":
        try:
            left_out = _load_kilo(root, evals_path)[1]
        except ValueError:  # a project the loader refuses stages nothing, so the refusal, not this list, says why
            return [], {}
        return _capped([], left_out)
    sources = _claude_code_sources(root)
    imports = _claude_code_imports(root, _readable(root, sources), _evals_folder(evals_path))
    first = [
        (_spelled(root, relative), _instruction_reason(root, relative))
        for relative in CLAUDE_CODE_ROOT_FILES
        if relative not in sources and _is_present(root / relative) and _spelled(root, relative) not in imports.files
    ]
    first += imports.left_out  # in the order written: the report most needs to name them, so the cap never hides one
    others = []
    folder_instructions = {name.casefold() for name in (DOT_CLAUDE_MD, DOT_AGENTS_MD)}
    entries = [entry for entry in _unstaged_claude_entries(root, sources, hooks) if entry[0] not in imports.files]
    if not any(name == f"{CLAUDE_CODE_DIR}/" for name, _ in entries):  # a .claude/ named whole says it all
        evals = _evals_folder(evals_path)
        entries += _claude_code_assets(root, evals, hooks)[1]
        staged, about_settings = _claude_code_settings(root, evals, hooks)
        if staged or about_settings:  # the file is staged, or left out for a reason of its own
            entries = [entry for entry in entries if entry[0] != CLAUDE_SETTINGS] + about_settings
    for name, reason in sorted(entries):
        # .claude/'s instruction files, in any spelling, go ahead of the cap: the report most needs to name them.
        (first if name.casefold() in folder_instructions else others).append((name, reason))
    return _capped(first, others)


def _readable(root: Path, sources: list[str]) -> dict[str, str]:
    """{name: text} for each of `sources` that can be read as UTF-8; the loader, not the report, says why one can't."""
    return {source: text for source in sources if (text := _utf8_or_none(root / source)) is not None}


def _utf8_or_none(path: Path) -> str | None:
    """The file's text, or None if it can't be read or isn't UTF-8."""
    try:
        return _decoded(path)
    except (OSError, UnicodeDecodeError):
        return None


def _capped(first: list[tuple[str, str]], others: list[tuple[str, str]]) -> tuple[list[str], dict[str, str]]:
    """The names and reasons files_not_staged gives: all of `first`, then `others` up to NOT_STAGED_LIMIT, counting the rest."""
    shown = first + others[:NOT_STAGED_LIMIT]
    names = [name for name, _ in shown]
    if len(others) > NOT_STAGED_LIMIT:
        names.append(f"and {len(others) - NOT_STAGED_LIMIT} more")
    return names, dict(shown)


def _instruction_reason(root: Path, relative: str) -> str:
    # Only reached for a file that wasn't staged, and isn't a symlinked .claude's: those are named as the folder.
    if relative == CLAUDE_LOCAL_MD:
        return LOCAL_REASON
    if _is_staged_claude_code_file(root, relative):
        return IGNORED_REASON  # stageable but not staged: an AGENTS.md beside a CLAUDE.md
    return UNSAFE_REASON


def _claude_code_sources(root: Path) -> list[str]:
    """The instruction files to stage: the group Claude Code reads, less any that can't be staged safely."""
    # A symlinked .claude is never followed, even to a folder inside the project: no staged file is reached by a link.
    linked = (root / CLAUDE_CODE_DIR).is_symlink()
    return [relative for relative in _claude_code_group(root) if _is_staged_claude_code_file(root, relative, linked)]


def _claude_code_group(root: Path) -> tuple[str, ...]:
    """CLAUDE_MD_FILES if either is there, even one that can't be staged, as Claude Code would see it; else AGENTS_MD_FILES."""
    return CLAUDE_MD_FILES if any(_is_there(root / relative) for relative in CLAUDE_MD_FILES) else AGENTS_MD_FILES


def _hidden_by_claude_md(root: Path) -> str:
    """For the no-instructions error: the CLAUDE.md files that hide AGENTS.md but can't be staged, or ""."""
    if _claude_code_group(root) != CLAUDE_MD_FILES:
        return ""
    linked = (root / CLAUDE_CODE_DIR).is_symlink()
    hidden = [relative for relative in CLAUDE_MD_FILES if _is_there(root / relative)]
    names = " and ".join(_spelled(root, relative) for relative in hidden)
    reasons = "; ".join(
        f"{CLAUDE_CODE_DIR}/ is a symlink" if linked and relative == DOT_CLAUDE_MD else UNSAFE_REASON
        for relative in hidden
    )
    return (
        f". {names} would be read by Claude Code instead of AGENTS.md, but Whitney doesn't stage "
        f"{'it' if len(hidden) == 1 else 'them'} ({reasons}). Replace a link with the file it points to, or remove it."
    )


def _read_instruction(path: Path) -> str:
    try:
        return _read_text(path)
    except OSError as error:  # an unreadable file would otherwise stop the run with a bare PermissionError
        raise ValueError(f"{path} is an instruction file to stage, but it can't be read: {error.strerror}") from error


def _is_there(path: Path) -> bool:
    try:
        return _is_present(path)
    except OSError:  # inside a .claude/ that can't be read, which Claude Code couldn't read either
        return False


def _claude_code_settings(root: Path, evals: "_EvalsFolder | None", hooks: bool) -> tuple[dict[str, str], list[tuple[str, str]]]:
    """The project's settings cut down to the rule lists of its `permissions` block, with `hooks` what _claude_code_hooks stages too, and (name, reason) for what that leaves out.

    Nothing is staged from a file that is a symlink, under the evals path,
    or has neither that block nor a hook: _unstaged_claude_entries names such a file
    with the rest of .claude/. One that can't be read as a JSON object, or
    whose `permissions` isn't one, is left out and named here with why.
    Each other key of the file is named as "<file> (<key>)", each
    key of the block that isn't a list of rules (CLAUDE_RULE_LISTS) as
    "<file> (permissions.<key>)", and with `hooks` each other type of hook
    as "<file> (hooks.<event>: <type>)".
    """
    if _under(root / CLAUDE_SETTINGS, evals):
        return {}, []
    try:
        settings = _read_claude_settings(root)
    except ValueError as e:
        return {}, [(CLAUDE_SETTINGS, str(e))]
    if settings is None:
        return {}, []
    from_hooks, other_hooks = _claude_code_hooks(settings) if hooks else ({}, [])
    if not (CLAUDE_PERMISSIONS in settings or claude_hooks.entries(settings) or from_hooks):
        return {}, []
    permissions = settings.get(CLAUDE_PERMISSIONS, {})
    if not isinstance(permissions, dict):
        return {}, [(CLAUDE_SETTINGS, NOT_PERMISSIONS_REASON)]
    rules = {key: value for key, value in permissions.items() if key in CLAUDE_RULE_LISTS and isinstance(value, list)}
    accounted_for = {CLAUDE_PERMISSIONS, *from_hooks, *((HOOKS,) if hooks else ())}
    left_out = [
        (f"{CLAUDE_SETTINGS} ({key})", SETTINGS_WITH_HOOKS_REASON if hooks else SETTINGS_REASONS.get(key, SETTINGS_KEY_REASON))
        for key in settings if key not in accounted_for
    ]
    left_out += [(f"{CLAUDE_SETTINGS} ({CLAUDE_PERMISSIONS}.{key})", RULE_LISTS_REASON) for key in permissions if key not in rules]
    staged = {**({CLAUDE_PERMISSIONS: rules} if CLAUDE_PERMISSIONS in settings else {}), **from_hooks}
    return {CLAUDE_SETTINGS: json.dumps(staged, indent=2) + "\n"} if staged else {}, left_out + other_hooks


def _claude_code_hooks(settings: dict) -> tuple[dict, list[tuple[str, str]]]:
    """What a run with hooks on stages of the settings beside their rules, and (name, reason) for the hooks it leaves out.

    A project that turns its hooks off has that switch staged, or its skills'
    own hooks would run here and not for the team.
    """
    if claude_hooks.turned_off(settings):
        return {claude_hooks.OFF: True}, [(f"{CLAUDE_SETTINGS} ({HOOKS})", HOOKS_OFF_REASON)] if HOOKS in settings else []
    commands, others = claude_hooks.to_stage(settings)
    if settings.get(HOOKS) and not (commands or others):
        return {}, [(f"{CLAUDE_SETTINGS} ({HOOKS})", NO_HOOK_REASON)]
    named = {f"{HOOKS}.{event}: {kind}" if kind else f"{HOOKS}.{event}": HOOK_TYPE_REASON if kind else NO_HOOK_REASON for event, _, kind in others}
    return {HOOKS: commands} if commands else {}, [(f"{CLAUDE_SETTINGS} ({name})", reason) for name, reason in named.items()]


def _read_claude_settings(root: Path) -> dict | None:
    """The whole of the project's .claude/settings.json, or None if there is no such regular file or it is reached by a symlink.

    Raises:
        ValueError: the file can't be read as a JSON object, in the words the report uses.
    """
    linked = (root / CLAUDE_CODE_DIR).is_symlink()
    if not _is_staged_claude_code_file(root, CLAUDE_SETTINGS, linked):
        return None
    try:
        settings = json.loads((root / CLAUDE_SETTINGS).read_bytes())
    except (OSError, ValueError) as e:  # not UTF-8 and not JSON are both a ValueError
        raise ValueError(NOT_SETTINGS_REASON) from e
    if not isinstance(settings, dict):
        raise ValueError(NOT_SETTINGS_REASON)
    return settings


def _is_staged_claude_code_file(root: Path, relative: str, linked: bool = False) -> bool:
    if not relative.startswith(f"{CLAUDE_CODE_DIR}/"):
        return _is_project_file(root, relative)
    if linked:
        return False
    try:
        return _is_project_file(root, relative)
    except OSError:  # Python 3.11 and 3.12 raise inside an unreadable .claude/; 3.14 returns False
        return False


def _unstaged_claude_entries(root: Path, sources: list[str], hooks: bool) -> list[tuple[str, str]]:
    folder = root / CLAUDE_CODE_DIR
    whole = [(f"{CLAUDE_CODE_DIR}/", WHOLE_REASON)]
    if folder.is_symlink():
        return whole
    if not folder.is_dir():
        return []
    try:  # an unreadable folder or entry is named, not allowed to stop the task being built
        entries = list(folder.iterdir())
        names = [entry.name for entry in entries]
        instructions = {
            _on_disk_name(names, PurePosixPath(relative).name): relative
            for relative in (DOT_CLAUDE_MD, DOT_AGENTS_MD)
            if _is_present(root / relative)
        }
        items = []
        for entry in entries:
            relative = instructions.get(entry.name)
            if relative is None:
                is_folder = not entry.is_symlink() and entry.is_dir()
                name = f"{CLAUDE_CODE_DIR}/{entry.name}"
                if name not in _asset_dirs(hooks):
                    items.append((f"{name}{'/' if is_folder else ''}", REST_REASON))
                elif not is_folder:  # a skills or agents that is a link, or a file, holds nothing to stage
                    items.append((name, UNSAFE_REASON if entry.is_symlink() else REST_REASON))
            elif relative not in sources:
                items.append((f"{CLAUDE_CODE_DIR}/{entry.name}", _instruction_reason(root, relative)))
        return items
    except OSError:
        return whole


def _spelled(root: Path, relative: str) -> str:
    # Names are looked up as the filesystem does, so on a case-insensitive disk "CLAUDE.md"
    # finds claude.md. The report names the file as the folder spells it.
    path = PurePosixPath(relative)
    try:
        names = [entry.name for entry in (root / path.parent).iterdir()]
    except OSError:  # a folder that can't be listed keeps the name the file was found by
        return relative
    return (path.parent / _on_disk_name(names, path.name)).as_posix()


def _on_disk_name(names: list[str], wanted: str) -> str:
    # Called only for a name the filesystem found, so one of `names` matches it, ignoring case.
    matches = [name for name in names if name.casefold() == wanted.casefold()]
    return wanted if wanted in matches else matches[0]


@dataclass(frozen=True)
class _EvalsFolder:
    """The evals path, resolved, and its identity on disk (device and inode)."""

    path: Path
    identity: tuple[int, int]


def _evals_folder(evals_path: Path | None) -> _EvalsFolder | None:
    """`evals_path` as an _EvalsFolder, or None if there is none: a folder that isn't there holds nothing."""
    if evals_path is None:
        return None
    path = Path(evals_path).expanduser().resolve()
    try:
        info = path.stat()
    except OSError:
        return None
    return _EvalsFolder(path, (info.st_dev, info.st_ino))


def _evals_root(root: Path, evals_path: Path | None) -> _EvalsFolder | None:
    """The evals path, for _under.

    Raises:
        ValueError: the project is inside it, so every file would be left out.
    """
    evals = _evals_folder(evals_path)
    if _under(root, evals):
        raise ValueError(f"project path {root} is inside the evals path {evals.path}, whose files are never staged")
    return evals


def _under(path: Path, evals: _EvalsFolder | None) -> bool:
    """True if `path` is the evals folder or inside it.

    Folders are compared by identity, not by spelling: on a case-insensitive
    disk Evals/ is evals/, and a project path may be spelled either way.
    """
    # A folder that isn't there, or can't be looked at, can't be the evals folder.
    return evals is not None and any(_is_evals(folder, evals) for folder in (path, *path.parents))


def _project_root(project_dir: Path) -> Path:
    root = Path(project_dir).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError(f"project path is not a directory: {root}")
    return root


def _is_project_file(root: Path, relative: str) -> bool:
    path = root / relative
    return path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(root)


def _is_safe_file(path: Path) -> bool:
    """False for a .env file or a backup copy of one, except SAFE_ENV_FILES.

    The excluded folders are kept out where the project is walked (_folder_entries) and in
    not_staged_reason, by their names inside the project only: the folders above it, which may
    be called node_modules or .venv, say nothing about its files.
    """
    name = path.name.lower()
    return not (BACKUP.sub("", name) == ".env" or name.startswith(".env.")) or name in SAFE_ENV_FILES


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise ValueError(f"template/config asset must be UTF-8 text: {path}") from error
