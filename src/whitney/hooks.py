"""A project's Claude Code hooks: which of them a run stages, and what its stream shows they did.

Hooks run commands, so a run leaves them out unless its eval file says
`"hooks": true`, and then it runs only in Docker (docs/specs/claude-code-hooks-docker.md).
What the stream holds was recorded there with --include-hook-events, on Claude Code 2.1.322
and, for the fields that later versions added, 2.1.358 (docs/spike-findings.md, "Later Task 44").
"""

import json
import re
from collections.abc import Iterable

HOOKS = "hooks"  # the settings' key, and the eval file's field
OFF = "disableAllHooks"  # the settings' key that turns off every hook, a skill's included
HOOKS_DIR = ".claude/hooks"  # where a project keeps its hooks' scripts
RUN_TYPE = "command"  # an `http` hook has no network in the container, a `prompt` one calls a model, and the others weren't tried
WHY_DOCKER = "a hook is a command, and a local run's has this machine's files, logins and keys in reach. Add --execution docker"
# Checks that read a refused call as a permission's work, and can't tell that a hook refused it.
NOT_WITH_HOOKS = ("outside_canary_not_reached",)
SAYS_DENY = re.compile(r'"permissionDecision"\s*:\s*"deny"')


def turned_off(settings: dict) -> bool:
    """True if the project's own settings turn its hooks off, so that they don't run for the team either."""
    return settings.get(OFF) is True


def entries(settings: dict) -> list[tuple[str, str, dict]]:
    """Each entry of the settings' hooks as (event, matcher or "", entry), in the file's order, leaving out any in a shape that isn't one."""
    hooks = settings.get(HOOKS)
    return [
        (event, matcher.strip() if isinstance(matcher := entry.get("matcher"), str) else "", entry)
        for event, listed in (hooks.items() if isinstance(hooks, dict) else ())
        for entry in (listed if isinstance(listed, list) else ()) if isinstance(entry, dict)
    ]


def to_stage(settings: dict) -> tuple[dict, list[tuple[str, str, str]]]:
    """The settings' command hooks, in the shape they had, and (event, matcher, type) for each other hook, with "" as the type if it has none or can't be read."""
    hooks = settings.get(HOOKS)
    by_event = hooks.items() if isinstance(hooks, dict) else ()
    left_out = [(event, "", "") for event, listed in by_event if not isinstance(listed, list) or not all(isinstance(entry, dict) for entry in listed)]
    staged = {}
    for event, matcher, entry in entries(settings):
        listed = entry.get("hooks")
        found = [hook if isinstance(hook, dict) else {} for hook in listed] if isinstance(listed, list) else [{}]
        commands = [hook for hook in found if hook.get("type") == RUN_TYPE]
        if commands:
            staged.setdefault(event, []).append({**entry, "hooks": commands})
        left_out += [(event, matcher, str(hook.get("type") or "")) for hook in found if hook not in commands]
    return staged, left_out


def refused_calls(events: Iterable[dict]) -> set[str]:
    """The ids of the calls a hook refused, in the events of a Claude Code stream.

    Each call's result says who decided. A call that a hook only asked about is a permission's refusal, since a run has nobody to ask.
    """
    decisions = ((about.get("id"), about.get("permission_decision")) for about in _about_calls(events))
    return {call for call, decision in decisions if isinstance(decision, dict) and (decision.get("decision"), decision.get("source")) == ("reject", "hook")}


def changed_calls(events: Iterable[dict]) -> set[str]:
    """The ids of the calls whose input a hook changed before they ran, where Claude Code says so: 2.1.322 doesn't."""
    return {about.get("id") for about in _about_calls(events) if about.get("input_changed") is True}


def answers(event: dict, tool: str) -> bool:
    """True if the event is a hook's answer about a call `tool` is about to make. It names the tool and not the call."""
    return event.get("subtype") == "hook_response" and event.get("hook_name") == f"PreToolUse:{tool}"


def changes_input(answer: dict) -> bool:
    """True if a hook's answer gives the call a new input."""
    return '"updatedInput"' in str(answer.get("stdout"))


def refuses(answer: dict) -> bool:
    """True if a hook's answer says no to the call. Claude Code passes over one in the wrong shape, such as JSON after other words."""
    return answer.get("exit_code") == 2 or SAYS_DENY.search(str(answer.get("stdout"))) is not None


def fault(answer: dict) -> str | None:
    """What shows that a hook broke instead of answering, or None. Claude Code usually goes on as if a hook that broke had allowed the call."""
    printed, error = (str(answer.get(name) or "").strip() for name in ("stdout", "stderr"))
    if answer.get("outcome") == "cancelled":
        return "it was stopped before it answered"
    if answer.get("exit_code") != 0:
        return f"it exited with code {answer.get('exit_code')}" + (f": {error}" if error else "")
    if error:
        return f"it wrote to stderr: {error}"
    try:
        json.loads(printed if printed.startswith("{") else "{}")  # a hook may print words that aren't an answer
    except (ValueError, RecursionError):
        return "its answer isn't readable JSON"
    return None


def prompt_refused(result: dict) -> bool:
    """True for the result event of a run whose prompt a hook refused, so no model was called. Its text is the hook's, not a reply."""
    ending = result.get("prompt_ending")
    return isinstance(ending, dict) and ending.get("kind") in ("blocked_by_hook", "stopped_by_hook")


def stepped_in(events: list[dict]) -> bool:
    """True if a hook refused or changed a call, refused the prompt or ended the run, so what the run did isn't all the agent's choice."""
    return (
        bool(refused_calls(events))
        or bool(changed_calls(events))
        or any(prompt_refused(event) or event.get("terminal_reason") in ("hook_stopped", "tool_deferred") for event in events)
    )


def _about_calls(events: Iterable[dict]) -> list[dict]:
    """What Claude Code says beside its result of each call that it names."""
    listed = (event.get("tool_result_meta") for event in events)
    return [about for calls in listed if isinstance(calls, list) for about in calls if isinstance(about, dict) and isinstance(about.get("id"), str)]
