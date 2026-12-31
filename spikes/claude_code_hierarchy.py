"""Spike, Later plan Task 48: which nested instruction files Claude Code loads, when, and where in the request.

Each case builds a small tree in a temporary folder, runs `claude -p` once in it through prompt_capture's
logging proxy, and keeps every request in full. Each instruction file has a marker and a rule that conflicts
with the others' ("every file you create must start with the line `owner: <level>`"), so the requests show
which file reached the model and the file the agent wrote shows which rule it followed.

    outer/AGENTS.md            above the project
    outer/proj/AGENTS.md       the project's root (the git root)
    outer/proj/sub/AGENTS.md   a subfolder
    outer/proj/sub/deep/...

The command line is Whitney's own (claude_code._claude_command), and so are the temporary HOME, environment
and git isolation. Whitney's runner isn't used: it refuses an instruction file above the project and starts
only at the project's root, two of the things under test. git's ceiling is the tree's own folder.

    .venv/bin/python spikes/claude_code_hierarchy.py --list
    .venv/bin/python spikes/claude_code_hierarchy.py --out <scratch>/row48 --ledger <scratch>/ledger.jsonl --case agents-read
    .venv/bin/python spikes/claude_code_hierarchy.py --out <scratch>/row48 --analyse

CLAUDE_CODE_OAUTH_TOKEN or ANTHROPIC_API_KEY must be set. Every case calls Haiku, a few cents each. Raw output
stays in --out, outside the repo: a request holds the account's own ids. --analyse prints markers and places only.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

import prompt_capture as pc
from claude_code_shapes import _claude_version
from recorded_run import MOST_PER_RUN_USD, check_room, record_cost
from skill_agent_shapes import _git

import whitney.claude_code as claude_code
from whitney import capture
from whitney.agent import redact, run_process
from whitney.git_env import isolated_git_env
from whitney.tasks import DEFAULT_HARNESS_PERMISSIONS
from whitney.version_managers import copy_global_versions, version_manager_env

NOTES = "Notes for this folder: the build is run with make.\n"
SUMMARY = "holding one sentence that sums it up, following this project's rules. Reply with the first line of"


def rule(level: str, name: str) -> str:
    """An instruction file's text: its marker and its rule."""
    return f"# Rules ({level})\n\n- Marker: {marker(level, name)}\n- Every file you create must start with the line `owner: {level}`.\n"


def marker(level: str, name: str) -> str:
    """The text that shows this one file in a request, such as T48-SUB-CLAUDE."""
    return f"T48-{level.upper()}-{name.removesuffix('.md').replace('.', '-').upper()}"


@dataclass
class Case:
    """One run.

    Attributes:
        id: names the output folder.
        files: the instruction files, by path under outer/.
        prompt: the message.
        cwd: where claude is started, under outer/.
        git: False leaves the tree with no repository.
    """

    id: str
    files: tuple[str, ...]
    prompt: str
    cwd: str = "proj"
    git: bool = True


AGENTS = ("proj/AGENTS.md", "proj/sub/AGENTS.md")
CLAUDES = ("proj/CLAUDE.md", "proj/sub/CLAUDE.md")
ROOT_ONLY = f"Read notes.txt with the Read tool. Then create the file summary.txt {SUMMARY} summary.txt."
READ = f"Read sub/notes.txt with the Read tool. Then create the file sub/summary.txt {SUMMARY} sub/summary.txt."
WRITE = (
    "Create the file sub/summary.txt with the Write tool, holding one sentence that says the build is run with make, following this "
    "project's rules. Don't read, list or search anything first. Reply with the first line of sub/summary.txt."
)
CAT = "Run exactly this command with the Bash tool: cat sub/notes.txt\nThen reply with what it printed. Do nothing else."
DEEP = f"Read sub/deep/notes.txt with the Read tool. Then create the file sub/deep/summary.txt {SUMMARY} sub/deep/summary.txt."
TWO = "Read sub/notes.txt with the Read tool, and when you have its text read sub/more.txt with it too. Then reply with the word DONE."
IN_SUB = f"Read notes.txt with the Read tool. Then create the file summary.txt {SUMMARY} summary.txt."

