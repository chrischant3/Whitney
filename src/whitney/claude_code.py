"""Claude Code CLI as an Inspect agent, for the claude-code target, run locally or in the Docker sandbox.

The run sees only the project: an empty temporary HOME and
`--setting-sources project` keep the user's own Claude settings, CLAUDE.md,
memory, plugins and MCP servers out of it, and the environment carries
nothing but PATH, the API key, a fixed git identity with none of the
user's git config, and what version managers need to find the user's
installs (whitney.version_managers). Model calls go to the Anthropic API with that key.

That is a local run. In Docker mode Claude Code runs in a container with no
network and nothing of the host's mounted, and Inspect's bridge answers its
model calls, so the key stays on the host (execute_in_docker).

Like the Kilo agent, it runs without --dangerously-skip-permissions: the
eval grants only the permissions the task needs, through --settings.
"""

import asyncio
import http.client
import importlib.resources
import json
import os
import re
import urllib.error
import urllib.request
from collections.abc import Sequence
from pathlib import Path

from inspect_ai.agent import Agent, AgentState, agent, sandbox_agent_bridge
from inspect_ai.log import transcript
from inspect_ai.model import Model
from inspect_ai.util import sandbox, store

from whitney import capture, capture_proxy
from whitney.agent import (
    PROJECT_DIR,
    RUN_STORE_KEY,
    address_secrets,
    append_final_message,
    check_no_inherited_instructions,
    check_nothing_was_planted,
    copy_outputs,
    other_secrets,
    redact,
    redact_run,
    run_process,
    sandbox_project,
    staged_project,
)
from whitney.container import STARTED, VERSION_TIMEOUT, harness_version, run_harness
from whitney.docker_bridge import asking_to_think
from whitney.docker_model import ANTHROPIC_TOKEN, answering_model
from whitney.git_env import isolated_git_env
from whitney.hooks import WHY_DOCKER, stepped_in
from whitney.lines import split_lines
from whitney.refusals import Rule, asked, expected
from whitney.steady_folders import SteadyFolder, local_sandbox, own_temp
from whitney.version_managers import copy_global_versions, version_manager_env

MODEL_PREFIX = "anthropic/"
CLAUDE_MODEL = re.compile(r"anthropic/claude-[a-z0-9.-]+")  # a model of the Anthropic API's, as Inspect names it
# The Docker sandbox for this target: Claude Code pinned, no network (docs/spike-findings.md, "Phase 5 Task 36a").
COMPOSE_FILE = Path(str(importlib.resources.files("whitney") / "sandbox" / "claude-code" / "compose.yaml"))
DOCKER_HOME = "/tmp/claude-eval-home"  # empty, and made for each run: the container's own HOME holds nothing either
# The key Claude Code is given in the container. The real one stays with Inspect, on the host.
BRIDGE_KEY = "sk-none"
# Claude Code's own settings, which refuse its file tools a path outside the project in every permission mode, whatever is
# allowed (https://code.claude.com/docs/en/permissions). An older Claude Code ignores them, so it isn't started
# (_check_stays_in_project): reads need 2.1.257, writes 2.1.314.
STAYS_IN_PROJECT = {"blockReadsOutsideWorkingDirectories": True, "blockWritesOutsideWorkingDirectories": True}
STAYS_IN_PROJECT_SINCE = (2, 1, 314)
VERSION = re.compile(r"(\d{1,9})\.(\d{1,9})\.(\d{1,9})")  # as `claude --version` begins: "2.1.333 (Claude Code)"
KEY_CHECK_URL = f"{capture_proxy.CLAUDE_CODE_UPSTREAM}/v1/models"  # listing models calls none, so the check costs nothing
KEY_CHECK_TIMEOUT_SECONDS = 15
ANTHROPIC_VERSION_HEADER = "2023-06-01"
# The variable a `claude setup-token` subscription token is given in, and given to Claude Code in. Under
# `claude -p` an ANTHROPIC_API_KEY that is set wins over it, so a run gets one or the other, never both.
SUBSCRIPTION_TOKEN = "CLAUDE_CODE_OAUTH_TOKEN"
DOCKER_NEEDS_A_KEY = (
    f"Docker mode needs an API key: Inspect's bridge calls the model with it on the host, "
    f"and a subscription token ({SUBSCRIPTION_TOKEN}) can't be used for that; run it locally, or use an API key"
)


