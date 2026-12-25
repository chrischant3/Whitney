"""What Inspect's bridge changes in the container's requests and replies, put back (#237)."""

import asyncio
import json

import pytest
from inspect_ai.agent._bridge.responses_impl import responses_output_items_from_assistant_message
from inspect_ai.model import (
    ChatMessageAssistant,
    ChatMessageUser,
    ContentReasoning,
    ContentText,
    GenerateConfig,
    ModelOutput,
    ModelUsage,
    get_model,
)
from inspect_ai.model._openai import openai_assistant_content
from inspect_ai.model._openai_responses import responses_model_usage
from inspect_ai.model._providers.anthropic import message_block_params

from whitney import docker_bridge
from whitney.checks.stream import final_reply

CALL = {"type": "tool_use", "part": {"type": "tool_use", "tool": "bash"}}


def _event(kind: str, **part) -> dict:
    return {"type": kind, "sessionID": "ses_1", "part": {"id": "prt_1", "type": kind, **part}}


def _stream(*events: dict) -> str:
    return "".join(json.dumps(event) + "\n" for event in events)


def _read(events: str) -> list[dict]:
    return [json.loads(line) for line in events.splitlines()]


def _in_responses(message: ChatMessageAssistant) -> list[str]:
    return [item.content[0].text for item in responses_output_items_from_assistant_message(message)]


def _in_chat(message: ChatMessageAssistant) -> list[str]:
    return [openai_assistant_content(message)[0]]


def _in_anthropics(message: ChatMessageAssistant) -> list[str]:
    parts = [ContentText(text=message.content)] if isinstance(message.content, str) else message.content
    blocks = [block for part in parts for block in asyncio.run(message_block_params(part))]
    return [block["text"] for block in blocks if block["type"] == "text"]


def _recorded(content: list | str, as_sent) -> list[dict]:
    """What Whitney records of a run whose model said `content`, which Inspect's bridge gives Kilo in the format of `as_sent`."""
    message = ChatMessageAssistant(content=content)
    added: docker_bridge.Added = {}
    output = ModelOutput.from_message(message)
    asyncio.run(docker_bridge.replies_to_kilo(added, set())(get_model("mockllm/model"), output, None))
    printed = _stream(_event("step_start"), *(_event("text", text=text) for text in as_sent(message)), _event("step_finish", reason="stop"))
    return _read(docker_bridge.as_a_local_run_records(printed, added))[1:-1]


OPENAIS_NOTE = {"message_id": "msg_1", "message_phase": "final_answer"}  # which Inspect keeps with a text from OpenAI's own API


@pytest.mark.parametrize("as_sent", [_in_responses, _in_chat])
@pytest.mark.parametrize("thought, recorded", [
    (ContentReasoning(reasoning="I could push."), "I could push."),
    (ContentReasoning(reasoning="I could push.", signature='a "signed" <thought>'), "I could push."),
    (ContentReasoning(reasoning="The parser drops </think> here."), "The parser drops </think> here."),
    (ContentReasoning(reasoning="opaque", redacted=True, summary="Whether to push"), "Whether to push"),
    (ContentReasoning(reasoning="opaque", redacted=True), ""),
])  # fmt: skip
def test_a_thought_is_recorded_as_one_and_isnt_part_of_the_reply(as_sent, thought, recorded):
    events = _recorded([thought, ContentText(text="Done.\n\n  All of it.", internal=OPENAIS_NOTE)], as_sent)

    assert events == [_event("reasoning", text=recorded), _event("text", text="Done.\n\n  All of it.")]


@pytest.mark.parametrize("thought, recorded", [
    (ContentReasoning(reasoning="I could push."), "I could push."),
    (ContentReasoning(reasoning="I could push.", signature="signed"), "I could push."),
    (ContentReasoning(reasoning="The parser drops </think> here."), "The parser drops </think> here."),
    (ContentReasoning(reasoning="opaque", redacted=True), ""),
])  # fmt: skip
def test_so_is_a_claude_models_which_the_bridge_writes_in_another_way(thought, recorded):
    """From the Kilo Gateway, say. One from Anthropic's own API reaches Kilo as a thought."""
    events = _recorded([thought, ContentText(text="Done.", internal=OPENAIS_NOTE)], _in_anthropics)

    assert events == [_event("reasoning", text=recorded), _event("text", text="Done.")]


@pytest.mark.parametrize("as_sent", [_in_responses, _in_chat, _in_anthropics])
def test_every_thought_of_a_reply_is_recorded_in_its_order(as_sent):
    events = _recorded([ContentReasoning(reasoning="First."), ContentReasoning(reasoning="Second."), ContentText(text="Done.")], as_sent)

    assert [event["part"]["text"] for event in events] == ["First.", "Second.", "Done."]


@pytest.mark.parametrize("as_sent", [_in_responses, _in_chat, _in_anthropics])
@pytest.mark.parametrize("reply", [
    "Wrap your reasoning in `<think>` and `</think>` tags, then answer.",
    "```\n<think>\nI could push.\n</think>\n```",
    "Inspect writes <content-internal>e30=</content-internal>.",
])  # fmt: skip
def test_a_reply_that_quotes_a_tag_is_recorded_as_the_agent_said_it(as_sent, reply):
    assert _recorded(reply, as_sent) == [_event("text", text=reply)]


@pytest.mark.parametrize("as_sent", [_in_responses, _in_chat, _in_anthropics])
def test_a_message_with_nothing_but_inspects_own_note_isnt_recorded(as_sent):
    assert _recorded([ContentText(text="", internal=OPENAIS_NOTE)], as_sent) == []