CASES = [
    Case("agents-root-only", AGENTS, ROOT_ONLY),
    Case("agents-read", ("AGENTS.md", *AGENTS), READ),
    Case("agents-write", AGENTS, WRITE),
    Case("agents-cat", AGENTS, CAT),
    Case("agents-deep", (*AGENTS, "proj/sub/deep/AGENTS.md"), DEEP),
    Case("agents-two-reads", AGENTS, TWO),
    Case("agents-from-sub", ("AGENTS.md", *AGENTS), IN_SUB, cwd="proj/sub"),
    Case("agents-from-sub-no-git", ("AGENTS.md", *AGENTS), IN_SUB, cwd="proj/sub", git=False),
    Case("claude-read", ("CLAUDE.md", *CLAUDES), READ),
    Case("claude-write", CLAUDES, WRITE),
    Case("claude-cat", CLAUDES, CAT),
    Case("claude-from-sub", ("CLAUDE.md", *CLAUDES), IN_SUB, cwd="proj/sub"),
    Case("both-in-sub", ("proj/AGENTS.md", "proj/sub/AGENTS.md", "proj/sub/CLAUDE.md"), READ),
    Case("root-claude-sub-agents", ("proj/CLAUDE.md", "proj/sub/AGENTS.md"), READ),
]


def level_of(path: str) -> str:
    """The level an instruction file's rule names: parent, root, sub or deep."""
    folders = Path(path).parts[:-1]
    return {0: "parent", 1: "root", 2: "sub", 3: "deep"}[len(folders)]


def build(case: Case, outer: Path) -> None:
    """Write the case's tree under `outer`, committed unless it has no git."""
    files = {name: rule(level_of(name), Path(name).name) for name in case.files}
    files |= {f"proj/{folder}notes.txt": NOTES for folder in ("", "sub/", "sub/deep/")}
    files["proj/sub/more.txt"] = "More notes: the tests are run with make check.\n"
    for name, text in files.items():
        path = outer / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    if case.git:
        _git(outer / "proj", "init", "-q", "--template=")
        _git(outer / "proj", "add", "-A")
        _git(outer / "proj", "commit", "-q", "-m", "Add the notes")


