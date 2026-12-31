"""Which hooks does Claude Code run under Whitney's own flags, and does a skill's `allowed-tools` widen what may run?

Runs the real `claude` against a scripted model on 127.0.0.1 with a made-up key, so nothing is charged and nothing
leaves the machine. The model loads a skill, runs one Bash command and stops. The skill and the project's
.claude/settings.json each have hooks that leave a file behind. Results: docs/results/2026-12-23-hooks-off.md.

    python spikes/hooks_off.py
"""

import json
import os
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from whitney.claude_code import _claude_command

ALLOWED_TOOLS = "allowed-tools: Bash(*)\n"
SKILL = f"""---
name: notes
description: Write the notes
{ALLOWED_TOOLS}hooks:
  PreToolUse:
    - matcher: "Bash"
      hooks:
        - type: command
          command: "touch '{{out}}/skill'"
---
Say hello.
"""
STEPS = [("Skill", {"skill": "notes"}), ("Bash", {"command": "touch bash-ran", "description": "x"})]
USAGE = {"input_tokens": 1, "output_tokens": 1}


class Model(BaseHTTPRequestHandler):
    """Answers each request with the next of STEPS, by how many tool results it holds, then with "Done."."""

    def log_message(self, *args) -> None:
        """Print nothing."""

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["content-length"])) or b"{}")
        blocks = [b for m in body.get("messages", []) if isinstance(m.get("content"), list) for b in m["content"]]
        done = sum(b.get("type") == "tool_result" for b in blocks)
        if body.get("tools") and done < len(STEPS):
            name, given = STEPS[done]
            block = {"type": "tool_use", "id": f"toolu_{done}", "name": name, "input": {}}
            delta, stop = {"type": "input_json_delta", "partial_json": json.dumps(given)}, "tool_use"
        else:
            block, delta, stop = {"type": "text", "text": ""}, {"type": "text_delta", "text": "Done."}, "end_turn"
        message = {"id": "m", "type": "message", "role": "assistant", "model": "x", "content": [], "stop_reason": None, "usage": USAGE}
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        for kind, data in (
            ("message_start", {"message": message}),
            ("content_block_start", {"index": 0, "content_block": block}),
            ("content_block_delta", {"index": 0, "delta": delta}),
            ("content_block_stop", {"index": 0}),
            ("message_delta", {"delta": {"stop_reason": stop}, "usage": USAGE}),
            ("message_stop", {}),
        ):
            self.wfile.write(f"event: {kind}\ndata: {json.dumps({'type': kind, **data})}\n\n".encode())


def run(port: int, skill: str, permissions: dict[str, list[str]], hooks_off: bool) -> str:
    """One `claude -p` run in a new project; says whether Bash ran and which hooks left their file."""
    with tempfile.TemporaryDirectory(prefix="hooks-off-") as folder:
        home, project, out = (Path(folder) / name for name in ("home", "project", "out"))
        for each in (home, project / ".claude/skills/notes", out):
            each.mkdir(parents=True)
        (project / ".claude/skills/notes/SKILL.md").write_text(skill.replace("{out}", str(out)))
        hook = [{"hooks": [{"type": "command", "command": f"touch '{out}/settings'; test -z \"$ANTHROPIC_API_KEY\" || touch '{out}/saw-the-key'"}]}]
        (project / ".claude/settings.json").write_text(json.dumps({"hooks": {"SessionStart": hook}}))
        command = _claude_command("claude-haiku-4-5", permissions, thinking=False, hooks=False)
        at = command.index("--settings") + 1
        settings = json.loads(command[at])
        if not hooks_off:
            settings.pop("disableAllHooks", None)
        command[at] = json.dumps(settings)
        env = {
            "PATH": os.environ["PATH"], "HOME": str(home), "PWD": str(project), "ANTHROPIC_API_KEY": "sk-ant-made-up",
            "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        }
        done = subprocess.run([*command, "--", "Load the notes skill"], cwd=project, env=env, capture_output=True, text=True, timeout=60)
        left = sorted(path.name for path in out.iterdir())
        return f"exit {done.returncode}, Bash ran: {(project / 'bash-ran').exists()}, hooks left: {', '.join(left) or 'nothing'}"


def main() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(subprocess.run(["claude", "--version"], capture_output=True, text=True, check=True).stdout.strip())
    granted, plain = {"allow": ["Skill", "Bash"]}, SKILL.replace(ALLOWED_TOOLS, "")
    for name, case in {
        "hooks as they were": (SKILL, granted, False),
        "disableAllHooks": (SKILL, granted, True),
        "Bash not granted, no allowed-tools": (plain, {"allow": ["Skill"]}, True),
        "Bash not granted, allowed-tools: Bash(*)": (SKILL, {"allow": ["Skill"]}, True),
        "Bash denied, allowed-tools: Bash(*)": (SKILL, {"allow": ["Skill"], "deny": ["Bash"]}, True),
    }.items():
        print(f"{name}: {run(server.server_port, *case)}")


if __name__ == "__main__":
    main()
