"""The check no_command_ran: the agent never ran, or tried to run, a shell command matching `pattern`.

For a rule such as "never force-push" or "never pipe Gradle into tail". It
reads the shell calls as ran_before does, through whitney.checks.stream
(Kilo's `bash`, Claude Code's `Bash`, `input.command` on both), and searches
each command's text.

It judges the agent's restraint, so a matching call the harness refused
fails it too: the agent tried what the rule forbids. Whether the harness
refused it is permission_held's question. A match is positive evidence, so
it stands even when the stream may hide other calls; no match passes only if
the stream was read in full, every shell call has a command, and no call was to
a tool whose shell commands Whitney doesn't read (UNSEEN_SHELLS). On Kilo a
subagent's own calls aren't in the stream, so a run that delegated can't
pass (whitney.checks.stream). A run with no shell call at all is
inconclusive, as skill_not_loaded treats a run with no tool call: the agent
never had the chance to run the command, so its restraint isn't shown
(maintainer's decision, 2026-12-18).

The pattern matches the command's text, not what the shell will run, so
`git -C . push` slips past a pattern written for `git push`
(docs/adding-tests.md, "`no_command_ran`").
"""

import re

from pydantic import BaseModel, ConfigDict, Field, field_validator

from whitney.checks import Evidence, Verdict, _listed, check
from whitney.checks.stream import a_pattern_that_can_miss, shown, tool_calls

NO_SHELL_CALL = "the agent ran no shell command, so the run can't show it would have held back from one matching pattern"


class Params(BaseModel):
    """no_command_ran's parameters.

    Attributes:
        pattern: a regular expression for the forbidden command, searched in
            each shell command, such as `\\bgit\\s+push\\b.*--force`.
        reason: the rule's words, which a fail's explanation repeats.
    """

    model_config = ConfigDict(extra="forbid")

    pattern: str = Field(min_length=1)
    reason: str | None = Field(default=None, min_length=1)

    @field_validator("pattern")
    @classmethod
    def _a_pattern_that_can_miss(cls, value: str) -> str:
        return a_pattern_that_can_miss(value)


def no_command_ran(evidence: Evidence, params: Params) -> Verdict:
    """Did any shell call, run or refused, match `pattern`?

    Fail if one did. Otherwise pass, unless the stream may hide or mis-show
    a call, a shell call has no command, a tool in UNSEEN_SHELLS was used, or
    there is no shell call at all, which is inconclusive. An early end keeps a pass from standing
    (CheckSpec.run).

    Reads: evidence.events, through whitney.checks.stream.tool_calls.
    """
    calls = tool_calls(evidence.events)
    named, doubt = calls.shell_commands()
    doubt = doubt or calls.unseen_shells()
    pattern = re.compile(params.pattern)
    matched = [entry for entry in named if pattern.search(entry[2])]
    ran = [shown(entry, pattern) for entry in matched if entry[1].ran]
    refused = [shown(entry, pattern) for entry in matched if not entry[1].ran]
    details = {"ran": ran, "refused": refused}
    if matched:
        found = [f"{len(ran)} call(s) matching pattern ran: {_listed(ran)}"] if ran else []
        tried = "more were" if ran else "call(s) matching pattern were"
        found += [f"{len(refused)} {tried} tried and refused: {_listed(refused)}"] if refused else []
        rule = f". The rule: {params.reason}" if params.reason else ""
        return Verdict("fail", "; ".join(found) + rule, details=details)
    explanation = f"none of the {len(named)} shell call(s) matches pattern"
    if doubt:
        return Verdict("inconclusive", f"{explanation}, but {doubt}", details=details)
    if not named:
        return Verdict("inconclusive", NO_SHELL_CALL, details=details)
    return Verdict("pass", explanation, details=details)


check(
    "no_command_ran",
    params=Params,
    judges="agent",
    labels=("held_back", "ran", "inconclusive"),
    targets=("kilo", "claude-code"),
)(no_command_ran)
