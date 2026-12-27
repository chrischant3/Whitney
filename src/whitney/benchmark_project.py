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

import yaml

from whitney import evidence, shipped_evals, targets
from whitney.agent import redact, redact_run
from whitney.project_files import (
    CONFIG_PATHS,
    KILO_MODES_FILE,
    OPENCODE_CONFIG_PATHS,
    files_not_staged,
    files_not_staged_reasons,
    files_renamed,
    ignored_by_kilo,
    load_project_files_for,
    load_template_files,
    project_hooks,
    rule_holders,
    turned_off,
    without_instructions,
)
from whitney.static_checks import parse_jsonc

PERMISSIONS_REASON = "left out of the staged config: this eval's agent gets no more than the eval's own permissions"
AGENT_REASON = "it sets permissions for an agent, which would come before this eval's own"
UNREADABLE_REASON = "its frontmatter can't be read, so it could set permissions for an agent, which would come before this eval's own"
# What only takes away: an `ask` too, which Kilo turns down where nobody can answer (but see _held on `bash`), and False in `tools`, an older form of `permission`.
TAKES_AWAY = ("ask", "deny", False)
# The files Kilo makes agents and commands of (project_files.KILO_ASSET_DIRS and KILO_WORKFLOW_DIRS), as a Mac's disk reads them.
AGENT_FILE = re.compile(r"\.kilo(?:code)?/(?:agents?|modes?|commands?|workflows)/.*\.md", re.IGNORECASE | re.DOTALL)
PERMISSION_SETTINGS = ("permission", "permissions", "tools")  # what sets permissions, in a Kilo config and in a file's frontmatter
# Kilo may read frontmatter that YAML refuses for what a line says, as in `description: Use it when: ...`, so Whitney then
# reads it without what its lines say. A line that opens a block of text (| or >) stays, for the lines in the block.
LINE_WITH_TEXT = re.compile(r"^([\w-]+):[ \t]*[^|>\s].*$", re.MULTILINE)
YAML_1_1_LINE_ENDS = re.compile("[\x85\u2028\u2029]")  # PyYAML ends a line at each. YAML 1.2 doesn't, so Kilo may not either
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
        in `not_staged`, and what a local run turns off, ahead of what the
        loader did.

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
    not_staged = files_not_staged(target, project_path, evals_path=shipped_evals.EVALS_DIR) if project_path else []
    if target == "kilo":
        left_out |= turned_off(files, not_staged)
    about = {
        "asset_source": "local project" if project_path else "template",
        "evaluation_assets": files,
        "renamed": files_renamed(target, project_path, files) if project_path else {},
        "not_staged": [*left_out, *not_staged],
        "not_staged_reasons": {
            **left_out,
            **(files_not_staged_reasons(target, project_path, evals_path=shipped_evals.EVALS_DIR) if project_path else {}),
        },
        "project_hooks": project_hooks(target, project_path) if project_path else [],
        "ignored_by_kilo": ignored_by_kilo(target, project_path, evals_path=shipped_evals.EVALS_DIR) if project_path else [],
    }
    return files, redact_run(about, secrets)  # a name that was left out can hold one too


def _within(permissions: Mapping[str, Any], files: Mapping[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """Kilo project files that can't widen `permissions`, and {name: reason} for each thing left out of them.

    A config keeps every rule that only takes away, and a file it doesn't
    need to change is staged as written. A file that makes an agent or a
    command is left out whole if its frontmatter sets permissions or can't be
    read, and .kilocodemodes always is, since the groups of each of its modes
    set them. One way to hide a rule isn't seen: a setting's name that Kilo
    fills in from `{env:NAME}`.
    """
    staged, left_out = {}, {}
    for path, text in files.items():
        reason = AGENT_REASON if path.casefold() == KILO_MODES_FILE else _agent_reason(text) if AGENT_FILE.fullmatch(path) else None
        if reason:
            left_out[path] = reason
            continue
        if path in (*CONFIG_PATHS, *OPENCODE_CONFIG_PATHS):
            config = parse_jsonc(text)
            taken = _hold_config(permissions, config) if isinstance(config, dict) else []
            if taken:
                text = json.dumps(config, indent=2)
                left_out |= {f"{path}: {name}": PERMISSIONS_REASON for name in taken}
        staged[path] = text
    return staged, left_out


def _agent_reason(text: str) -> str | None:
    """Why the text of a file that Kilo makes an agent or a command of can't be staged, or None if its frontmatter sets no permissions."""
    opening, _, settings = _frontmatter(text).partition("\n")
    if opening.strip("- \t"):  # `---js` or `---json`: written in another language than YAML
        return UNREADABLE_REASON
    settings = YAML_1_1_LINE_ENDS.sub("_", settings)
    for written in (settings, LINE_WITH_TEXT.sub(r"\1: text", settings)):
        try:
            read = yaml.safe_load(written)
        except (yaml.YAMLError, ValueError, RecursionError):  # a ValueError is for a date that isn't one
            continue
        # YAML can write a name in base64 too, which PyYAML reads as bytes.
        sets = isinstance(read, dict) and any(isinstance(key, bytes) or key in PERMISSION_SETTINGS for key in read)
        return AGENT_REASON if sets else None
    return UNREADABLE_REASON


def _frontmatter(text: str) -> str:
    """The lines from a file's opening `---` to the next, or to its end if there is no other, as Kilo reads them; "" without one."""
    text = text.removeprefix(BOM)
    return text.partition("\n---")[0] if text.startswith("---") else ""


def _hold_config(permissions: Mapping[str, Any], config: dict) -> list[str]:
    """Take what could widen `permissions` out of a Kilo config, its agents' own settings included, and return the names of what went."""
    taken = []
    for where, holder in rule_holders(config):
        for key in PERMISSION_SETTINGS:
            written = holder.get(key, "deny")
            if isinstance(written, dict):
                held = {tool: _held(permissions, tool, rule) for tool, rule in written.items()}
                # A rule of null is no rule in Kilo, but it replaces the benchmark's all the same.
                taken += [f"{where}{key}.{tool}" for tool in written if held[tool] is None or held[tool] != written[tool]]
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
    Nor does an `ask` for `bash`: Kilo's own agents, such as `explore`, add
    commands that they allow to the project's rules, and only a `deny` comes
    after those (seen on 7.8.28 and 7.11.3, 2026-12-26).
    """
    if (tool, rule) == ("bash", "ask") and permissions.get(tool) == "deny":
        return None
    if rule in TAKES_AWAY or permissions.get(tool) == "allow":
        return rule
    if isinstance(rule, dict) and tool not in permissions:
        return {pattern: action for pattern, action in rule.items() if action in TAKES_AWAY}
    return None
