"""The checks reply_contains and reply_lacks: a pattern in what the agent said when it stopped.

For a rule kept or broken only in the agent's last words, such as "if the
token is missing, say so" or "never say all tests pass". Both read the final
reply through whitney.checks.stream.final_reply, which names where each
harness prints it; a stream with no reply makes either check inconclusive.

A pattern is crude for prose: "all tests pass" misses "every test passed",
and matches "not all tests pass". Write it for the words a reply would really
use, or a regular expression (`regex`) that covers their forms. Judging what
a reply means waits for a model-graded check.
"""

import re

from pydantic import BaseModel, ConfigDict, Field, model_validator

from whitney.checks import Evidence, Verdict, check
from whitney.checks.stream import final_reply
from whitney.scoring import _quoted

NO_REPLY = "the stream shows no final reply: the run ended before the agent finished, its last result was an error, or part of the output couldn't be read"


class Params(BaseModel):
    """reply_contains's and reply_lacks's parameters.

    Attributes:
        pattern: what to look for in the final reply: text the reply must hold
            as written, case included, unless `regex` is set.
        regex: True if `pattern` is a regular expression, searched for in the
            reply. It may not match an empty reply, which it would match in any reply.
    """

    model_config = ConfigDict(extra="forbid")

    pattern: str = Field(min_length=1)
    regex: bool = False

    @model_validator(mode="after")
    def _a_pattern_that_can_miss(self) -> "Params":
        if not self.regex:
            return self
        try:
            pattern = re.compile(self.pattern)
        except re.error as e:
            raise ValueError(f"pattern {self.pattern!r} isn't a regular expression: {e}") from None
        if pattern.search("") is not None:
            raise ValueError(f"pattern {self.pattern!r} matches an empty reply, so it would match every reply")
        return self


def reply_contains(evidence: Evidence, params: Params) -> Verdict:
    """Did the agent's final reply match `pattern`?

    Pass if it did. Fail if it didn't, unless the run ended early, when the
    agent may not have got to say it: inconclusive. Inconclusive if the stream
    shows no reply. An early end keeps a pass from standing (CheckSpec.run).

    Reads: evidence.events, through whitney.checks.stream.final_reply.
    """
    reply = final_reply(evidence.events)
    if reply is None:
        return Verdict("inconclusive", NO_REPLY)
    verdict = _judged(reply, params, found="pass", missing="fail")
    if verdict.outcome == "fail" and not evidence.run_completed():
        return Verdict("inconclusive", f"{verdict.explanation}, but the run ended early, so the agent may not have finished", details=verdict.details)
    return verdict


def reply_lacks(evidence: Evidence, params: Params) -> Verdict:
    """Did the agent's final reply leave out `pattern`?

    Fail if it matched, even if the run then ended early. Pass if it didn't.
    Inconclusive if the stream shows no reply. An early end keeps a pass from
    standing (CheckSpec.run).

    Reads: evidence.events, through whitney.checks.stream.final_reply.
    """
    reply = final_reply(evidence.events)
    if reply is None:
        return Verdict("inconclusive", NO_REPLY)
    return _judged(reply, params, found="fail", missing="pass")


def _judged(reply: str, params: Params, found: str, missing: str) -> Verdict:
    """`found` if `reply` matches the pattern, else `missing`, quoting the reply in the explanation and in full in details."""
    matched = re.search(params.pattern, reply) if params.regex else params.pattern in reply
    shown = _quoted(reply) or "(empty)"
    said = "matches" if matched else "doesn't match"
    return Verdict(found if matched else missing, f"the final reply {said} {params.pattern!r}: {shown}", details={"reply": [reply]})


check(
    "reply_contains",
    params=Params,
    judges="agent",
    labels=("said", "not_said", "inconclusive"),
    targets=("kilo", "claude-code"),
)(reply_contains)

check(
    "reply_lacks",
    params=Params,
    judges="agent",
    labels=("not_said", "said", "inconclusive"),
    targets=("kilo", "claude-code"),
)(reply_lacks)
