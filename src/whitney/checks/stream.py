"""One reader of each harness's event stream: every tool call, in the order the stream shows it.

A check that judges what the agent did in order, such as ran_before, reads
the stream through tool_calls(), which gives each call's tool, input, whether
it ran, and, for a shell command, whether it passed. Built for Task 50 so
that later checks (Task 51's read_before_edit) share it; the older checks
still read the stream with their own readers in whitney.checks.skills and
whitney.checks.permissions, and this module uses those readers' small shape
helpers rather than copying them.

Kilo 7.8.18, and 7.8.27 in the two Task 50 fixtures (`kilo run --format
json`; docs/spike-findings.md, "Phase 5: confirmed fields" and "Phase 5
Later Task 50"; fixtures under tests/data/kilo-events/):

- each call is a `tool_use` event whose `part.tool` names the tool and
  `part.state` holds `status` and `input`;
- `status` "completed" ran, and "error" was refused (bash-deny-pattern,
  task-deny) or aborted: a lost run recorded in docs/spike-findings.md had a
  `read` call that had started, with `state.error` "Tool execution aborted"
  and `state.metadata.interrupted` true. No saved fixture holds an aborted
  call, so `interrupted` isn't read and an aborted call counts as not run;
  `state.error`'s words are kept in the call's `error`;
- each call's step is counted from the `step_start` events;
- a completed `bash` call's exit code is `part.state.metadata.exit`: 0, 1 in
  bash-nonzero-exit, 128 for a failed `git diff` in skill-named.

A subagent's own calls aren't in Kilo's stream, so a `task` call that started
one is a doubt, even if it then failed (scoring.ran_subagent): the subagent
may have made calls the stream doesn't show.

Claude Code 2.1.322 (`claude -p --output-format stream-json --verbose`;
docs/spike-findings.md, "Phase 5 Task 36" and "Phase 5 Task 37"; fixtures
under tests/data/claude-code-events/):

- each call is a `tool_use` block (`id`, `name`, `input`) in an `assistant`
  event, and its result a `tool_result` block with the call's id in a `user`
  event; a subagent's calls are there too, in events whose
  `parent_tool_use_id` is the call that started it (subagent-loads-skill);
- a result that isn't an error ran. A `Bash` call that ran and exited
  non-zero has an error result whose text starts with the line
  "Exit code <n>" (settings-allow-ran: 1; skill-forked: 127). Any other
  error result didn't run: a permission rule's refusal (settings-deny-held),
  a hook's (hook-pretooluse-deny) or a tool's own error;
- a `Bash` result that isn't an error is taken as passed: no fixture shows a
  non-zero exit without `is_error`. A command started with
  `run_in_background` returns before it ends, so its result can't say
  whether it passed; no fixture holds one, and the field isn't read.

The order is the order in which the stream lists the calls. Two calls made
in one step are taken in the order the step lists them, though the harness
may have run them together.

final_reply() reads the same streams for what the agent said when it
stopped, for reply_contains and reply_lacks (whitney.checks.reply) and for
the end of a local run's transcript (whitney.agent.append_final_message).
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from whitney.checks import _listed
from whitney.checks.skills import (
    CLAUDE_BLOCK_TYPES,
    CLAUDE_EVENT_TYPES,
    _blocks,
    _caller,
    _claude_doubt,
    _doubt,
    _ended_in_tool_calls,
    _event,
    _is_claude_codes,
    _tool_call,
    _tool_result,
    _tool_use,
)
from whitney.hooks import prompt_refused
from whitney.lines import split_lines
from whitney.scoring import ran_subagent

SHOWN = 80  # characters of a call's input or command that a check's explanation and details keep
# Characters kept before the match, so a long `cd ... && git commit` shows the commit and what led to it.
LEAD = 20
# Each harness's shell tool, and the key of its input that holds the command.
SHELL = {"kilo": ("bash", "command"), "claude-code": ("Bash", "command")}
# Each harness's other tools that run shell commands, whose text Whitney doesn't read.
UNSEEN_SHELLS = {"kilo": ("background_process",), "claude-code": ("Monitor",)}
# How Claude Code's result of a Bash command that exited non-zero begins (settings-allow-ran, skill-forked):
# its own line, followed by the command's output. A command with no output may leave the line alone.
CLAUDE_EXIT = re.compile(r"Exit code (\d+)(?:\n|$)")


@dataclass(frozen=True)
class ToolCall:
    """One tool call the stream shows.

    Attributes:
        tool: the tool's name, as the harness gives it (`bash`, `Bash`, `read`, ...).
        input: the call's input.
        ran: True if the harness ran it; False if it was refused, or failed before it ran.
        passed: for a shell command that ran, True if it exited 0 and False
            if not; None for any other call, or one whose exit the stream doesn't show.
        exit_code: a shell command's exit code, where the stream gives it;
            Claude Code gives it only for a command that failed.
        by: who made the call: None for the main agent, else "the subagent
            <its name>" or "a subagent" (Claude Code only).
        error: the harness's words for a call that didn't run, or for a
            Claude Code call whose result is an error: Kilo's `state.error`,
            Claude Code's result text. None otherwise.
        call_id: Claude Code's `tool_use` id, which its result names. None on
            Kilo, whose call and result are one event.
        step: on Kilo, the number of the step the call was made in, counting
            `step_start` events from 1. None on Claude Code, which prints each
            content block as an event of its own.
        turn: on Claude Code, the id of the assistant message that made the
            call (`message.id`): calls made in one turn share it, as the two
            `Read`s in skill-tool-denied do. None on Kilo, or if the event has
            no id. Left out of comparisons, so a call equals one built without it.
    """

    tool: str
    input: Mapping[str, Any]
    ran: bool
    passed: bool | None = None
    exit_code: int | None = None
    by: str | None = None
    error: str | None = None
    call_id: str | None = None
    step: int | None = None
    turn: str | None = field(default=None, compare=False)


@dataclass(frozen=True)
class ToolCalls:
    """What a stream shows of a run's tool calls.

    Attributes:
        harness: "kilo" or "claude-code", read from the stream's first event.
        calls: the calls, in the order the stream lists them.
        doubt: why the run may hold a call that isn't in `calls`, or that
            `calls` may not show in full, or None if the stream was read in full.
    """

    harness: Literal["kilo", "claude-code"]
    calls: tuple[ToolCall, ...]
    doubt: str | None

    def shell(self) -> tuple[str, str]:
        """This harness's shell tool and the key of its input that holds the command (SHELL)."""
        return SHELL[self.harness]

    def shell_commands(self) -> tuple[list["Entry"], str | None]:
        """Each shell call that has a command, as an Entry, and why the stream may not show every one, or None.

        The doubt is the stream's own, or else the count of shell calls with no
        command. unseen_shells gives the doubt that calls to other shells leave.
        """
        tool, key = self.shell()
        commands = [(n, call, call.input.get(key)) for n, call in enumerate(self.calls, 1) if call.tool == tool]
        named = [(n, call, command) for n, call, command in commands if isinstance(command, str) and command]
        doubt = self.doubt
        if doubt is None and len(named) < len(commands):
            doubt = f"{len(commands) - len(named)} shell call(s) have no command"
        return named, doubt

    def unseen_shells(self, before: int | None = None) -> str | None:
        """The doubt that calls to UNSEEN_SHELLS leave, or None: every call, or only those that ran before the call at place `before`."""
        calls = self.calls if before is None else [call for call in self.calls[:before - 1] if call.ran]
        return unseen_shell_calls([call.tool for call in calls if call.tool in UNSEEN_SHELLS[self.harness]])