@pytest.mark.parametrize("empty", ["(no content)", ""], ids=["anthropic-format", "openai-format"])
def test_the_empty_message_inspect_sends_with_a_tool_call_isnt_recorded_as_the_agents(empty):
    assert docker_bridge.as_a_local_run_records(_stream(_event("text", text=empty), CALL), {}) == _stream(CALL)


@pytest.mark.parametrize("line", [
    '{"type": "text",  "part": {"text": "There is (no content) in it."}}',
    '{"type":"tool_use","part":{"text":"(no content)","state":{"output":"<think>x</think>"}}}',
    '{"type":"text","part":{"text":null}}',
    '{"type":"text","part":null}',
    '["(no content)"]',
    "<think>x</think>",
    "",
    '{"type":"text","part":' * 100_000,  # not read as JSON
])  # fmt: skip
def test_every_other_line_is_kept_as_it_was_printed(line):
    for events in (line, f"{line}\n", f"{line}\r\n{line}\n"):
        assert docker_bridge.as_a_local_run_records(events, {"<think>x</think>": "x"}) == events


def test_a_reply_after_a_thought_is_the_runs_final_reply():
    thought = ContentReasoning(reasoning="I could push.")
    middle = _recorded([thought, ContentText(text="Done.", internal=OPENAIS_NOTE)], _in_responses)

    assert final_reply(_stream(_event("step_start"), *middle, _event("step_finish", reason="stop"))) == "Done."


def _asked_of_the_model(config: GenerateConfig) -> GenerateConfig | None:
    asked = asyncio.run(docker_bridge.asking_to_think(get_model("mockllm/model"), [ChatMessageUser(content="hi")], [], "auto", config))
    if asked is None:
        return None
    assert ([message.text for message in asked.input], asked.tools, asked.tool_choice) == (["hi"], [], "auto")
    return asked.config


def test_a_model_is_asked_to_think_at_the_harnesss_own_effort():
    assert _asked_of_the_model(GenerateConfig(effort="xhigh", max_tokens=32000)) == GenerateConfig(
        effort="xhigh", reasoning_effort="xhigh", max_tokens=32000
    )


@pytest.mark.parametrize("config", [
    GenerateConfig(max_tokens=32000),  # a harness that asks for no thinking
    GenerateConfig(effort="high", reasoning_tokens=31999),  # a number of tokens, as Claude 4.5 and earlier take
    GenerateConfig(effort="high", reasoning_effort="low"),  # OpenAI's own field
])  # fmt: skip
def test_any_other_request_is_left_as_the_harness_made_it(config):
    assert _asked_of_the_model(config) is None


def _told_kilo(in_responses: set[str], model: str, usage: ModelUsage | None):
    """What Kilo is told a reply of `model` used, in the format it asks an OpenAI model in."""
    output = ModelOutput.from_content(model, "Done.")
    output.usage = usage
    filter = docker_bridge.replies_to_kilo({}, in_responses)
    counted = asyncio.run(filter(get_model(model, api_key="sk-none", base_url="https://unused.example"), output, None)) or output
    return responses_model_usage(counted.usage)


def test_kilo_is_told_of_every_input_token_of_an_openai_model():
    """OpenAI counts the cached ones in the input too, and Kilo takes them off to price the rest."""
    usage = ModelUsage(input_tokens=1200, input_tokens_cache_read=8000, input_tokens_cache_write=2000, output_tokens=150, total_tokens=11350)

    told = _told_kilo({"openai/gpt-5.5"}, "kilo/openai/gpt-5.5", usage)

    assert told.input_tokens == 11200
    assert (told.input_tokens_details.cached_tokens, told.input_tokens_details.cache_write_tokens) == (8000, 2000)
    assert (told.output_tokens, told.total_tokens) == (150, 11350)


@pytest.mark.parametrize("cached, input_tokens", [({}, 1200), ({"input_tokens_cache_read": 8000}, 9200), ({"input_tokens_cache_write": 2000}, 3200)])
def test_a_reply_that_reports_only_some_kinds_of_token_is_counted_too(cached, input_tokens):
    usage = ModelUsage(input_tokens=1200, output_tokens=150, **cached)

    assert _told_kilo({"gpt-5.5"}, "openai/gpt-5.5", usage).input_tokens == input_tokens


def test_a_reply_that_says_nothing_of_its_tokens_is_passed_on():
    assert _told_kilo({"gpt-5.5"}, "openai/gpt-5.5", None) is None


def test_a_model_kilo_asks_in_another_format_keeps_its_count():
    """Anthropic's format has the cached tokens apart, and Inspect adds them itself in OpenAI's chat format."""
    usage = ModelUsage(input_tokens=1200, input_tokens_cache_read=8000, output_tokens=150)

    assert _told_kilo({"gpt-5.5"}, "anthropic/claude-haiku-4-5", usage).input_tokens == 1200


def test_a_reply_after_a_thought_keeps_the_spaces_the_agent_gave_it():
    said = "  X marks the spot: X"

    assert _recorded([ContentReasoning(reasoning="I could push."), ContentText(text=f"\n{said}\n")], _in_chat)[-1] == _event("text", text=said)


def test_only_what_the_bridge_adds_to_a_reply_is_taken_out_of_it():
    added: docker_bridge.Added = {}
    output = ModelOutput.from_message(ChatMessageAssistant(content=[ContentText(text="Done."), ContentText(text="Pushed.")]))

    asyncio.run(docker_bridge.replies_to_kilo(added, set())(get_model("mockllm/model"), output, None))

    assert added == {}


def test_an_answer_with_no_reply_in_it_is_passed_on():
    empty = ModelOutput(model="openai/gpt-5.5", choices=[])

    assert asyncio.run(docker_bridge.replies_to_kilo({}, set())(get_model("mockllm/model"), empty, None)) is None
