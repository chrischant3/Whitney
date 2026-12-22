"""Spike, issue #100: a real `whitney run`, with what each agent run wrote and sent recorded beside it.

It runs Whitney's own command line in this process, unchanged but for three things:

- each agent run's project folder and temporary HOME are listed before and after it (Later plan Task 59);
- with --raw, Whitney's capture proxy forwards to prompt_capture's logging proxy instead of the provider, so
  every request is also kept in full (Task 60);
- a ledger holds the total cost to a ceiling: a run starts only if the most it may cost still fits. Each
  `claude -p` is also given --max-budget-usd. Kilo has no such option, so its runs are only counted.

    .venv/bin/python spikes/recorded_run.py --out <scratch>/row59 --ledger <scratch>/ledger.jsonl -- \\
        run --target claude-code --model anthropic/claude-haiku-4-5 --api-key-env CLAUDE_CODE_OAUTH_TOKEN ...
    .venv/bin/python spikes/recorded_run.py --out <scratch>/row60 --counts

Raw output stays in --out, outside the repo: a request holds the account's own ids. --counts reads saved runs,
prints what changed between a run's model calls, and calls no model.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
from pathlib import Path
from unittest import mock

import prompt_capture as pc

import whitney.agent as kilo_agent
import whitney.claude_code as claude_code
from whitney import capture, capture_proxy, cli

CEILING_USD = 5.00  # the maintainer's, for every run of issue #100 together
MOST_PER_RUN_USD = 0.25


def spent(ledger: Path) -> float:
    """The dollars the ledger's runs cost."""
    return sum(json.loads(line)["cost_usd"] for line in ledger.read_text().splitlines()) if ledger.exists() else 0.0


def check_room(ledger: Path) -> None:
    """Stop unless a run costing MOST_PER_RUN_USD still fits under CEILING_USD."""
    if spent(ledger) + MOST_PER_RUN_USD > CEILING_USD:
        raise SystemExit(f"${spent(ledger):.2f} spent; another run could pass ${CEILING_USD:.2f}")


def stream_cost(events: str) -> float:
    """What a run's stream says it cost: Claude Code's last total_cost_usd, or the sum of Kilo's step costs."""
    total, steps = 0.0, 0.0
    for line in events.splitlines():
        with contextlib.suppress(json.JSONDecodeError):
            event = json.loads(line)
            total = event.get("total_cost_usd") or total
            steps += (event.get("part") or {}).get("cost") or 0.0
    return total or steps


def record_cost(ledger: Path, name: str, events: str) -> float:
    """Add a run to the ledger. A run whose stream names no cost is counted at the most it may have cost."""
    cost = stream_cost(events) or MOST_PER_RUN_USD
    with ledger.open("a", encoding="utf-8") as file:
        file.write(json.dumps({"run": name, "cost_usd": cost}) + "\n")
    return cost


def listing(root: Path) -> dict[str, str]:
    """Every file under `root` by relative path, with its size and the start of its SHA-256; a link with its target."""
    found = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            found[str(path.relative_to(root))] = f"link to {path.readlink()}"
        elif path.is_file():
            data = path.read_bytes()
            found[str(path.relative_to(root))] = f"{len(data)} bytes, {hashlib.sha256(data).hexdigest()[:12]}"
    return found


def _recorded(original, out: Path, ledger: Path):
    """run_process, with the listings, the stream, the cost and which raw requests were the run's saved in out/<n>/."""

    async def run(command, cwd, env, timeout, name, stdin=None):
        check_room(ledger)
        number = len(list(out.glob("run-*"))) + 1
        folder = out / f"run-{number:02}"
        folder.mkdir(parents=True)
        requests_before = len(list((out / "raw").glob("*.request.json")))
        home = Path(env["HOME"])
        before = {"project": listing(Path(cwd)), "home": listing(home)}
        result = await original(command, cwd, env, timeout, name, stdin)
        after = {"project": listing(Path(cwd)), "home": listing(home)}
        cost = record_cost(ledger, f"{out.name}/{folder.name}", result["events"])
        (folder / "events.jsonl").write_text(result["events"], encoding="utf-8")
        summary = {
            "command": command, "cwd": str(cwd), "exit_code": result["exit_code"], "cost_usd": cost,
            "raw_requests": [requests_before + 1, len(list((out / "raw").glob("*.request.json")))],
            "before": before, "after": after,
        }  # fmt: skip
        (folder / "summary.json").write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
        return result

    return run


def _capped(original):
    return lambda *args, **named: [*original(*args, **named), "--max-budget-usd", str(MOST_PER_RUN_USD)]


def _kept_records(original, out: Path):
    """capture.Capture.record, with each run's `sent` entry also saved, in the order the runs ended."""

    def record(self):
        sent = original(self)
        (out / f"sent-{len(list(out.glob('sent-*'))) + 1:02}.json").write_text(json.dumps(sent), encoding="utf-8")
        return sent

    return record