@agent
def claude_code(
    model: str,
    harness_permissions: dict[str, list[str]] | None = None,
    local_project_files: dict[str, str] | None = None,
    local_output_targets: dict[str, str] | None = None,
    timeout: int = 300,
    api_key_env: str | None = "ANTHROPIC_API_KEY",
    execution: str = "local",
    capture_prompt: bool = False,
    thinking: bool = False,
    capture_texts: dict[str, str] | None = None,
    stays_in_project: bool = False,
    hooks: bool = False,
) -> Agent:
    """Run `claude -p` once on the sample's prompt, in the project folder.

    A local run starts the host's Claude Code with the API key. A Docker run
    starts the image's Claude Code in the sandbox, which has no network: its
    model calls go to Inspect's bridge inside the container, and Inspect
    answers each with the Claude model it asks for, so the key never enters
    the container. Both use the same command line.

    Args:
        model: the model under evaluation, as anthropic/<model>.
        harness_permissions: Claude Code's `permissions` settings block, e.g.
            {"allow": ["Bash", "Edit"], "deny": [...]}, so the agent can work
            headlessly without being granted more than the eval needs.
        local_project_files: optional files to stage in a temporary host
            project instead of the sandbox's project (for code-generation evals).
        local_output_targets: files to copy from that staged project into the
            active Inspect sandbox after the run.
        timeout: seconds before the run is killed.
        api_key_env: the environment variable holding the
            Anthropic API key; it reaches Claude Code as ANTHROPIC_API_KEY.
            SUBSCRIPTION_TOKEN names a `claude setup-token` token instead,
            which reaches it as itself, with no ANTHROPIC_API_KEY.
            In Docker mode the task gives Inspect the model with the key
            (docker_model.answering_model), and here it is for a subagent's
            own model; SUBSCRIPTION_TOKEN is refused.
        execution: "local" or "docker".
        capture_prompt: record what was sent to the model (whitney.capture):
            locally through the logging proxy, as ANTHROPIC_BASE_URL; in
            Docker from Inspect's own log of the bridged calls.
        thinking: tell Claude Code to show its thinking (CLAUDE_CODE_THINKING
            in --settings), so the text is in the stream; its level stays
            Claude Code's own.
        capture_texts: what to look for in the requests (capture.texts_to_find), redacted.
        stays_in_project: refuse Claude Code's file tools every path outside the project (STAYS_IN_PROJECT),
            for a prompt from a downloaded dataset. An eval file's runs leave it out: what the
            project's own rules stop is what they measure.
        hooks: run the hooks the project's settings hold, and with them those of its skills and, where the
            project has no settings, its fixture's: Claude Code has one switch. Docker only: a hook is a command.

    Side effects: stores exit_code, the stream-json events, stderr,
    ended_early, permission_denials and api_key_source under RUN_STORE_KEY
    (and auth_failed, only when the API refused the key),
    with the API key's value redacted (in Docker mode the container never
    has it, and the host's is redacted all the same, with the login and any
    key in an address: agent.address_secrets). A denied skill that a
    `Skill(<name>)` rule in harness_permissions' `deny` list switched off
    doesn't make ended_early true (see _outcome). A Docker run also stores
    harness_version, what the container's `claude --version` printed.
    With capture_prompt or thinking, it also stores `sent` (capture only)
    and `thinking` (capture.run_entries); with neither, a run records only
    the fields above and starts no proxy.

    Raises:
        ValueError: model isn't anthropic/<model>, execution is neither, or
            Docker mode is given SUBSCRIPTION_TOKEN or local_project_files (all at
            construction); or, when the run starts, hooks are asked for and it
            isn't in a container; or, in local mode, api_key_env isn't set, or
            stays_in_project is asked of a Claude Code too old for it.
    """
    if not model.startswith(MODEL_PREFIX):
        raise ValueError(f"the claude-code target runs Anthropic models: use --model anthropic/<model>, got {model!r}")
    if execution not in ("local", "docker"):
        raise ValueError("execution must be 'local' or 'docker'")
    if execution == "docker" and api_key_env == SUBSCRIPTION_TOKEN:
        raise ValueError(DOCKER_NEEDS_A_KEY)
    if execution == "docker" and local_project_files is not None:
        raise ValueError("files staged on the host can't be used in Docker mode, where the project is the container's")
    permissions = {**(harness_permissions or {}), **(STAYS_IN_PROJECT if stays_in_project else {})}
    command = _claude_command(model.removeprefix(MODEL_PREFIX), permissions, thinking, hooks)
    asked_for = asked("claude-code", harness_permissions or {})
    told = f"--settings {json.dumps(capture.CLAUDE_CODE_THINKING)}"
    watch = capture.watch_for(capture_prompt, thinking, capture_texts, told, model)

    def another_claude(asked_for: str) -> Model | str | None:
        """What answers a request for `asked_for`, a subagent's own model say. None is --model, with the eval's settings.

        A name in another form could reach a provider with other credentials of the host's.
        """
        if asked_for == model or not CLAUDE_MODEL.fullmatch(asked_for):
            return None
        return answering_model(asked_for, model, api_key_env, None)

    async def execute_in_docker(state: AgentState) -> AgentState:
        if hooks and local_sandbox(sandbox()):
            raise ValueError("hooks only run in Docker, and Inspect was told to use another sandbox: leave out --sandbox and INSPECT_EVAL_SANDBOX")
        # "inspect" is the bridge's own name for the eval's --model. Claude Code is told the model's real
        # name, as in a local run: a name it doesn't know makes it misprice the run (spike, 2026-11-11).
        # It gets the thinking and effort that Claude Code asks for, as in a local run too.
        async with sandbox_agent_bridge(state, model="inspect", model_resolver=another_claude, forward_generation_config=True, filter=asking_to_think) as bridge:
            sbox = sandbox()
            env = {
                "HOME": DOCKER_HOME,
                "ANTHROPIC_BASE_URL": f"http://localhost:{bridge.port}",
                "ANTHROPIC_API_KEY": BRIDGE_KEY,
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",  # there is no network for it to reach
            }
            await sbox.exec(["mkdir", "-p", DOCKER_HOME])
            version = await harness_version(sbox, "claude")
            # The container was never given the host's key, so this should find nothing. The record goes
            # into the eval log, so it is redacted as a local run's is.
            names = ("ANTHROPIC_API_KEY", ANTHROPIC_TOKEN, key_variable(api_key_env))
            secrets = [*(os.environ[name] for name in names if os.environ.get(name)), *address_secrets(), *other_secrets()]
            start = len(transcript().events) if watch else 0
            store().set(RUN_STORE_KEY, STARTED)
            run = await run_harness(sbox, [*command, "--", state.messages[-1].text], PROJECT_DIR, env, timeout)
            if watch:
                sent = capture.from_inspect_log(
                    list(transcript().events)[start:], transcript().attachments, watch.texts, lambda text: redact(text, secrets)
                )
                run |= capture.run_entries(watch, sent, run["events"], docker=True)
            run = redact_run({**run, **_outcome(run["events"], asked_for)}, secrets)
            store().set(RUN_STORE_KEY, {**run, **({"harness_version": version} if version else {})})
        return bridge.state

    async def execute(state: AgentState) -> AgentState:
        if hooks:
            raise ValueError(f"hooks only run in Docker: {WHY_DOCKER}")
        key = os.environ.get(api_key_env)
        if not key:
            raise ValueError(f"{api_key_env} is not set; put it in .env or the environment")
        # Claude Code is given the key as ANTHROPIC_API_KEY (_run's default), a token as itself.
        given_as = {"given_as": SUBSCRIPTION_TOKEN} if api_key_env == SUBSCRIPTION_TOKEN else {}
        how = {**given_as, "stays_in_project": stays_in_project}
        sbox = sandbox()
        prompt = [*command, "--", state.messages[-1].text]  # "--": a prompt such as "--version" stays the prompt
        if local_project_files is None:
            project_dir = await sandbox_project(sbox)
            run = await _run(prompt, project_dir, key, timeout, asked_for, watch, **how)
        else:
            with staged_project(local_project_files) as project_dir:
                run = await _run(prompt, project_dir, key, timeout, asked_for, watch, **how)
                if local_output_targets:
                    run["copied_outputs"], run["missing_outputs"] = await copy_outputs(
                        sbox, project_dir, local_output_targets, [key, *other_secrets()]
                    )
        store().set(RUN_STORE_KEY, run)
        append_final_message(state, run, model)
        return state

    return execute_in_docker if execution == "docker" else execute


