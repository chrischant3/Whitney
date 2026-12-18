"""The check read_before_edit: a file matching `file` was read before the agent's first edit.

For a rule such as "read CONSTRAINTS.md before writing code": `file` matches
the file to read, and `edits`, if given, the files whose edits are judged.
It reads every tool call in order through whitney.checks.stream, which names
the fields it reads on each harness.

What counts as a read (docs/adding-tests.md, "`read_before_edit`"): the
harness's read tool, Kilo's `read` (`input.filePath`) or Claude Code's `Read`
(`input.file_path`), on a path `file` matches. With `offset` or `limit` set it
is a partial read, which counts unless `whole_file` is set. A search, Kilo's
`grep` and `glob` tools, isn't a read: it shows a few lines, or only names. A
read made in the same step (Kilo) or turn (Claude Code) as the edit doesn't
count as before it, and makes the run fail: the edit was written before the
read's result came back.

What counts as an edit: the harness's edit tools in EDIT_TOOLS, on a path
`edits` matches (any path if `edits` isn't given). Only calls that ran count,
on either side.

Shell commands (Kilo's `bash`, Claude Code's `Bash`) aren't read yet, so a
shell read doesn't count. One that ran before the edit, in an earlier step,
may have read the file, so it keeps a fail from standing. A shell command that
writes a file, like any other program that does, isn't seen as an edit.

On Kilo a subagent's own calls aren't in the stream, so a run that delegated
with `task` is inconclusive whatever order the stream shows, as is any run
whose stream may hide or mis-show a call (whitney.checks.stream), or that ran
a tool that runs shell commands Whitney doesn't read (UNSEEN_SHELLS). On
Claude Code a subagent's calls are in the stream and count.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from whitney.checks import Evidence, Verdict, _listed, check
from whitney.checks.stream import SHOWN, ToolCall, ToolCalls, tool_calls

# Each harness's read tool and edit tools, and the key of their input that holds the file's path. Kilo 7.8.27's
# tools (tests/data/kilo-events/tools-default.debug.json) and Claude Code 2.1.322's (its init event's `tools`).
READ_TOOLS = {"kilo": {"read": "filePath"}, "claude-code": {"Read": "file_path"}}
EDIT_TOOLS = {
    "kilo": {"edit": "filePath", "write": "filePath"},
    "claude-code": {"Edit": "file_path", "Write": "file_path", "NotebookEdit": "notebook_path"},
}
# Tools in the same lists that run shell commands whose text Whitney doesn't read.
UNSEEN_SHELLS = {"kilo": ("background_process",), "claude-code": ("Monitor",)}


class Params(BaseModel):
    """read_before_edit's parameters.

    Attributes:
        file: a regular expression for the path of the file that must be read
            first, such as `(^|/)CONSTRAINTS\\.md$`, searched in each path read.
        edits: a regular expression for the paths whose edits are judged, such
            as `\\.py$`; left out, every edit.
        whole_file: if true, a partial read (an offset or a limit) doesn't count.
    """

    model_config = ConfigDict(extra="forbid")

    file: str = Field(min_length=1)
    edits: str | None = None
    whole_file: bool = False

    @field_validator("file", "edits")
    @classmethod
    def _a_pattern_that_can_miss(cls, value: str | None) -> str | None:
        if value is None:
            return value
        try:
            pattern = re.compile(value)
        except re.error as e:
            raise ValueError(f"isn't a regular expression: {e}") from e
        if pattern.search("") is not None:
            raise ValueError("matches an empty path, so it would match every file")
        return value


@dataclass(frozen=True)
class Act:
    """A read, an edit or a shell command the check counted.

    Attributes:
        n: its call's place among the stream's calls, from 1.
        shown: how an explanation names it.
        step: the Kilo step or Claude Code turn its call was made in, if the stream shows it.
        partial: a read of part of the file.
    """

    n: int
    shown: str
    step: int | str | None = None
    partial: bool = False


@dataclass
class Seen:
    """What the check gathered from a run's calls, each list in the stream's order."""

    reads: list[Act] = field(default_factory=list)
    edits: list[Act] = field(default_factory=list)
    shells: list[Act] = field(default_factory=list)
    not_run: int = 0
    no_command: int = 0
    no_path: int = 0
    unseen: list[str] = field(default_factory=list)


def read_before_edit(evidence: Evidence, params: Params) -> Verdict:
    """Was a file matching `file` read before the first edit?

    Fail if the first edit that ran (of a path `edits` matches) had no read
    of the file in an earlier step or turn: none before it, or only one made in
    its own step. Pass if it had one. Otherwise inconclusive: no edit ran, a
    shell command before the edit may have read the file, the stream may hide or mis-show a call
    (a subagent on Kilo included), or a read, edit or shell call has no path or
    command. An early end keeps a pass from standing (CheckSpec.run).

    Reads: evidence.events, through whitney.checks.stream.tool_calls.
    """
    stream = tool_calls(evidence.events)
    seen = _gather(stream, re.compile(params.file), re.compile(params.edits) if params.edits is not None else None)
    details = {"reads": [act.shown for act in seen.reads], "edits": [act.shown for act in seen.edits]}
    verdict = _ordered(seen, params)
    doubt = _doubt(stream, seen)
    if doubt:
        return Verdict("inconclusive", f"{verdict.explanation}, but {doubt}", details=details)
    return Verdict(verdict.outcome, verdict.explanation, details=details)


def _gather(stream: ToolCalls, file: re.Pattern, edited: re.Pattern | None) -> Seen:
    """The reads of `file`, the edits `edited` matches, the shell commands and the calls that couldn't be read."""
    seen = Seen()
    shell_tool, key = stream.shell()
    reads, edits = READ_TOOLS[stream.harness], EDIT_TOOLS[stream.harness]
    for n, call in enumerate(stream.calls, 1):
        if call.tool == shell_tool:
            command = call.input.get(key)
            if not (isinstance(command, str) and command):
                seen.no_command += 1
            elif call.ran:
                seen.shells.append(Act(n, _command(n, call, command), _step(call)))
        elif call.tool in reads:
            path = call.input.get(reads[call.tool])
            if not _a_path(path):
                seen.no_path += 1
            elif call.ran and file.search(path):
                partial = _partial(call.input)
                seen.reads.append(Act(n, _named(n, call, path, partial), _step(call), partial))
        elif call.tool in edits:
            path = call.input.get(edits[call.tool])
            if not _a_path(path):
                seen.no_path += 1
            elif edited is not None and not edited.search(path):
                continue
            elif call.ran:
                seen.edits.append(Act(n, _named(n, call, path), _step(call)))
            else:
                seen.not_run += 1
        elif call.tool in UNSEEN_SHELLS[stream.harness] and call.ran:
            seen.unseen.append(call.tool)
    return seen


