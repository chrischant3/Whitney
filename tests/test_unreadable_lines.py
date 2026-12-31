"""A line of an agent's output that Python can't read as JSON is treated as any other line that isn't JSON.

No harness prints one by itself. What runs in the agent's shell might.
"""

from pathlib import Path

import pytest

from whitney import capture, scoring
from whitney.checks import skills
from whitney.refusals import asked, refused

DATA = Path(__file__).parent / "data"
RULES = asked("claude-code", {"deny": ["Skill(code-review)"]})
READERS = {
    "history": scoring.history_erasure,
    "refusals": lambda events: refused("claude-code", RULES, {"events": events}),
    "Kilo skills": lambda events: [skills.was_used(events, "skill", name) for name in ("debugging", "other")],
    "thoughts": capture.thinking_text,
}


@pytest.mark.parametrize(("line", "not_json"), [
    ("[" * 100_000, "not JSON"),
    ('{"type":"result","total_cost_usd":' + "9" * 5000 + "}", 'x{"type":"result"}'),  # both could be an event
], ids=["too deep", "too long a number"])
@pytest.mark.parametrize("reader", READERS.values(), ids=READERS)
def test_a_line_that_nothing_can_read_changes_no_more_than_one_that_isnt_json(reader, line, not_json):
    for path in (DATA / "kilo-events/skill-named.jsonl", DATA / "claude-code-events/subagent-loads-skill.jsonl"):
        events = path.read_text()

        assert reader(f"{line}\n{events}") == reader(f"{not_json}\n{events}")