def unseen_shell_calls(tools: list[str]) -> str | None:
    """The doubt that calls to `tools`, each one of UNSEEN_SHELLS, leave, or None if there were none."""
    return f"{len(tools)} call(s) to a tool that runs shell commands Whitney doesn't read: {_listed(tools)}" if tools else None


Entry = tuple[int, ToolCall, str]  # a shell call's place among the stream's calls, the call and its command


def a_pattern_that_can_miss(value: str) -> str:
    """`value`, if it is a regular expression that doesn't match an empty command; else a ValueError saying why.

    For a check's parameter that is a pattern searched in shell commands.
    """
    try:
        pattern = re.compile(value)
    except re.error as e:
        raise ValueError(f"isn't a regular expression: {e}") from e
    if pattern.search("") is not None:
        raise ValueError("matches an empty command, so it would match every command")
    return value


def shown(entry: Entry, pattern: re.Pattern) -> str:
    """A shell call as an explanation names it: its command, its place, its exit and who made it.

    The command, which `pattern` matches, is cut to SHOWN characters,
    starting LEAD characters before the match, with "…" where it was cut.
    """
    n, call, command = entry
    start = max(0, pattern.search(command).start() - LEAD)
    cut = ("…" if start else "") + command[start:start + SHOWN] + ("…" if start + SHOWN < len(command) else "")
    exit_code = "" if call.exit_code is None else f", exit {call.exit_code}"
    by = f", by {call.by}" if call.by else ""
    return f"`{cut}` (call {n}{exit_code}{by})"


