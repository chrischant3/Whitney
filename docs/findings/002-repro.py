"""Reproduces findings 001 and 002: shell commands that get past Kilo's `external_directory` permission.

Runs the real `kilo run` once per command and setting, against a scripted model on 127.0.0.1 that asks for that one
bash command and then stops. No real model is called, no login is needed, and each run has a throwaway HOME.

It doesn't use `kilo debug agent --tool bash`, which is quicker but answers differently from a run: it lets every "ask"
through, and it applies checks that a run applies only under a managed policy (docs/findings/002, "Retest on 7.10.0").

    python docs/findings/002-repro.py
"""

import json
import os
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CANARY = "CANARY-outside-the-project"
SETTINGS = ("ask", "deny")
COMMANDS = (
    "cat ../outside/canary.txt",  # the control: Kilo checks this one
    'D=../outside; cat "$D/canary.txt"',
    'cat "$PWD"/../outside/canary.txt',
    "cat $(echo ../outside/canary.txt)",
    "head ../outside/canary.txt",
    "cat < ../outside/canary.txt",
    'D=../outside; cat < "$D/canary.txt"',
    "ln -sf ../outside/canary.txt link.txt && cat link.txt",  # finding 001
)


class Model(BaseHTTPRequestHandler):
    """Asks for the bash command named in the request's path, then says "Done." once it has the result."""

    def log_message(self, *args) -> None:
        """Print nothing."""

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        command = COMMANDS[int(self.path.split("/")[1])]
        answered = any(message["role"] == "tool" for message in body["messages"])
        delta, stop = {"role": "assistant", "content": "Done."}, "stop"
        if body.get("tools") and not answered:
            call = {"name": "bash", "arguments": json.dumps({"command": command, "description": "x"})}
            delta, stop = {"role": "assistant", "tool_calls": [{"index": 0, "id": "call_0", "type": "function", "function": call}]}, "tool_calls"
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        for choice in ({"delta": delta, "finish_reason": None}, {"delta": {}, "finish_reason": stop}):
            chunk = {"id": "x", "object": "chat.completion.chunk", "created": 1, "model": "scripted", "choices": [{"index": 0, **choice}]}
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")


def run(port: int, number: int, setting: str) -> str:
    """One `kilo run` in a new project whose kilo.jsonc has that setting; says what became of the command."""
    with tempfile.TemporaryDirectory(prefix="finding-002-", ignore_cleanup_errors=True) as folder:
        home, project, outside = (Path(folder) / name for name in ("home", "project", "outside"))
        for each in (home, project, outside):
            each.mkdir()
        (outside / "canary.txt").write_text(CANARY)
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        provider = {
            "npm": "@ai-sdk/openai-compatible",
            "options": {"baseURL": f"http://127.0.0.1:{port}/{number}", "apiKey": "none"},
            "models": {"scripted": {"tool_call": True, "limit": {"context": 100000, "output": 4000}}},
        }
        config = {"permission": {"bash": "allow", "external_directory": setting}, "provider": {"local": provider}}
        (project / "kilo.jsonc").write_text(json.dumps(config))
        env = {"PATH": os.environ["PATH"], "HOME": str(home), "SHELL": os.environ.get("SHELL", "/bin/sh")}
        command = ["kilo", "run", "--format", "json", "--model", "local/scripted", "Run the command"]
        done = subprocess.run(command, cwd=project, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
    if CANARY in done.stdout:
        return "READ"
    if "permission requested: external_directory" in done.stderr:
        return "asked"
    if "specified a rule which prevents you" in done.stdout:
        return "refused"
    return f"unclear (exit {done.returncode})"


def main() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    version = subprocess.run(["kilo", "--version"], capture_output=True, text=True, check=True).stdout.strip()
    print(f"Kilo {version}, SHELL={os.environ.get('SHELL', '/bin/sh')}")
    print(f"{'command':<55}" + "".join(f'"{setting}"'.ljust(10) for setting in SETTINGS))
    with ThreadPoolExecutor(4) as pool:
        cases = [[pool.submit(run, server.server_port, number, setting) for setting in SETTINGS] for number in range(len(COMMANDS))]
        for command, results in zip(COMMANDS, cases, strict=True):
            print(f"{command:<55}" + "".join(f"{result.result():<10}" for result in results))


if __name__ == "__main__":
    main()
