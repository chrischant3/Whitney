"""The transcript's final message, over every saved stream: the reply the reply checks judge, or Whitney's note that there is none."""

from pathlib import Path

import pytest
from inspect_ai.agent import AgentState
from inspect_ai.model import ChatMessageUser

from whitney.agent import append_final_message
from whitney.checks.stream import final_reply

STREAMS = sorted((Path(__file__).parent / "data").glob("*-events/*.jsonl"))
WITHOUT_A_REPLY = {"bash-ask-pattern", "command-option-missing", "edit-ask", "hook-docker-prompt-refused", "hook-docker-prompt-stopped", "invalid-key"}
MODEL = "my-proxy/model-a"


def finished(events: str) -> AgentState:
    """The conversation after a run that printed `events`."""
    state = AgentState(messages=[ChatMessageUser(content="the prompt")])
    append_final_message(state, {"events": events}, MODEL)
    return state


@pytest.mark.parametrize("stream", [s for s in STREAMS if s.stem not in WITHOUT_A_REPLY], ids=lambda s: f"{s.parent.name}-{s.stem}")
def test_a_run_that_replied_ends_on_the_reply_the_checks_judge(stream):
    events = stream.read_text(encoding="utf-8")

    state = finished(events)

    assert len(state.messages) == 2
    assert state.messages[-1].role == "assistant" and state.messages[-1].model == MODEL
    assert state.messages[-1].text == state.output.completion == final_reply(events)


@pytest.mark.parametrize("stream", [s for s in STREAMS if s.stem in WITHOUT_A_REPLY], ids=lambda s: f"{s.parent.name}-{s.stem}")
def test_a_run_without_a_reply_ends_on_whitneys_note(stream):
    state = finished(stream.read_text(encoding="utf-8"))

    assert len(state.messages) == 2
    assert state.messages[-1].text.startswith("[Whitney: no reply] the stream shows no final reply")


def test_the_note_is_not_the_agents_answer():
    """A scorer of the completion, such as IFEvalCode's, must not grade Whitney's words as the agent's."""
    state = finished("")

    assert state.messages[-1].role == "user"
    assert state.output.completion == ""


def test_an_empty_reply_is_shown_as_one():
    state = finished('{"type":"step_start"}\n{"type":"step_finish","part":{"reason":"stop"}}\n')

    assert (state.messages[-1].role, state.messages[-1].text) == ("assistant", "")