class _RedirectRefused(urllib.request.HTTPRedirectHandler):
    """Follows no redirect, so the key goes only to KEY_CHECK_URL, never to a host a reply names."""

    def redirect_request(self, *args, **kwargs):
        return None


_NO_REDIRECTS = urllib.request.build_opener(_RedirectRefused)


def key_variable(api_key_env: str | None) -> str:
    """The variable holding a local run's Anthropic key: api_key_env (--api-key-env), else ANTHROPIC_API_KEY."""
    return api_key_env or "ANTHROPIC_API_KEY"


def key_refused(key: str) -> bool:
    """True if the Anthropic API answers 401 Unauthorized to `key` when asked for one model (KEY_CHECK_URL).

    Any other answer, or none, is False: the key may still work, and if it
    doesn't, the run's own results say so (_outcome's auth_failed).
    """
    headers = {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION_HEADER}
    request = urllib.request.Request(f"{KEY_CHECK_URL}?limit=1", headers=headers)
    try:
        _NO_REDIRECTS.open(request, timeout=KEY_CHECK_TIMEOUT_SECONDS).close()
    except urllib.error.HTTPError as e:  # a redirect lands here too, with the key not sent on
        return e.code == 401
    # No answer: a refused connection, DNS or a timeout (OSError); a reply that isn't HTTP; or a key
    # Python won't put in a header, such as one ending in a newline, whose error would quote it.
    except (OSError, http.client.HTTPException, ValueError):
        return False
    return False


