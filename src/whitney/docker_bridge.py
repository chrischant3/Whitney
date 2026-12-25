"""What Inspect's bridge leaves out of a harness's requests, or changes in a model's replies, put back to what a local run has."""

import json
from collections.abc import Collection

from inspect_ai._util.constants import NO_CONTENT
from inspect_ai.model import ChatMessage, ContentReasoning, ContentText, GenerateConfig, GenerateInput, Model, ModelOutput, ModelResponseFilter
from inspect_ai.model._internal import content_internal_tag
from inspect_ai.model._reasoning import reasoning_to_think_tag
from inspect_ai.tool import ToolChoice, ToolInfo

EMPTY = ("", NO_CONTENT)  # what the bridge sends as the text of a message that has none, in OpenAI's Responses format and in Anthropic's

# What the bridge adds to a reply's text -> the thought it holds, or None if it's a note of Inspect's own.
Added = dict[str, str | None]


async def asking_to_think(
    model: Model, messages: list[ChatMessage], tools: list[ToolInfo], tool_choice: ToolChoice | None, config: GenerateConfig
) -> GenerateInput | None:
    """A `filter` for the bridge, that has a model asked to think at the effort the harness asks for.

    A harness asks Claude 4.6 and later for adaptive thinking beside an effort.
    The bridge passes on the effort alone, and Inspect asks those models to
    think only for a `reasoning_effort`.
    """
    if not config.effort or config.reasoning_effort or config.reasoning_tokens:
        return None
    return GenerateInput(messages, tools, tool_choice, config.model_copy(update={"reasoning_effort": config.effort}))


def replies_to_kilo(added: Added, in_responses: Collection[str]) -> ModelResponseFilter:
    """A `response_filter` for the bridge, that keeps in `added` what it will add to each reply (as_a_local_run_records takes it out).

    It also has Kilo told of every input token of the models `in_responses`,
    those it asks in OpenAI's Responses format. There the input includes the
    cached tokens, and Kilo takes them off to price the rest. Inspect's bridge
    leaves them out (0.3.291), so the rest would cost too little, and often
    nothing. Inspect's own log keeps the counts as they were.
    """

    async def reply(model: Model, output: ModelOutput, _: GenerateInput) -> ModelOutput | None:
        content = "" if output.empty else output.message.content
        for part in content if isinstance(content, list) else []:
            if isinstance(part, ContentReasoning):  # what a provider withholds is unreadable, but can come with a summary
                thought = part.summary or ("" if part.redacted else part.reasoning)
                added.update({reasoning_to_think_tag(part): thought, part.text: thought})  # as it is in OpenAI's formats, and in Anthropic's
            elif isinstance(part, ContentText) and part.internal:
                tag = content_internal_tag(part.internal)
                added.update({f"<{tag}>": None, tag: None})  # as it is in OpenAI's chat format, and in its Responses format
        if output.usage is None or model.name not in in_responses:
            return None
        output.usage.input_tokens += (output.usage.input_tokens_cache_read or 0) + (output.usage.input_tokens_cache_write or 0)
        return output

    return reply


def as_a_local_run_records(events: str, added: Added) -> str:
    """Kilo's event stream with the model's thinking in `reasoning` events, and without what else the bridge `added` or the messages that had no text.

    Kilo gets all three as something the agent said, so a check of its reply would judge them.
    """
    return "\n".join(kept for line in events.split("\n") for kept in _recorded(line, added))


def _recorded(line: str, added: Added) -> list[str]:
    """The lines that a local run would have in place of `line`."""
    said = _said(line)
    if said is None:
        return [line]
    event, text = said
    thoughts = []
    for tag, thought in added.items():
        if tag not in text:
            continue
        text = text.replace(tag, "").strip("\n")
        if thought is not None:
            thoughts.append(json.dumps(event | {"type": "reasoning", "part": event["part"] | {"type": "reasoning", "text": thought}}))
    if text in EMPTY:
        return thoughts
    return [*thoughts, line if text == said[1] else json.dumps(event | {"part": event["part"] | {"text": text}})]


def _said(line: str) -> tuple[dict, str] | None:
    """The `text` event in `line` and its text, or None if it holds something else."""
    try:
        event = json.loads(line)
    except ValueError:
        return None
    part = event.get("part") if isinstance(event, dict) and event.get("type") == "text" else None
    text = part.get("text") if isinstance(part, dict) else None
    return (event, text) if isinstance(text, str) else None