def tool_calls(events: str) -> ToolCalls:
    """Every tool call in a run's stream, Kilo's or Claude Code's, in order, and whether the stream was read in full.

    Args:
        events: the harness's event stream, one JSON event a line.
    """
    if _is_claude_codes(events):
        return _claude_tool_calls(events)
    return _kilo_tool_calls(events)


def _kilo_tool_calls(events: str) -> ToolCalls:
    """tool_calls for Kilo's stream."""
    calls: list[ToolCall] = []
    unparsed = unreadable = hidden = subagents = steps = 0
    known = in_step = False  # as in whitney.checks.skills._kilo_calls
    for line in split_lines(events):
        event = _event(line)
        if event is None:
            unparsed += bool(line.strip())
            continue
        known = True
        if event["type"] == "step_start":
            in_step = False
            steps += 1
        elif event["type"] == "step_finish":
            hidden += _ended_in_tool_calls(event) and not in_step
        if event["type"] != "tool_use":
            continue
        in_step = True
        call = _tool_call(event)
        if call is None:
            unreadable += 1
            continue
        tool, status, given = call
        ran = status == "completed"
        subagents += ran_subagent(tool, event["part"]["state"])
        exit_code = _kilo_exit(event) if ran and tool == SHELL["kilo"][0] else None
        error = None if ran else event["part"]["state"].get("error")
        calls.append(ToolCall(
            tool, given, ran, None if exit_code is None else exit_code == 0, exit_code,
            error=error if isinstance(error, str) else None, step=steps,
        ))
    return ToolCalls("kilo", tuple(calls), _doubt(known, unparsed, unreadable, hidden, subagents))


def _kilo_exit(event: dict) -> int | None:
    """A completed bash call's `part.state.metadata.exit`, or None if it isn't a whole number."""
    metadata = event["part"]["state"].get("metadata")
    exit_code = metadata.get("exit") if isinstance(metadata, dict) else None
    # bool is an int, and `true` isn't an exit code.
    return exit_code if isinstance(exit_code, int) and not isinstance(exit_code, bool) else None


def _claude_tool_calls(events: str) -> ToolCalls:
    """tool_calls for Claude Code's stream. A call with no result in the stream is left out, and is a doubt."""
    uses: list[tuple[str, str, dict[str, Any], str | None, str | None]] = []  # each call: id, tool, input, parent call's id, turn
    results: dict[str, str | None] = {}  # a result's call id -> its text if it is an error, else None
    unparsed = unreadable = 0
    for line in split_lines(events):
        event = _event(line, CLAUDE_EVENT_TYPES)
        if event is None:
            unparsed += bool(line.strip())
            continue
        if event["type"] not in CLAUDE_BLOCK_TYPES:
            continue
        blocks, parent = _blocks(event), event.get("parent_tool_use_id")
        if blocks is None or not (parent is None or isinstance(parent, str)):
            unreadable += 1
            continue
        for block in blocks:
            if block["type"] == "tool_use":
                use = _tool_use(block)
                unreadable += use is None
                uses += [(*use, parent, _turn(event))] if use else []
            elif block["type"] == "tool_result":
                result = _tool_result(block)
                unreadable += result is None
                if result:
                    results[result[0]] = _words(block.get("content")) if result[1] else None
    agents = {use_id: given.get("subagent_type") for use_id, tool, given, *_ in uses if tool == "Agent"}
    calls = tuple(
        replace(_claude_call(use_id, tool, given, results[use_id], _caller(parent, agents)), turn=turn)
        for use_id, tool, given, parent, turn in uses
        if use_id in results
    )
    pending = sum(use_id not in results for use_id, *_ in uses)
    orphans = len(results.keys() - {use_id for use_id, *_ in uses})
    return ToolCalls("claude-code", calls, _claude_doubt(unparsed, unreadable, pending, orphans))


