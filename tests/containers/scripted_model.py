"""A stand-in for the Anthropic API, OpenAI's own, or a proxy that speaks OpenAI's chat format, on 127.0.0.1, so the container tests cost nothing.

It makes the tool calls it is given, one a turn, then replies with what each
one returned. An eval's `reply_contains` checks can then judge what the tools
did inside the container.
"""

import json
import threading
from collections.abc import Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

Call = tuple[str, dict]  # a tool's name and its input
USAGE = {"input_tokens": 1000, "output_tokens": 100, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}


class ScriptedModel:
    """Serves the script while the `with` block runs.

    Args:
        calls: the script.
        others: what a model says at once, with no script, by a part of its name. A subagent's own model, say.
        thinks: what it thinks before each reply, in either of OpenAI's formats.
        cached: how many of each request's input tokens it says it had read before, in either of OpenAI's formats.

    Attributes:
        url: what ANTHROPIC_BASE_URL should be.
        requests: each request's body, in order.
        keys: every API key it was called with.
        headers: those of the latest call.
        last_reply: the latest reply that gave the tools' results, to show when a test fails.
    """

    def __init__(self, calls: list[Call], others: dict[str, str] | None = None, thinks: str | None = None, cached: int = 0):
        self.calls = calls
        self.others = others or {}
        self.thinks = thinks
        self.cached = cached
        self.requests: list[dict] = []
        self.keys: set[str] = set()
        self.headers: Mapping[str, str] = {}
        self.last_reply = "(the harness never got through the script)"

    def __enter__(self) -> "ScriptedModel":
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(self))
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        return self

    def __exit__(self, *exc) -> None:
        self._server.shutdown()
        self._server.server_close()

    def reply(self, request: dict) -> list[dict]:
        """The content blocks that answer `request`: the script's next tool call, or the results of them all."""
        if not request.get("tools"):
            return [_text("A title")]  # a harness names its session with a call of its own
        for name, says in self.others.items():
            if name in request["model"]:
                return [_text(says)]
        results = [block for message in request["messages"] for block in _blocks(message) if block["type"] == "tool_result"]
        if len(results) < len(self.calls):
            name, tool_input = self.calls[len(results)]
            return [{"type": "tool_use", "id": f"toolu_{len(results)}", "name": name, "input": tool_input}]
        lines = [f"[{name}] {_plain(result.get('content'))}" for (name, _), result in zip(self.calls, results, strict=True)]
        self.last_reply = "\n".join(lines)
        return [_text(self.last_reply)]


def _text(text: str) -> dict:
    return {"type": "text", "text": text}


def _blocks(message: dict) -> list[dict]:
    return message["content"] if isinstance(message["content"], list) else [_text(message["content"])]


def _plain(content: str | list[dict] | None) -> str:
    """A tool result's text, whether it was sent as a string or as blocks."""
    return content if isinstance(content, str) else "\n".join(block.get("text", "") for block in content or [])


def _handler(model: ScriptedModel) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            bearer = self.headers.get("authorization", "").removeprefix("Bearer ")
            model.keys.add(self.headers["x-api-key"] or bearer)  # Anthropic takes a key in either
            model.headers = self.headers
            request = json.loads(self.rfile.read(int(self.headers["content-length"])))
            model.requests.append(request)
            if self.path.endswith("/chat/completions"):
                self._send("application/json", json.dumps(_chat_completion(request, model.reply(_from_chat(request)), model.thinks, model.cached)))
                return
            if self.path.endswith("/responses"):
                self._send("application/json", json.dumps(_response(request, model.reply(_from_responses(request)), model.thinks, model.cached)))
                return
            blocks = model.reply(request)
            stop = "tool_use" if blocks[0]["type"] == "tool_use" else "end_turn"
            message = {
                "id": "msg_scripted", "type": "message", "role": "assistant", "model": request["model"],
                "content": blocks, "stop_reason": stop, "stop_sequence": None, "usage": USAGE,
            }  # fmt: skip
            if request.get("stream"):
                self._send("text/event-stream", "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in _events(message)))
            else:
                self._send("application/json", json.dumps(message))

        def _send(self, content_type: str, body: str) -> None:
            self.send_response(200)
            self.send_header("content-type", content_type)
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *args) -> None:
            """Quiet: the default writes a line per request to the test's output."""

    return Handler


def _events(message: dict) -> list[dict]:
    """`message` as the API streams it."""
    [block] = message["content"]
    if block["type"] == "text":
        empty, delta = _text(""), {"type": "text_delta", "text": block["text"]}
    else:
        empty, delta = {**block, "input": {}}, {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
    return [
        {"type": "message_start", "message": {**message, "content": [], "stop_reason": None}},
        {"type": "content_block_start", "index": 0, "content_block": empty},
        {"type": "content_block_delta", "index": 0, "delta": delta},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": message["stop_reason"], "stop_sequence": None}, "usage": {"output_tokens": USAGE["output_tokens"]}},
        {"type": "message_stop"},
    ]


def _from_chat(request: dict) -> dict:
    """A chat completions request as `reply` reads one: only its tool results matter."""
    results = [{"type": "tool_result", "content": message["content"]} for message in request["messages"] if message["role"] == "tool"]
    return {**request, "messages": [{"content": results}]}


def _chat_completion(request: dict, blocks: list[dict], thinks: str | None, cached: int) -> dict:
    """The answer to a chat completions request that says or calls what `blocks` do."""
    [block] = blocks
    message: dict = {"role": "assistant", "content": block.get("text"), "reasoning": thinks}
    if block["type"] == "tool_use":
        function = {"name": block["name"], "arguments": json.dumps(block["input"])}
        message["tool_calls"] = [{"id": block["id"], "type": "function", "function": function}]
    return {
        "id": "chat_scripted", "object": "chat.completion", "created": 1, "model": request["model"],
        "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if "tool_calls" in message else "stop"}],
        "usage": {
            "prompt_tokens": USAGE["input_tokens"], "completion_tokens": USAGE["output_tokens"], "total_tokens": sum(USAGE.values()),
            "prompt_tokens_details": {"cached_tokens": cached},
        },
    }  # fmt: skip


def _from_responses(request: dict) -> dict:
    """The same for a request in OpenAI's Responses format."""
    results = [{"type": "tool_result", "content": item["output"]} for item in request["input"] if item.get("type") == "function_call_output"]
    return {**request, "messages": [{"content": results}]}


def _response(request: dict, blocks: list[dict], thinks: str | None, cached: int) -> dict:
    """The answer to a request in OpenAI's Responses format that says or calls what `blocks` do."""
    [block] = blocks
    if block["type"] == "tool_use":
        item = {"id": "fc_scripted", "type": "function_call", "call_id": block["id"], "name": block["name"], "arguments": json.dumps(block["input"])}
    else:
        content = [{"type": "output_text", "text": block["text"], "annotations": []}]
        item = {"id": "msg_scripted", "type": "message", "role": "assistant", "content": content}
    thought = {"id": "rs_scripted", "type": "reasoning", "summary": [{"type": "summary_text", "text": thinks}], "encrypted_content": "opaque"}
    return {
        "id": "resp_scripted", "object": "response", "created_at": 1, "model": request["model"], "status": "completed",
        "output": [*([thought] if thinks else []), {**item, "status": "completed"}],
        "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
        "usage": {
            "input_tokens": USAGE["input_tokens"], "output_tokens": USAGE["output_tokens"], "total_tokens": sum(USAGE.values()),
            "input_tokens_details": {"cached_tokens": cached}, "output_tokens_details": {"reasoning_tokens": 0},
        },
    }  # fmt: skip
