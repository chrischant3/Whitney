"""No saved recording holds a real thinking signature (#100).

A signature is base64 with an id of the account that made the run inside it, so
a search of the plain text doesn't find that id.
"""

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RECORDINGS = sorted(p for folder in ("tests/data", "docs/results") for p in (ROOT / folder).rglob("*") if p.is_file())
# The value of a "signature" key, whether or not the JSON around it is itself held in a string.
SIGNATURE = re.compile(r'\\*"signature\\*"\s*:\s*\\*"([A-Za-z0-9+/=_-]+)')


def real_signatures(text: str) -> int:
    """How many real signatures `text` holds. A count, so that a failure can't print one into a log."""
    return sum(value != "SIGNATURE-PLACEHOLDER" for value in SIGNATURE.findall(text))


def test_recordings_are_found():
    assert any(path.name == "skill-forked.jsonl" for path in RECORDINGS)


@pytest.mark.parametrize(
    "text",
    [
        '{"signature": "bWFkZS11cA=="}',
        '{"signature":"bWFkZS11cA=="}',
        json.dumps({"out": json.dumps({"signature": "bWFkZS11cA=="})}),
        json.dumps({"out": json.dumps({"out": json.dumps({"signature": "bWFkZS11cA=="})})}),
    ],
    ids=["spaced", "compact", "in a string", "in a string in a string"],
)
def test_a_made_up_signature_is_counted(text):
    assert real_signatures(text) == 1


@pytest.mark.parametrize("path", RECORDINGS, ids=lambda path: str(path.relative_to(ROOT)))
def test_no_recording_holds_a_signature(path):
    real = real_signatures(path.read_text(encoding="utf-8", errors="replace"))
    assert real == 0, f"{real} real signature(s): replace each with SIGNATURE-PLACEHOLDER"