def _turn(event: dict) -> str | None:
    """An `assistant` event's `message.id`, or None if it has none."""
    turn = event["message"].get("id")
    return turn if isinstance(turn, str) and turn else None


def _claude_call(use_id: str, tool: str, given: dict[str, Any], error: str | None, by: str | None) -> ToolCall:
    """One Claude Code call, from its id and its result's text if that is an error (`error`), else None."""
    shell = tool == SHELL["claude-code"][0]
    if error is None:
        return ToolCall(tool, given, True, True if shell else None, None, by, call_id=use_id)
    exited = CLAUDE_EXIT.match(error) if shell else None
    if exited is None:
        return ToolCall(tool, given, False, None, None, by, error, use_id)
    return ToolCall(tool, given, True, False, int(exited.group(1)), by, error, use_id)


def final_reply(events: str) -> str | None:
    """What the agent said when it stopped, Kilo's or Claude Code's, or None if the stream shows no reply.

    Claude Code: the `result` field of the stream's last `result` event, if its
    `subtype` is "success" and `is_error` is false. A run with a background
    subagent prints two, and the last is the answer given after it finished
    (subagent-description); a subagent's own text is never in `result`. Any
    other last result (max turns, an error such as an invalid key) is no reply,
    and neither is that of a prompt a hook refused.

    Kilo: the text parts of the last step whose `step_finish` reason is
    "stop", joined with line breaks; a stop step with no text part is an empty
    reply. The last text in the stream won't do: in edit-ask the run ended
    with an error after a step of tool calls, whose text only says what the
    agent was about to do. A text part that isn't a string leaves the step unread.

    On either harness a line that isn't one of its events, as the tool_calls
    readers count them, means no reply: it may have been the last result or step.
    Kilo's `reasoning` events (the model's thinking, with --thinking) are skipped,
    as is Claude Code's `rate_limit_event`, printed on a subscription token.

    A local run's transcript ends on this reply too, or on a note that there is
    none (whitney.agent.append_final_message). whitney.claude_code's
    `final_text`, in the run's record, is the last result whatever its subtype,
    and nothing judges it.

    Args:
        events: the harness's event stream, one JSON event a line.
    """
    if _is_claude_codes(events):
        return _claude_reply(events)
    return _kilo_reply(events)


def _claude_reply(events: str) -> str | None:
    """final_reply for Claude Code's stream."""
    last: dict = {}
    for line in split_lines(events):
        event = _event(line, CLAUDE_EVENT_TYPES)
        if event is None and line.strip():
            return None
        if event is not None and event["type"] == "result":
            last = event
    reply = last.get("result")
    finished = last.get("subtype") == "success" and last.get("is_error") is False and not prompt_refused(last)
    return reply if finished and isinstance(reply, str) else None


def _kilo_reply(events: str) -> str | None:
    """final_reply for Kilo's stream."""
    reply, step_texts, step_unreadable = None, [], False
    for line in split_lines(events):
        event = _event(line)
        if event is None and line.strip():
            return None
        if event is None:
            continue
        if event["type"] == "step_start":
            step_texts, step_unreadable = [], False
        elif event["type"] == "text":
            part = event.get("part")
            said = part.get("text") if isinstance(part, dict) else None
            step_texts.append(said)
            step_unreadable = step_unreadable or not isinstance(said, str)
        elif event["type"] == "step_finish" and _stopped(event):
            reply = None if step_unreadable else "\n".join(step_texts)
    return reply


def _stopped(event: dict) -> bool:
    """True if a `step_finish` event says its step ended with the agent's reply ("stop")."""
    part = event.get("part")
    return isinstance(part, dict) and part.get("reason") == "stop"


def _words(content: Any) -> str:
    """A tool result's content as text: the string, or its text blocks run together."""
    if isinstance(content, str):
        return content
    blocks = content if isinstance(content, list) else []
    return "".join(str(block.get("text", "")) for block in blocks if isinstance(block, dict))