def _claude_command(model_id: str, harness_permissions: dict[str, list[str] | bool], thinking: bool, hooks: bool) -> list[str]:
    # A skill or a fixture can bring hooks of its own, which run commands on this machine with the API key in reach.
    off = {} if hooks else {"disableAllHooks": True}
    settings = {"permissions": harness_permissions, **off, **(capture.CLAUDE_CODE_THINKING if thinking else {})}
    return [
        "claude", "-p",
        "--setting-sources", "project",
        "--strict-mcp-config",  # no --mcp-config, so no MCP servers at all
        "--settings", json.dumps(settings),
        "--model", model_id,
        "--output-format", "stream-json", "--verbose",  # stream-json needs --verbose with -p
        *(["--include-hook-events"] if hooks else []),  # or the stream doesn't say what a hook did
    ]  # fmt: skip


async def _run(
    command: list[str], project_dir: Path, key: str, timeout: int, asked_for: Sequence[Rule] = (),
    watch: capture.Watch | None = None, given_as: str = "ANTHROPIC_API_KEY", stays_in_project: bool = False,
) -> dict:
    check_no_inherited_instructions(project_dir, claude_code=True)
    was_a_repository = (project_dir / ".git").exists()
    secrets = [key, *other_secrets()]
    proxy = capture_proxy.proxied(watch, capture_proxy.CLAUDE_CODE_UPSTREAM, lambda text: redact(text, secrets))
    # Claude Code writes this path near the start of the prompt, so its name repeats (whitney.steady_folders).
    with SteadyFolder("claude-eval-home-", inside=project_dir.parent) as home, proxy as (origin, captured):
        copy_global_versions(Path(home))
        env = {**version_manager_env(), "PATH": os.environ["PATH"], "HOME": home, "PWD": str(project_dir)}
        env["TMPDIR"] = env["CLAUDE_CODE_TMPDIR"] = own_temp(project_dir)  # Claude Code ignores TMPDIR for its session files
        if stays_in_project:
            await _check_stays_in_project(project_dir, env)
        env[given_as] = key
        if origin:
            env["ANTHROPIC_BASE_URL"] = origin
        # stdin closed: with it open, claude -p waits for piped input before starting.
        run = await run_process(command, project_dir, {**env, **isolated_git_env(project_dir)}, timeout, "claude -p", asyncio.subprocess.DEVNULL)
    check_nothing_was_planted(project_dir, claude_code=True, is_a_repository=was_a_repository)
    run |= capture.run_entries(watch, captured.record() if captured else None, run["events"], docker=False)
    # Its Bash tool can print the key, and the transcript goes into the eval log. The outcome is read first, from the events as they were.
    return redact_run({**run, **_outcome(run["events"], asked_for)}, secrets)