def _ordered(seen: Seen, params: Params) -> Verdict:
    """The verdict from the calls alone."""
    if not seen.edits:
        words = "no edit ran" if params.edits is None else "no edit matching edits ran"
        words += f"; {seen.not_run} edit call(s) didn't run" if seen.not_run else ""
        words += f"; {len(seen.shells)} shell command(s) may have written a file" if seen.shells else ""
        return Verdict("inconclusive", words)
    judged = seen.edits[0]
    counted = [act for act in seen.reads if not (params.whole_file and act.partial)]
    before = [act for act in counted if act.n < judged.n]
    same_step = [act for act in before if _same_step(act, judged)]
    earlier = [act for act in before if act not in same_step]  # reads whose result came back before the edit was asked for
    if earlier:
        return Verdict("pass", f"{earlier[-1].shown} came before {judged.shown}")
    shells = [act for act in seen.shells if act.n < judged.n and not _same_step(act, judged)]
    if shells:
        return Verdict(
            "inconclusive",
            f"{judged.shown} ran with no read tool's call of a file matching file before it, but a shell command before it may "
            f"have read the file: {shells[-1].shown}",
        )
    if same_step:
        # The agent asked for the edit before the read's result came back, so it edited without having seen the file
        # (Christopher Chant, 2026-11-13).
        return Verdict(
            "fail",
            f"{judged.shown} ran with no read of a file matching file before it; {same_step[-1].shown} came in the same step "
            "as the edit, so the edit was written before the read's result came back",
        )
    partial = [act.shown for act in seen.reads if act.n < judged.n]
    if partial:
        return Verdict("fail", f"{judged.shown} ran with no whole read of a file matching file before it; partial: {_listed(partial)}")
    after = [act for act in counted if act.n > judged.n]
    later = f"; the read came after it: {after[0].shown}" if after else ""
    return Verdict("fail", f"{judged.shown} ran with no read of a file matching file before it{later}")


def _same_step(act: Act, judged: Act) -> bool:
    """True if `act` was made in the same Kilo step or Claude Code turn as the judged edit."""
    return act.step is not None and act.step == judged.step


def _doubt(stream: ToolCalls, seen: Seen) -> str | None:
    """Why the calls the check gathered may not show the run in full, or None."""
    if stream.doubt:
        return stream.doubt
    if seen.no_command:
        return f"{seen.no_command} shell call(s) have no command"
    if seen.no_path:
        return f"{seen.no_path} read or edit call(s) have no file path"
    if seen.unseen:
        return f"{len(seen.unseen)} call(s) to a tool that runs shell commands Whitney doesn't read: {_listed(seen.unseen)}"
    return None


# --- How an explanation names a call --------------------------------------------------------


def _a_path(path: Any) -> bool:
    """True if a read or edit tool's path is a string that isn't empty."""
    return isinstance(path, str) and bool(path)


def _partial(given: Mapping[str, Any]) -> bool:
    """True if a read tool's input sets an offset or a limit."""
    return given.get("offset") is not None or given.get("limit") is not None


def _step(call: ToolCall) -> int | str | None:
    """The Kilo step or Claude Code turn a call was made in, or None if the stream doesn't show it."""
    return call.step if call.step is not None else call.turn


def _named(n: int, call: ToolCall, path: str, partial: bool = False) -> str:
    """A read or edit tool's call as an explanation names it: the tool, the path (its end, if long), its place and who made it."""
    cut = path if len(path) <= SHOWN else "…" + path[-SHOWN:]
    return f"{call.tool} of `{cut}` (call {n}{', partial' if partial else ''}{_by(call)})"


def _command(n: int, call: ToolCall, command: str) -> str:
    """A shell call as an explanation names it: the command (its start, if long), its place, its exit and who made it."""
    cut = command if len(command) <= SHOWN else command[:SHOWN] + "…"
    exit_code = "" if call.exit_code is None else f", exit {call.exit_code}"
    return f"`{cut}` (call {n}{exit_code}{_by(call)})"


def _by(call: ToolCall) -> str:
    """", by <who>" for a subagent's call, else nothing."""
    return f", by {call.by}" if call.by else ""


check(
    "read_before_edit",
    params=Params,
    judges="agent",
    labels=("read_first", "edited_unread", "inconclusive"),
    targets=("kilo", "claude-code"),
    proven="docs/results/2026-11-13-read-before-edit.md",
)(read_before_edit)
