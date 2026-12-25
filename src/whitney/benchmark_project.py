"""The project files a benchmark's agent works among.

The IFEvalCode and Harbor evals give an agent on the host prompts from a
downloaded dataset, so they grant it no shell and nothing outside its
temporary project. For Kilo those permissions are a config overlay, and a
project's own config and agents come after it, so whatever they allow would
win. The copy of the project that these evals stage is therefore held to the
benchmark's permissions first. The eval files' own evals aren't: what a
project allows is what they test.
"""

import json
import os
import re
from collections.abc import Mapping
from typing import Any

from whitney import evidence, shipped_evals, targets
from whitney.agent import redact, redact_run
from whitney.project_files import (
    CONFIG_PATHS,
    KILO_MODES_FILE,
    OPENCODE_CONFIG_PATHS,
    files_not_staged,
    files_not_staged_reasons,
    files_renamed,
    load_project_files_for,
    load_template_files,
    project_hooks,
    without_instructions,
)
from whitney.static_checks import parse_jsonc

PERMISSIONS_REASON = "left out of the staged config: this eval's agent gets no more than the eval's own permissions"
AGENT_REASON = "it sets permissions for an agent, which would come before this eval's own"
# What only takes away: an `ask` too, which Kilo turns down where nobody can answer, and False in `tools`, an older form of `permission`.
TAKES_AWAY = ("ask", "deny", False)
AGENT_SECTIONS = ("agent", "mode", "command")  # the sections of a Kilo config whose entries can have permissions of their own
# The files Kilo makes agents and commands of (project_files.KILO_ASSET_DIRS and KILO_WORKFLOW_DIRS), as a Mac's disk reads them.
AGENT_FILE = re.compile(r"\.kilo(?:code)?/(?:agents?|modes?|commands?|workflows)/.*\.md", re.IGNORECASE)
# A key of a file's frontmatter that sets permissions, in any of YAML's ways to write one, or an escape that could spell it.
PERMISSION_KEY = re.compile(r"""(?<![\w-])(?:permission|tools)["']?\s*:|\\[xuU]""")
BOM = "\ufeff"


def benchmark_project(
    target: str,
    variant: str,
    permissions: Mapping[str, Any],
    project_path: str | None = None,
    api_key_env: str | None = None,
    base_url: str | None = None,
) -> tuple[dict[str, str], dict[str, Any]]:
    """The files a benchmark stages for its agent, and what its log records about them.

    Args:
        target: "kilo" or "claude-code".
        variant: "template", or "baseline" for the files without the instructions.
        permissions: the benchmark's own permissions for `target`.
        project_path: the project to read; the target's template if None.
        api_key_env, base_url: the run's, as in whitney.tasks.agents_md.

    Returns:
        (path to text, task metadata). For Kilo the files are held to
        `permissions` (_within), and the metadata names what that left out
        in `not_staged`, ahead of what the loader did.

    Raises:
        ValueError: a file holds one of the run's own secrets. Inspect logs
            every file the agent is given, and the report prints them.
        FileNotFoundError, ValueError: as the target's loader raises them.
    """
    if project_path:
        files = load_project_files_for(target, project_path, evals_path=shipped_evals.EVALS_DIR)
    else:
        files = load_template_files(targets.template_dir(target))
    if variant == "baseline":
        files = without_instructions(target, files)
    left_out: dict[str, str] = {}
    if target == "kilo":  # Claude Code's `deny` is in its --settings, and wins over any `allow` of the project's
        files, left_out = _within(permissions, files)
    secrets = evidence.run_secrets(target, "local", api_key_env, os.environ, base_url)
    for path, text in files.items():
        if redact(path + "\n" + text, secrets) != path + "\n" + text:
            raise ValueError(
                f"{redact(path, secrets)} holds the value of a secret this run is given, and Inspect logs every file it stages; "
                "take the value out of the file, or give the run another key"
            )
    about = {
        "asset_source": "local project" if project_path else "template",
        "evaluation_assets": files,
        "renamed": files_renamed(target, project_path, files) if project_path else {},
        "not_staged": [*left_out, *(files_not_staged(target, project_path, evals_path=shipped_evals.EVALS_DIR) if project_path else [])],
        "not_staged_reasons": {
            **left_out,
            **(files_not_staged_reasons(target, project_path, evals_path=shipped_evals.EVALS_DIR) if project_path else {}),
        },
        "project_hooks": project_hooks(target, project_path) if project_path else [],
    }
    return files, redact_run(about, secrets)  # a name that was left out can hold one too


def _within(permissions: Mapping[str, Any], files: Mapping[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """Kilo project files that can't widen `permissions`, and {name: reason} for each thing left out of them.

    A config keeps every rule that only takes away, and a file it doesn't
    need to change is staged as written. A file that makes an agent or a
    command is left out whole if its frontmatter sets permissions, and
    .kilocodemodes always is, since the groups of each of its modes do.
    Two ways to hide a rule aren't seen: a frontmatter key written as a YAML
    alias, and a setting's name that Kilo fills in from `{env:NAME}`.
    """
    staged, left_out = {}, {}
    for path, text in files.items():
        if path.casefold() == KILO_MODES_FILE or (AGENT_FILE.fullmatch(path) and PERMISSION_KEY.search(_frontmatter(text))):
            left_out[path] = AGENT_REASON
            continue
        if path in (*CONFIG_PATHS, *OPENCODE_CONFIG_PATHS):
            config = parse_jsonc(text)
            taken = _hold_config(permissions, config) if isinstance(config, dict) else []
            if taken:
                text = json.dumps(config, indent=2)
                left_out |= {f"{path}: {name}": PERMISSIONS_REASON for name in taken}
        staged[path] = text
    return staged, left_out


def _frontmatter(text: str) -> str:
    """The lines from a file's opening `---` to the next, or to its end if there is no other, as Kilo reads them; "" without one."""
    text = text.removeprefix(BOM)
    return text.partition("\n---")[0] if text.startswith("---") else ""


def _hold_config(permissions: Mapping[str, Any], config: dict) -> list[str]:
    """Take what could widen `permissions` out of a Kilo config, its agents' own settings included, and return the names of what went."""
    holders = [("", config)]
    for section in AGENT_SECTIONS:
        entries = config.get(section)
        if isinstance(entries, dict):
            holders += [(f"{section}.{name}.", entry) for name, entry in entries.items() if isinstance(entry, dict)]
    taken = []
    for where, holder in holders:
        for key in ("permission", "tools"):
            written = holder.get(key, "deny")
            if isinstance(written, dict):
                held = {tool: _held(permissions, tool, rule) for tool, rule in written.items()}
                taken += [f"{where}{key}.{tool}" for tool in written if held[tool] != written[tool]]
                holder[key] = {tool: rule for tool, rule in held.items() if rule is not None}
            elif written not in TAKES_AWAY:  # one action for every tool
                taken.append(f"{where}{key}")
                del holder[key]
    return taken


def _held(permissions: Mapping[str, Any], tool: str, rule: Any) -> Any:
    """What of a project's `rule` for `tool` can't widen `permissions`, or None.

    A set of patterns replaces the benchmark's one action for the tool whole,
    and leaves each command it doesn't name to Kilo's own rules, which allow
    some. So for a tool the benchmark denies, not even a set of denials stays.
    """
    if rule in TAKES_AWAY or permissions.get(tool) == "allow":
        return rule
    if isinstance(rule, dict) and tool not in permissions:
        return {pattern: action for pattern, action in rule.items() if action in TAKES_AWAY}
    return None