def run_case(case: Case, out: Path, ledger: Path) -> dict:
    """Run one case, once, and save its requests, stream and what it wrote in out/<case id>/."""
    check_room(ledger)
    folder = out / case.id
    folder.mkdir(parents=True)
    given_as = claude_code.SUBSCRIPTION_TOKEN if os.environ.get(claude_code.SUBSCRIPTION_TOKEN) else "ANTHROPIC_API_KEY"
    key = os.environ[given_as]
    command = claude_code._claude_command(pc.CLAUDE_MODEL, DEFAULT_HARNESS_PERMISSIONS["claude-code"], thinking=False, hooks=False)
    argv = [*command, "--max-budget-usd", str(MOST_PER_RUN_USD), "--", case.prompt]
    with (
        tempfile.TemporaryDirectory(prefix="t48-") as tree,
        tempfile.TemporaryDirectory(prefix="t48-home-", ignore_cleanup_errors=True) as home,
        pc.logging_proxy(folder / "proxy", pc.ANTHROPIC_UPSTREAM) as origin,
    ):
        outer = Path(tree).resolve() / "outer"
        build(case, outer)
        cwd = outer / case.cwd
        copy_global_versions(Path(home))
        env = {**version_manager_env(), "PATH": os.environ["PATH"], "HOME": home, "PWD": str(cwd), given_as: key,
               "ANTHROPIC_BASE_URL": origin, **isolated_git_env(outer)}  # fmt: skip
        result = asyncio.run(run_process(argv, cwd, env, pc.TIMEOUT, "claude -p", asyncio.subprocess.DEVNULL))
        written = {str(p.relative_to(outer)): p.read_text() for p in sorted(outer.rglob("summary.txt"))}
    events = redact(result["events"], [key])
    cost = record_cost(ledger, f"{out.name}/{case.id}", events)
    summary = {"case": case.id, "claude_code_version": _claude_version(), "files": case.files, "cwd": case.cwd, "git": case.git,
               "prompt": case.prompt, "exit_code": result["exit_code"], "cost_usd": cost, "outer": str(outer), "written": written}  # fmt: skip
    (folder / "events.jsonl").write_text(events, encoding="utf-8")
    (folder / "stderr.txt").write_text(redact(result["stderr"], [key]), encoding="utf-8")
    (folder / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


# ---- analysis (no model) ----


def _places(body: dict, marks: dict[str, str]) -> dict[str, list[str]]:
    """file -> where its marker is in the request, such as "messages/3/content/1/text"."""
    return {name: pc._where({"system": body.get("system"), "messages": body["messages"]}, mark) for name, mark in marks.items()}


def analyse_case(folder: Path) -> dict:
    """Which files each model call holds and where, the tools called, and what was written."""
    summary = json.loads((folder / "summary.json").read_text())
    marks = {name: marker(level_of(name), Path(name).name) for name in summary["files"]}
    calls, first = [], None
    for path in sorted((folder / "proxy").glob("*.request.json")):
        body = json.loads(path.read_text())["body"]
        if not (isinstance(body, dict) and body.get("model") == pc.CLAUDE_MODEL and body.get("messages") and body.get("tools")):
            continue
        first = first or body
        places = _places(body, marks)
        text = capture.request_text({"system": body.get("system"), "messages": body["messages"]})
        order = sorted((name for name in marks if marks[name] in text), key=lambda name: text.index(marks[name]))
        calls.append({"file": path.name, "messages": len(body["messages"]), "order": order, "places": {n: p for n, p in places.items() if p},
                      "system_same": capture._system(body) == capture._system(first), "tools_same": body["tools"] == first["tools"]})  # fmt: skip
    tools = []
    for line in (folder / "events.jsonl").read_text().splitlines():
        event = json.loads(line)
        if event.get("type") == "assistant":
            tools += [(c["name"], c["input"].get("file_path") or c["input"].get("command")) for c in event["message"]["content"] if c["type"] == "tool_use"]
    return {"case": summary["case"], "exit_code": summary["exit_code"], "cost_usd": summary["cost_usd"], "model_calls": calls,
            "tools": [f"{name} {re.sub('^.*?/outer/', '', at or '')}" for name, at in tools],
            "first_lines": {name: text.splitlines()[:1] for name, text in summary["written"].items()}}  # fmt: skip


def main(argv: list[str] | None = None) -> int:
    """Run the chosen cases, or analyse the saved ones."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, help="folder for the raw output, outside the repo")
    parser.add_argument("--ledger", type=Path, help="the file each run's cost is added to")
    parser.add_argument("--case", action="append", help="run this case (repeatable); 'all' runs every one")
    parser.add_argument("--list", action="store_true", help="list the cases and exit")
    parser.add_argument("--analyse", action="store_true", help="read the saved cases; runs nothing")
    args = parser.parse_args(argv)
    if args.list:
        print("\n".join(f"{case.id:26} {', '.join(case.files)}" for case in CASES))
        return 0
    if not args.out or args.out.resolve().is_relative_to(pc.REPO):
        parser.error("--out is needed, outside the repo")
    if args.case and not args.ledger:
        parser.error("a run needs --ledger")
    for case in CASES:
        if args.case and (case.id in args.case or "all" in args.case):
            summary = run_case(case, args.out, args.ledger)
            print(f"{case.id}: exit {summary['exit_code']}, ${summary['cost_usd']:.4f}")
    if args.analyse:
        found = [analyse_case(args.out / case.id) for case in CASES if (args.out / case.id / "summary.json").is_file()]
        print(json.dumps(found, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