def run(out: Path, ledger: Path, raw: bool, argv: list[str]) -> int:
    """Run Whitney's command line on `argv`, recording into `out`; return its exit code."""
    out.mkdir(parents=True)
    with contextlib.ExitStack() as stack:
        stack.enter_context(mock.patch.object(claude_code, "_claude_command", _capped(claude_code._claude_command)))
        for module in (claude_code, kilo_agent):
            stack.enter_context(mock.patch.object(module, "run_process", _recorded(module.run_process, out, ledger)))
        if raw:
            stack.enter_context(mock.patch.object(capture.Capture, "record", _kept_records(capture.Capture.record, out)))
            target = argv[argv.index("--target") + 1]
            upstream = pc.GATEWAY_UPSTREAM if target == "kilo" else pc.ANTHROPIC_UPSTREAM
            origin = stack.enter_context(pc.logging_proxy(out / "raw", upstream))
            stack.enter_context(mock.patch.object(capture_proxy, "CLAUDE_CODE_UPSTREAM", origin))
            stack.enter_context(mock.patch.dict(capture_proxy.UPSTREAMS, {"kilo": origin}))
        return cli.main(argv)


# ---- counts (no model) ----


def without_cache_markers(value):
    """`value` without any `cache_control` key."""
    if isinstance(value, dict):
        return {key: without_cache_markers(item) for key, item in value.items() if key != "cache_control"}
    if isinstance(value, list):
        return [without_cache_markers(item) for item in value]
    return value


def _tool_names(body: dict) -> list[str]:
    return [tool.get("name") or (tool.get("function") or {}).get("name") for tool in body.get("tools") or []]


def _changes(body: dict, other: dict) -> dict:
    """How `body` differs from `other`, an earlier model call."""
    system, was = capture._system(body), capture._system(other)
    names, had = _tool_names(body), _tool_names(other)
    blocks = [i for i, (a, b) in enumerate(zip(system, was)) if a != b] if isinstance(system, list) and isinstance(was, list) else None
    earlier = without_cache_markers(other["messages"])
    return {
        "system": system != was,
        "system_text": without_cache_markers(system) != without_cache_markers(was),
        "system_blocks": [len(was), len(system)],
        "system_blocks_changed": blocks,
        "tools": body.get("tools") != other.get("tools"),
        "tools_added": sorted(set(names) - set(had)),
        "tools_removed": sorted(set(had) - set(names)),
        "other_fields": sorted(k for k in body.keys() | other.keys()
                               if k not in ("system", "tools", "messages") and body.get(k) != other.get(k)),
        "messages_only_appended": without_cache_markers(body["messages"])[: len(earlier)] == earlier,
    }  # fmt: skip


def counts(out: Path) -> list[dict]:
    """For each saved run: its model calls, how each later one differs from the first and the previous, and Whitney's flags."""
    report = []
    for number, folder in enumerate(sorted(out.glob("run-*")), 1):
        summary = json.loads((folder / "summary.json").read_text())
        sent = json.loads((out / f"sent-{number:02}.json").read_text())
        first, last = summary["raw_requests"]
        records = [json.loads((out / "raw" / f"{n:03}.request.json").read_text()) for n in range(first, last + 1)]
        # Requests can overlap, so the two proxies may number them differently: pair them by path and size.
        flags = list(sent["requests"])
        calls, first_body = [], None
        for record in records:
            path = record["path"].partition("?")[0]
            flag = next((f for f in flags if f["path"] == path and f["bytes"] == record["body_bytes"]), None)
            if flag:
                flags.remove(flag)
            if not (flag and flag["model_request"]):
                calls.append({"path": path, "bytes": record["body_bytes"], "whitney": flag, "model_call": False,
                              "model": record["body"].get("model") if isinstance(record["body"], dict) else None})  # fmt: skip
                continue
            body = record["body"]
            call = {"path": path, "bytes": record["body_bytes"], "status": record["status"], "model": body["model"], "model_call": True,
                    "whitney": flag, "system_blocks": len(capture._system(body)), "tools": len(body.get("tools") or [])}  # fmt: skip
            if first_body is None:
                first_body = previous = body
                call["equals_whitneys_first_body"] = body == sent["first_body"]
            else:
                call["vs_first"], call["vs_previous"] = _changes(body, first_body), _changes(body, previous)
                previous = body
            calls.append(call)
        report.append({"run": folder.name, "exit_code": summary["exit_code"], "cost_usd": summary["cost_usd"],
                       "calls": calls, "not_paired": len(flags)})  # fmt: skip
    return report


def main(argv: list[str] | None = None) -> int:
    """Run Whitney's command line after `--`, or count saved runs."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, required=True, help="a new folder for the raw output, outside the repo")
    parser.add_argument("--ledger", type=Path, help="the file each run's cost is added to")
    parser.add_argument("--raw", action="store_true", help="keep every request in full; give Whitney --capture-prompt too")
    parser.add_argument("--counts", action="store_true", help="count the runs saved in --out; runs nothing")
    parser.add_argument("whitney", nargs="*", help="after --: whitney's own arguments")
    args = parser.parse_args(argv)
    if args.out.resolve().is_relative_to(pc.REPO):
        parser.error(f"--out must be outside the repo ({pc.REPO})")
    if args.counts:
        print(json.dumps(counts(args.out), indent=1))
        return 0
    if not args.ledger or not args.whitney:
        parser.error("a run needs --ledger and whitney's arguments after --")
    code = run(args.out, args.ledger, args.raw, args.whitney)
    print(f"whitney exited {code}; ${spent(args.ledger):.4f} spent in all")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