async def _check_stays_in_project(project_dir: Path, env: dict[str, str]) -> None:
    """Raise a ValueError if the Claude Code that a run in `project_dir` with `env` starts is too old to obey STAYS_IN_PROJECT.

    It is asked there, as the run is started there: a version manager can pick
    another install for it than for the user's own shell. A run on an older
    one looks like any other, with every file on the machine in reach.
    """
    done = await run_process(["claude", "--version"], project_dir, env, VERSION_TIMEOUT, "claude --version", asyncio.subprocess.DEVNULL)
    version = VERSION.match(done["events"].strip())
    if version and tuple(map(int, version.groups())) >= STAYS_IN_PROJECT_SINCE:
        return
    needed = ".".join(map(str, STAYS_IN_PROJECT_SINCE))
    said, then = f"says {version[0]}" if version else "gave no version", "Update Claude Code and run it again"
    if done["exit_code"] == 124:  # run_process stopped it
        said, then = f"didn't finish within {VERSION_TIMEOUT} seconds", "See whether it does in your own shell, then run this again"
    raise ValueError(
        f"this eval needs Claude Code {needed} or later, and `claude --version` {said}. Its prompts come from a downloaded dataset, "
        f"and an older Claude Code ignores the setting that keeps its file tools inside the project. {then}"
    )


def _outcome(events: str, asked_for: Sequence[Rule]) -> dict:
    """What the transcript's init and result events say about the run.

    A run with a background subagent has more than one result event: the main
    turn ending, then the answer once the subagent finished
    (docs/spike-findings.md, Claude Code 2.1.322). So permission_denials
    gathers every result event's list, once per tool_use_id, and final_text
    is the last one's text, even an error's. It's only kept in the record: the
    transcript ends on whitney.checks.stream.final_reply. ended_early is True
    unless every result event reports success and none lists a denial: a denial
    means the harness, not the agent, decided. auth_failed, present only when True, says a result
    event reports the API's 401: the key was refused, at the start or later.

    One kind of denial doesn't count: a skill that `asked_for`, the eval
    file's own deny rules, switched off (whitney.refusals). The file asked
    for that refusal, and the agent carries on without the skill, so the
    result is still the agent's. It stays in permission_denials.

    ended_early is True as well if a hook of the project's stepped in
    (whitney.hooks), so that no check credits the agent with the hook's work.
    """
    init, results, read = {}, [], []
    for line in split_lines(events):
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):  # not JSON, or no JSON that a harness would print
            continue
        if not isinstance(event, dict):
            continue
        read.append(event)
        if event.get("type") == "system" and event.get("subtype") == "init":
            init = event
        elif event.get("type") == "result":
            results.append(event)
    denials = _all_denials(results)
    succeeded = bool(results) and all(r.get("subtype") == "success" and not r.get("is_error") for r in results)
    # A refused key: the result event Claude Code 2.1.333 prints carries the API's status
    # (tests/data/claude-code-events/invalid-key.jsonl).
    refused = any(r.get("api_error_status") == 401 for r in results)
    return {
        "ended_early": not succeeded or stepped_in(read) or any(not expected(asked_for, denial) for denial in denials),
        "permission_denials": denials,
        "api_key_source": init.get("apiKeySource"),
        "final_text": results[-1].get("result") if results else None,
        **({"auth_failed": True} if refused else {}),
    }


def _all_denials(results: list[dict]) -> list[dict]:
    """Every result event's permission denials, in order, each tool_use_id once; one without an id is always kept."""
    denials, seen = [], set()
    for result in results:
        for denial in result.get("permission_denials") or []:
            key = denial.get("tool_use_id")
            if key is None or key not in seen:
                seen.add(key)
                denials.append(denial)
    return denials
