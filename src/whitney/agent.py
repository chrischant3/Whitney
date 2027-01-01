"""Kilo CLI as an Inspect agent, running locally or in the Docker bridge sandbox.

Modelled on inspect_swe's opencode() agent, with deliberate differences:
- no --dangerously-skip-permissions, because permissions are what we test;
- Docker mode keeps Kilo's connection isolated behind Inspect's bridge;
  local mode runs Kilo in a temporary HOME holding only a copy of the user's
  Kilo login and ~/.tool-versions, with the provider settings from their
  global config, or a provider key the user names (api_key_env), and none of
  the rest of their environment beyond the version managers' roots and pins
  (whitney.version_managers);
- a non-zero exit is recorded as evidence rather than raised, because an
  auto-rejected permission (exit 1) is an outcome we score.
"""

import asyncio
import atexit
import base64
import contextlib
import functools
import html
import importlib.resources
import json
import os
import re
import signal
import subprocess
import tempfile
from collections.abc import Iterable, Iterator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, unquote_plus

from inspect_ai.agent import Agent, AgentState, agent, sandbox_agent_bridge
from inspect_ai.log import transcript
from inspect_ai.model import ChatMessageAssistant, ChatMessageUser, Model
from inspect_ai.util import SandboxEnvironment, sandbox, store

from whitney import capture, capture_proxy, kilo_models
from whitney.checks.reply import NO_REPLY
from whitney.checks.stream import final_reply
from whitney.container import STARTED, harness_version, run_harness
from whitney.credentials import CredentialsError, check_login_goes_to_kilo, kilo_auth_path
from whitney.docker_bridge import as_a_local_run_records, asking_to_think, replies_to_kilo
from whitney.docker_model import ENTITIES, FILE_REFERENCE, KEY_VARIABLES, ORDINARY, address_variable, however_written
from whitney.git_env import ISOLATED_GIT_ENV, isolated_git_env  # ISOLATED_GIT_ENV: callers import it from here too
from whitney.interrupts import ctrl_c_held
from whitney.kilo_models import bridge_kilo_model
from whitney.project_files import AGENT_SECTIONS, CLAUDE_CODE_ASSET_DIRS, CONFIG_PATHS, KILO_CONFIG_DIRS, KILO_SKILL_DIRS, ROOT_INSTRUCTIONS
from whitney.static_checks import parse_jsonc
from whitney.steady_folders import SteadyFolder, own_temp, settle
from whitney.version_managers import absolute_path, copy_global_versions, program, version_manager_env

PROJECT_DIR = "project"
# Package data, so an installed Whitney has it too. Docker needs a real file with its Dockerfile beside it,
# which an ordinary install gives; Whitney can't run its Docker sandbox from a zipped package.
COMPOSE_FILE = Path(str(importlib.resources.files("whitney") / "sandbox" / "compose.yaml"))
RUN_STORE_KEY = "kilo_run"
DOCKER_HOME = "/home/node"  # the sandbox image's unprivileged user (sandbox/Dockerfile)
CONFIG_TIMEOUT = 60  # seconds; `kilo debug config` took under 4 on Kilo 7.10.0
PS_TIMEOUT = 10  # seconds; `ps` takes a fraction of one

# What a local Kilo run keeps of the caller's environment: enough to find
# programs, set the locale and reach the network through a proxy. The agent's
# shell inherits Kilo's environment, and its tool output is stored in the eval
# log, so provider keys, cloud and CI tokens and GIT_* variables stay out.
# The host's keys Inspect may answer a bridged Docker call with, which a Docker Kilo run's record is redacted of.
DOCKER_HOST_KEYS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "KILO_API_KEY")
CUSTOM_HEADERS = ("ANTHROPIC_CUSTOM_HEADERS", "OPENAI_CUSTOM_HEADERS")  # headers, one a line, that the vendors' clients add to Inspect's calls
# Variables the run's config names as {env:NAME} are added to these.
LOCAL_ENV_PASSTHROUGH = (
    "PATH", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "SHELL", "USER", "LOGNAME",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "no_proxy", "all_proxy",
    "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "SSL_CERT_DIR",
)  # fmt: skip
# Each local run has its own of these, so they always have a value (kilo_home, _run_local_process).
OWN_FOLDERS = ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "PWD", "TMPDIR")

# A local run's last word on Kilo's settings: KILO_CONFIG_CONTENT wins over every file of the project's. Kilo's own
# formatters and language servers start programs from the project, such as node_modules/.bin/biome, after an edit or a
# mere read, and ask no permission. They're off unless a config turns them on (seen on 7.8.27 and 7.10.0, 2026-12-26).
NO_PROJECT_TOOLS = json.dumps({"formatter": False, "lsp": False})
# Kilo's own switches, which no config can undo. With the user's login, Kilo 7.8.28 uploaded each session to Kilo as it ran,
# prompt included and on any provider, and with `share: "auto"` in the project's config it put it at a public link too
# (seen 2026-12-26; 7.11.3 did neither).
STAYS_HERE = {"KILO_DISABLE_SHARE": "1", "KILO_DISABLE_SESSION_INGEST": "1"}

# Kilo's own runtime, Bun, looks for Kilo's optional modules in the folder Kilo is started in and those above it: in
# node_modules, in a package.json that has the module's name, and in the files that the other two name (seen on 7.8.27
# and 7.10.0, 2026-12-27). It runs what it finds, with the run's key, before the first model call.
MODULE_SOURCES = ("node_modules", "package.json", "tsconfig.json", "jsconfig.json")

# Global Kilo config files whose provider settings a local run keeps, in the
# order later files override earlier ones. The rest of the global config
# (instructions, MCP servers, permissions, agents) stays out of the run.
GLOBAL_CONFIG_FILES = ("config.json", "kilo.json", "kilo.jsonc")
ENV_REFERENCE = re.compile(r"\{env:([A-Za-z_][A-Za-z0-9_]*)\}")
REDACTED = "[redacted]"
NO_REPLY_NOTE = f"[Whitney: no reply] {NO_REPLY}"  # ends the transcript of a run with no final reply

# Files the harnesses read from folders above the project: Claude Code loads
# CLAUDE.md, .claude/CLAUDE.md and CLAUDE.local.md from every parent folder, and
# AGENTS.md and .claude/AGENTS.md when none of those is there (its memory docs,
# docs/load-order.md; .claude/CLAUDE.md was seen in a canary run,
# docs/results/2026-11-06-claude-code-canary.md), and Kilo looks for
# AGENTS.md and config up to the repository root, which a staged project doesn't
# have. Kilo also reads skills from .claude/skills/ and .agents/skills/ in each
# folder up to that root (KILO_SKILL_DIRS; seen with `kilo debug skill`,
# docs/load-order.md), and setting GIT_CEILING_DIRECTORIES doesn't stop it; with no
# .git there or above, Kilo reads none, so those are refused only then. Claude Code
# reads .claude/skills/ and .claude/agents/ (CLAUDE_CODE_ASSET_DIRS) from the folders
# above a project that isn't a git repository, and from none above one that is (seen on
# 2.1.322, docs/spike-findings.md, "Phase 5 Task 36"). The
# .claude/ instruction files, .claude/skills/ and .claude/agents/ are named, not the .claude folder: a
# real HOME always has ~/.claude/, and a temp folder under HOME would be refused for nothing.
INHERITED_INSTRUCTION_NAMES = (
    *ROOT_INSTRUCTIONS, "CLAUDE.local.md", ".claude/CLAUDE.md", ".claude/AGENTS.md", "kilo.jsonc", "kilo.json", "opencode.jsonc", "opencode.json",
    *KILO_CONFIG_DIRS, *KILO_SKILL_DIRS,
)  # fmt: skip
# The names that can be the user's own, when TMPDIR is under HOME, so the refusal doesn't lead with removing them.
USERS_OWN = {".claude/CLAUDE.md": "the file if it isn't your own Claude Code memory"} | {
    folder: f"the folder if it isn't your own {folder.split('/')[1]}" for folder in (*KILO_SKILL_DIRS, *CLAUDE_CODE_ASSET_DIRS)
}
MIN_SECRET_LENGTH = 8  # shorter values would redact ordinary words
MIN_SECRET_LINE = 16  # and so would a shorter line of a secret of several lines
MAX_KEY_FILE_BYTES = 64 * 1024  # how much of a file named as {file:...} is read, where a key is far shorter
# The last word of a setting's name (apiKey, auth_token, X-Api-Key, Authorization) that marks its value as a
# secret. The last word, so tokenUrl and sessionId are kept; a URL among them is still read for a password.
SECRET_OPTION_WORDS = {
    "key", "token", "secret", "password", "passphrase", "credential", "credentials", "auth", "authorization", "bearer",
    "session", "cookie",
}  # fmt: skip
# The end of a last word that is several, run together in one case (apikey, OPENAI_APIKEY, ACCESSTOKEN); not anywhere in it,
# so tokenizer is kept, and no plain "key", so monkey is.
SECRET_IN_A_NAME = ("apikey", "secretkey", "accesskey", "accountkey", "privatekey", "token", "secret", "password", "passphrase")
# And of a setting that holds several secrets, and of one that a container isn't given: those, or where something is.
SEVERAL_SECRETS = ("keys", "tokens", "secrets", "passwords", "cookies")
NOT_FOR_A_CONTAINER = (
    *SEVERAL_SECRETS, "headers",
    "url", "uri", "host", "hostname", "endpoint", "domain", "server", "proxy", "address",
    "urls", "uris", "hosts", "hostnames", "endpoints", "domains", "servers", "proxies", "addresses",
)  # fmt: skip
# Request headers that hold no secret, in lower case. A proxy can take its key in a header of any name (x-bf-vk),
# so any other header's value is a secret, unless it is a few plain words: redacting "Platform" from an
# `X-Team: Platform` would take that word out of the whole record.
PLAIN_HEADERS = {"accept", "anthropic-beta", "anthropic-version", "content-type", "http-referer", "referer", "user-agent", "x-title"}
PLAIN_WORDS = re.compile(r"[A-Za-z]+(?:[ -][A-Za-z]+)*")
MAX_PLAIN_WORDS_LENGTH = 15
AFTER_A_SCHEME = re.compile(r"(?i:Bearer|Basic|Token) +(.+)")
AFTER_ANOTHER_SCHEME = re.compile(r"[A-Za-z][\w-]* +(.+)")  # ApiKey, or the first word of a team's name
# A character written as its number, in an address, JSON or a page, and the number's base (docker_model.however_written).
# Only as far as U+00FF, which a key never goes past: the others would double the time it takes to look through a long text.
WRITTEN_AS_A_NUMBER = (
    (re.compile(r"%([0-9A-Fa-f]{2})"), 16),
    (re.compile(r"\\u00([0-9A-Fa-f]{2})"), 16),
    (re.compile(r"&#0*([0-9]{2,3});"), 10),
    (re.compile(r"&#[xX]0*([0-9A-Fa-f]{2});"), 16),
)
WRITTEN_BY_NAME = re.compile(f"&(?:{'|'.join(ENTITIES.values())});", re.IGNORECASE)  # as a page does with a few
# Settings whose keys are ids (a model's, a variant's), which the secret-word rule doesn't judge: a provider or
# model called my-key keeps its settings. The provider ids at the top are treated the same way.
ID_KEYED_SETTINGS = ("models", "variants")
# And those of a whole Kilo config, with the settings whose names are tools, patterns or actions, so what they allow stays readable.
ID_KEYED_IN_A_CONFIG = (*ID_KEYED_SETTINGS, *AGENT_SECTIONS)
NEVER_SECRETS = ("permission", "permissions", "tools", "keybinds")
FRONTMATTER = re.compile(r"---\r?\n(.*?)\r?\n---", re.DOTALL)
FRONTMATTER_SETTING = re.compile(r"""^[ \t-]*["']?([\w-]+)["']?:[ \t]+(?:"([^"\n]+)"|'([^'\n]+)'|(\S.*))""", re.MULTILINE)
# The ends of a variable's name that mark its value as a secret, besides the words above.
SECRET_VARIABLE_ENDINGS = (*SEVERAL_SECRETS, "_pass", "_passwd", "_pwd", "_pat", "_creds")
LOOKS_LIKE_A_TOKEN = re.compile(r"(?=.*[0-9])(?=.*[A-Za-z])\S{20,}")
# Secrets that Whitney came across, which no variable or setting of the user's holds. In memory only: Inspect logs an
# agent's arguments, a task's metadata and the store.
_FOUND: set[str] = set()
# A URL's user, password and host, after a scheme that a proxy variable may leave out, up to its path.
URL_AUTHORITY = re.compile(r"(?:[A-Za-z][A-Za-z0-9+.-]*://)?([^/?#]*)")
URL_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")
OF_THE_HOSTS = re.compile(rf"{URL_SCHEME.pattern}|\{{(env|file):")  # an address, or a value Kilo reads from a variable or a file
# What comes before each part of an address's path, and of its query, where a key can have a `/` in it. A `name=` goes with it.
PATH_PARTS = re.compile(r"[/&;](?:[^/&;=]+=(?=[^/&;=]))?")
QUERY_PARTS = re.compile(r"[?#&;](?:[^?#&;=]+=(?=[^?#&;=]))?")
# A part that names a region, a date or a model (us-central1, 2024-10-21, gpt-4o-mini), as a project's files and a model's answers can too.
NAMES_SOMETHING = re.compile(r"(?=.{1,19}$)(?:\d+|(?:[A-Za-z]+\d?|\d+[a-z]?)(?:[._-](?:[A-Za-z]+\d?|\d+[a-z]?))+)")
VERSION = re.compile(r"v\d+(?:[a-z]+\d*)?")  # v1 or v1beta, where an address's path could have a key
BASIC = re.compile(r"(?i:Basic) +([A-Za-z0-9+/_-]+)=*")  # a header's value that is a user and password, in base64
# The variables in LOCAL_ENV_PASSTHROUGH that can hold a proxy's user and password.
PROXY_VARIABLES = tuple(name for name in LOCAL_ENV_PASSTHROUGH if name.lower() in ("http_proxy", "https_proxy", "all_proxy"))


@agent
def kilo(
    model: str,
    execution: str = "local",
    harness_permissions: dict | None = None,
    local_project_files: dict[str, str] | None = None,
    local_output_targets: dict[str, str] | None = None,
    auto: bool = False,
    timeout: int = 300,
    api_key_env: str | None = None,
    base_url: str | None = None,
    agent_name: str | None = None,
    command_name: str | None = None,
    capture_prompt: bool = False,
    thinking: bool = False,
    capture_texts: dict[str, str] | None = None,
) -> Agent:
    """Run `kilo run` once on the sample's prompt, in PROJECT_DIR.

    Args:
        model: the model under evaluation, as provider/model. Locally it's
            passed to `kilo run -m`. In Docker mode it's the Inspect model that
            answers through the bridge, and Kilo is told the matching name in
            a format the bridge serves (see bridge_kilo_model).
        execution: "local" uses the user's Kilo login and global provider
            settings; "docker" routes calls through Inspect's model bridge.
        harness_permissions: temporary permission overlay, so the agent can
            work headlessly. Project-level permission settings take precedence.
        local_project_files: optional files to materialize in a temporary host
            project, independent of the Inspect sandbox (for code-generation evals).
        local_output_targets: files to copy from that temporary host project into
            the active Inspect sandbox after Kilo finishes.
        auto: pass --auto, which approves every permission not explicitly
            denied, so `ask` behaves like `allow`.
        timeout: seconds before the Kilo run is killed.
        api_key_env: name of the environment variable (e.g.
            ANTHROPIC_API_KEY, from the shell or .env) holding the API key for
            model's provider. Unset, the global Kilo config supplies it
            locally, and Inspect's own choice in Docker. In Docker the task
            gives Inspect the model with the key (docker_model.answering_model);
            here it is for the models of the project's agents.
        base_url: overrides the provider's base URL, in the same way.
        agent_name: run with `--agent NAME`, so that agent is the primary
            agent. Kilo falls back to its default agent, exiting 0, if the
            name isn't a primary agent's (docs/spike-findings.md, "Case 4").
        command_name: run with `--command NAME`, the prompt being the
            command's arguments. Kilo exits 1 if there is no such command.
        capture_prompt: record what was sent to the model (whitney.capture):
            locally through the logging proxy, given to Kilo as the
            provider's baseURL, the proxy's origin alone; in Docker from
            Inspect's own log of the bridged calls.
        thinking: run with `--variant high --thinking` (capture.KILO_THINKING),
            so the model thinks and its text is in the stream.
        capture_texts: what to look for in the requests (capture.texts_to_find), redacted.

    Side effects: stores the exit code, JSON event stream and stderr under
    RUN_STORE_KEY, with the values of any keys the run was given redacted
    (in Docker mode, which gives it none, the host's: docker_secrets), and
    in Docker mode `harness_version`, the container's Kilo.
    Docker mode writes a temporary Kilo global config in the sandbox; local
    mode runs Kilo in a temporary HOME (see kilo_home) with a temporary
    KILO_CONFIG overlay (see local_config_overlay), only the environment
    variables in LOCAL_ENV_PASSTHROUGH plus those the overlay references,
    and git without the user's git config (whitney.git_env). With
    capture_prompt or thinking it also stores `sent` (capture only) and
    `thinking` (capture.run_entries); with neither, a run records only the
    fields above and starts no proxy.

    Raises:
        ValueError: in Docker mode, a model bridge_kilo_model can't map; or, with
            capture_prompt locally, a base_url, which capture sets, or a
            provider whose address capture_proxy.kilo_upstream doesn't know;
            or, locally, a base_url that the user's Kilo login would be sent
            to and that isn't Kilo's.
    """
    if capture_prompt and base_url and execution == "local":
        raise ValueError("base_url and capture_prompt can't be used together: capture sets the base URL, to its proxy")
    if base_url and execution == "local" and model.startswith("kilo/") and not api_key_env:
        _keep_the_login(base_url)
    kilo_cli_model = bridge_kilo_model(model) if execution == "docker" else model
    upstream = capture_proxy.kilo_upstream(model, global_provider_settings()) if capture_prompt and execution == "local" else ""
    # The `kilo run` options (_kilo_command's), passed on only when given, so a run without them calls the runners as it always did.
    options = {key: value for key, value in (("agent_name", agent_name), ("command_name", command_name), ("thinking", thinking)) if value}
    named = {"named": options} if options else {}
    told = f"kilo run {' '.join(capture.KILO_THINKING)}"
    watch = capture.watch_for(capture_prompt, thinking, capture_texts, told, model)

    async def execute(state: AgentState) -> AgentState:
        if execution == "docker":
            from whitney.evidence import _quietly  # here, since evidence.py imports this module

            answers: dict[str, Model | str] = {}  # what answers each name Kilo asks for, when it isn't --model
            added: dict[str, str | None] = {}  # what the bridge adds to the replies
            in_responses = kilo_models.asked_in_responses([model])
            async with sandbox_agent_bridge(
                state, model="inspect", model_resolver=answers.get,
                forward_generation_config=True, filter=asking_to_think,  # the thinking Kilo asks for, as in a local run
                response_filter=replies_to_kilo(added, in_responses),
            ) as bridge:  # fmt: skip
                sbox = sandbox()
                reached = {"baseURL": f"http://localhost:{bridge.port}/v1", "apiKey": "sk-none"}
                global_config: dict = {"provider": kilo_models.container_provider(model, reached)}
                if harness_permissions:
                    global_config["permission"] = harness_permissions
                await sbox.exec(["mkdir", "-p", f"{DOCKER_HOME}/.config/kilo"])
                with _quietly(sbox):  # out of Inspect's log: a list of names can miss a key among the user's provider settings
                    await sbox.write_file(f"{DOCKER_HOME}/.config/kilo/kilo.json", json.dumps(global_config))
                version = await harness_version(sbox, "kilo")
                env = {"HOME": DOCKER_HOME}
                models = kilo_models.public_list()
                answer = functools.partial(kilo_models.answer_too, answers, model, api_key_env, base_url)
                with _quietly(sbox):  # it prints those settings
                    containers_config = await _containers_config(sbox, env)
                own = kilo_models.own_models(containers_config, models, answer)
                in_responses |= kilo_models.asked_in_responses(own.names.values())
                if own.config:
                    providers = {}
                    for own_model in own.names.values():
                        providers |= kilo_models.container_provider(own_model, reached)
                    env["KILO_CONFIG_CONTENT"] = json.dumps({"provider": providers} | own.config)
                if models:
                    listed = kilo_models.container_list(models, [model, *own.names.values()])
                    await sbox.write_file(f"{DOCKER_HOME}/{kilo_models.CONTAINERS_COPY}", json.dumps(listed))
                start = len(transcript().events) if watch else 0
                # The log would have the settings from `env`. The run's own record has what Kilo printed.
                with _quietly(sbox) if own.config else contextlib.nullcontext():
                    run = await _run_kilo(sbox, state, kilo_cli_model, auto, env, timeout, **named)
                run["events"] = as_a_local_run_records(run["events"], added)
                run |= {"harness_version": version} if version else {}
                secrets = docker_secrets(os.environ, api_key_env) + other_secrets()
                if watch:
                    sent = capture.from_inspect_log(
                        list(transcript().events)[start:], transcript().attachments, watch.texts, lambda text: redact(text, secrets)
                    )
                    run |= capture.run_entries(watch, sent, run["events"], docker=True)
                # The run was given no secret, but the record goes into the eval log, so it is redacted as Claude Code's is.
                store().set(RUN_STORE_KEY, redact_run(run, secrets))
            return bridge.state

        if execution != "local":
            raise ValueError("execution must be 'local' or 'docker'")

        sbox = sandbox()
        global_provider = global_provider_settings()
        overlay = local_config_overlay(model, harness_permissions, api_key_env, base_url, global_provider=global_provider)
        if watch is None:
            run = await _run_with_overlay(sbox, state, model, auto, overlay, timeout, local_project_files, local_output_targets, **named)
        else:
            # The run's secrets, as _run_local_process and _run_with_overlay redact them, for the record this adds.
            secrets = [*referenced_env(overlay or {}).values(), *provider_secrets(overlay), *proxy_secrets(), *login_secrets(), *other_secrets()]
            with capture_proxy.proxied(watch, upstream, lambda text: redact(text, secrets)) as (origin, captured):
                if origin:  # the proxy's origin alone, so each path Kilo sends is the one it would send without it
                    overlay = local_config_overlay(model, harness_permissions, api_key_env, origin, global_provider=global_provider)
                run = await _run_with_overlay(sbox, state, model, auto, overlay, timeout, local_project_files, local_output_targets, **named)
            run |= capture.run_entries(watch, captured.record() if captured else None, run["events"], docker=False)
            run = redact_run(run, secrets + other_secrets())  # again, for a login that Kilo refreshed meanwhile
        store().set(RUN_STORE_KEY, run)
        append_final_message(state, run, model)
        return state

    return execute


def _keep_the_login(base_url: str) -> None:
    """Raise a ValueError if a run on the Kilo Gateway would send the user's Kilo login to `base_url`, another's address (credentials.check_login_goes_to_kilo).

    With a key for the gateway in the user's global Kilo config, that is what is sent.
    """
    if (global_provider_settings().get("kilo") or {}).get("options", {}).get("apiKey"):
        return
    try:
        check_login_goes_to_kilo(ENV_REFERENCE.sub(lambda name: os.environ.get(name[1], ""), base_url))
    except CredentialsError as e:
        raise ValueError(str(e)) from e


async def _containers_config(sbox: SandboxEnvironment, env: dict[str, str]) -> dict:
    """The config the container's Kilo makes of the project, or {} if it can't: its run then says why. As in the run, no plugin is loaded."""
    try:
        shown = await sbox.exec(["kilo", "debug", "config", "--pure"], cwd=PROJECT_DIR, env=env, timeout=CONFIG_TIMEOUT)
    except TimeoutError:
        return {}
    return kilo_models.parsed(shown.stdout.encode()) or {}


async def _run_with_overlay(
    sbox, state: AgentState, model: str, auto: bool, overlay: dict | None, timeout: int,
    local_project_files: dict[str, str] | None, local_output_targets: dict[str, str] | None,
    named: dict | None = None,
) -> dict:
    """A local run, with `overlay` written to a temporary KILO_CONFIG for the length of the run if there is one.

    The agent can read that file, so the run is also redacted of the literal
    secrets in it (provider_secrets), in the same pass as the run's other secrets.
    """
    passed = {"named": named} if named else {}
    if not overlay:
        return await _run_local(sbox, state, model, auto, None, timeout, local_project_files, local_output_targets, **passed)
    copied = provider_secrets(overlay)
    if copied:  # passed only when there are some, as `named` is, so a run without them calls the runners as before
        passed["secrets"] = copied
    # A folder of its own (0700, as TemporaryDirectory makes it), so the file isn't one of many tmp*.json in TMPDIR.
    # Kilo 7.8.27 reads KILO_CONFIG whatever the file's name; .json says what it holds.
    with tempfile.TemporaryDirectory(prefix="kilo-eval-config-") as folder:
        config = Path(folder) / "kilo.json"
        config.write_text(json.dumps(overlay), encoding="utf-8")
        env = {"KILO_CONFIG": str(config), **referenced_env(overlay)}
        return await _run_local(sbox, state, model, auto, env, timeout, local_project_files, local_output_targets, **passed)


def local_config_overlay(
    model: str,
    harness_permissions: dict | None,
    api_key_env: str | None = None,
    base_url: str | None = None,
    environ: Mapping[str, str] = os.environ,
    global_provider: dict | None = None,
) -> dict | None:
    """The temporary Kilo config (KILO_CONFIG) for a local run.

    The run's HOME is temporary, so this is the only config above the
    project's own; Kilo merges it below the project's kilo.jsonc, so the
    template under test still wins for every key it sets.

    Args:
        model: provider/model; its provider part gets the key and base URL.
        harness_permissions: permissions that let the agent work headlessly.
        api_key_env: name of the environment variable holding the provider's
            API key. The overlay holds a `{env:...}` reference, which Kilo
            resolves, so the key itself is never written to disk.
        base_url: optional base URL for the provider.
        environ: where api_key_env must be set.
        global_provider: the `provider` settings from the user's global Kilo
            config (see global_provider_settings). api_key_env and base_url
            override them for model's provider.

    Returns:
        The overlay, or None when there's nothing to add.

    Raises:
        ValueError: api_key_env names a variable that isn't set.
    """
    overlay: dict = {}
    if harness_permissions:
        overlay["permission"] = harness_permissions
    options: dict[str, str] = {}
    if api_key_env:
        if not environ.get(api_key_env):
            raise ValueError(f"{api_key_env} is not set; put it in .env or the environment, or drop --api-key-env")
        options["apiKey"] = f"{{env:{api_key_env}}}"
    if base_url:
        options["baseURL"] = base_url
    providers = {name: dict(settings) for name, settings in (global_provider or {}).items()}
    if options:
        provider = model.partition("/")[0]
        settings = providers.get(provider, {})
        providers[provider] = {**settings, "options": {**settings.get("options", {}), **options}}
    if providers:
        overlay["provider"] = providers
    return overlay or None


def global_provider_settings(environ: Mapping[str, str] = os.environ) -> dict:
    """The `provider` settings in the user's global Kilo config, or {} if there are none.

    Read from GLOBAL_CONFIG_FILES in $XDG_CONFIG_HOME/kilo (else ~/.config/kilo);
    a later file's settings for a provider replace an earlier file's.

    Raises:
        ValueError: a global config file isn't valid JSON with comments.
    """
    config_home = environ.get("XDG_CONFIG_HOME") or str(Path(environ.get("HOME", Path.home())) / ".config")
    providers: dict = {}
    for name in GLOBAL_CONFIG_FILES:
        path = Path(config_home) / "kilo" / name
        if not path.is_file():
            continue
        try:
            providers.update(parse_jsonc(path.read_text(encoding="utf-8")).get("provider") or {})
        except json.JSONDecodeError as e:
            raise ValueError(f"{path}: not valid JSON ({e})") from e
    return providers


def referenced_env(overlay: dict, environ: Mapping[str, str] = os.environ) -> dict[str, str]:
    """The set variables that `overlay` names as {env:NAME}, which Kilo resolves when it loads it."""
    names = ENV_REFERENCE.findall(json.dumps(overlay))
    return {name: environ[name] for name in names if environ.get(name)}


def given_variables(environ: Mapping[str, str] = os.environ) -> set[str]:
    """The variables that have a value in every local Kilo run, whatever its overlay names (referenced_env). The user's others aren't set there."""
    passed_on = {name: environ.get(name) for name in LOCAL_ENV_PASSTHROUGH} | version_manager_env(environ)
    return {*OWN_FOLDERS, *(name for name, value in passed_on.items() if value)}


def version_env(environ: Mapping[str, str] = os.environ) -> dict[str, str]:
    """The variables a harness is given when it's only asked its version: a run's own, with the user's folders.

    The rest of `environ` can hold the user's keys, and what a project's .env
    set, such as a variable that the harness would load code through.
    """
    return {name: environ[name] for name in (*LOCAL_ENV_PASSTHROUGH, *OWN_FOLDERS) if name in environ} | version_manager_env(environ)


@dataclass(frozen=True)
class KiloHome:
    """The HOME and XDG variables for a local run, and the login's secret values for redaction."""

    env: dict[str, str]
    secrets: list[str]


@contextlib.contextmanager
def kilo_home(environ: Mapping[str, str] = os.environ, inside: Path | None = None) -> Iterator[KiloHome]:
    """A temporary HOME for a local Kilo run, holding only a copy of the user's Kilo login and ~/.tool-versions.

    Kilo finds its global config, AGENTS.md, MCP servers and state through
    HOME and the XDG folders, so pointing them all here keeps the user's own
    setup out of the run and stops the run writing to it. The login's copy is
    0600 and removed on exit with the rest of the folder. A process the agent left
    running can keep the folder from being removed, but every file in it that
    can be deleted, the copy included, still is. The env also names the user's
    version manager folders, so their shims still work (whitney.version_managers).
    """
    # Kilo writes this path near the start of the prompt, so its name repeats (whitney.steady_folders).
    with SteadyFolder("kilo-eval-home-", inside=inside) as temporary_home:
        home = Path(temporary_home)
        secrets: list[str] = []
        login = kilo_auth_path(environ)
        if login.is_file():
            copy = home / ".local" / "share" / "kilo" / "auth.json"
            copy.parent.mkdir(parents=True)
            copy.touch(mode=0o600)
            copy.write_bytes(login.read_bytes())
            secrets = _string_values(login.read_text(encoding="utf-8", errors="replace"))
        copy_global_versions(home, environ)
        yield KiloHome(
            env={
                **version_manager_env(environ),
                "HOME": str(home),
                "XDG_CONFIG_HOME": str(home / ".config"),
                "XDG_DATA_HOME": str(home / ".local" / "share"),
                "XDG_STATE_HOME": str(home / ".local" / "state"),
                "XDG_CACHE_HOME": str(home / ".cache"),
            },
            secrets=secrets,
        )


def docker_secrets(environ: Mapping[str, str] = os.environ, api_key_env: str | None = None) -> list[str]:
    """The host's credentials a Docker Kilo run's record is redacted of.

    They are the keys in DOCKER_HOST_KEYS and api_key_env, those in
    CUSTOM_HEADERS and the user's global provider settings, with the login in
    a header (header_logins) of any name, the logins and keys in the
    addresses Inspect may call (address_secrets, telling_keys), and the Kilo login.

    The container is given none of them (Inspect's bridge answers it), so
    this should find nothing; the record goes into the eval log all the same.
    """
    settings = {"provider": global_provider_settings(environ)}
    names = [*DOCKER_HOST_KEYS, *filter(None, [api_key_env])]
    keys = [environ[name] for name in names if environ.get(name)]
    lines = [line.partition(":") for name in CUSTOM_HEADERS if name in environ for line in environ[name].splitlines()]
    headers = [value.strip() for header, _, value in lines if may_hold_key({header: value.strip()}) or basic_login(value)]
    config = [*referenced_env(settings, environ).values(), *provider_secrets(settings, environ)]
    in_paths = [key for address in _provider_addresses(settings["provider"], environ) for key in telling_keys(address)]
    logins = header_logins([*headers, *config])
    return [*keys, *headers, *config, *logins, *in_paths, *login_secrets(environ), *address_secrets(environ, settings["provider"])]


def _provider_addresses(providers: dict, environ: Mapping[str, str]) -> list[str]:
    """Where the global Kilo config says each provider is, with each {env:NAME} filled in. Any but the run's own may be set up wrongly."""
    each = [settings for settings in providers.values() if isinstance(settings, dict)]
    options = [settings["options"] for settings in each if isinstance(settings.get("options"), dict)]
    given = _strings([settings.get("api") for settings in each] + [option.get("baseURL") for option in options])
    return [ENV_REFERENCE.sub(lambda name: environ.get(name[1], ""), address) for address in given]


def login_secrets(environ: Mapping[str, str] = os.environ) -> list[str]:
    """The values in the user's Kilo login (kilo_auth_path), which a local run's copy of it holds; [] without one."""
    login = kilo_auth_path(environ)
    return _string_values(login.read_text(encoding="utf-8", errors="replace")) if login.is_file() else []


def _string_values(text: str) -> list[str]:
    """Every string in a JSON document (the tokens in a login file), or [] if it isn't JSON."""
    try:
        document = json.loads(text)
    except (ValueError, RecursionError):  # not JSON, or no JSON that Kilo would write
        return []
    found: list[str] = []
    pending = [document]
    while pending:
        value = pending.pop()
        if isinstance(value, str):
            found.append(value)
        elif isinstance(value, dict):
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
    return found


def provider_secrets(overlay: dict | None, environ: Mapping[str, str] = os.environ) -> list[str]:
    """The secret values in an overlay's `provider` settings, which may be copied from the user's global config.

    A literal `apiKey` there goes into the run's KILO_CONFIG, which the agent
    can read, so the run's output is redacted of it, as of a key from the
    environment. Every setting of every provider is read, at any depth (its
    `options`, `headers`, `api`, and each model's, with their `variants`):
    every string under a setting whose name marks a secret (_secret_name),
    such as `apiKey` or an `Authorization` header, but not a provider, model
    or variant id (ID_KEYED_SETTINGS), every other header's value that could
    be a key (_header_secrets), and the user and password in any URL
    (url_credentials). Other names and values are kept, since the report
    and the evidence read them: provider and model names and ids, URLs without
    a user, a header such as `Content-Type`, and a whole `{env:NAME}`
    reference, whose value referenced_env redacts. Text with a reference in
    it is given as Kilo fills it in too, and so is each file that any setting
    names as `{file:...}` (_from_files). A Basic login is given as its
    password as well, which a server can repeat on its own (header_logins).

    Args:
        overlay: from local_config_overlay, or None.

    Returns:
        The secret strings, in no particular order; [] for no provider settings.
    """
    texts = _filled_in(_secret_settings((overlay or {}).get("provider") or {}, True, ID_KEYED_SETTINGS), environ)
    texts += [secret for setting in _strings(overlay or {}) for secret in _from_files(setting, environ)]
    return texts + header_logins(texts)


def config_secrets(config: object, environ: Mapping[str, str] = os.environ) -> list[str]:
    """The secrets in a project's own Kilo config, found by their settings' names as provider_secrets finds the user's.

    The run gets the file as it is, and its agent reads it. A setting that
    says what an agent may do (NEVER_SECRETS) is evidence, so a secret in a
    permission's pattern isn't found, and nor are a few plain words. A
    `{file:...}` is read for a setting that holds a secret, not for a prompt.
    """
    found = _secret_settings(config, False, ID_KEYED_IN_A_CONFIG, NEVER_SECRETS)
    texts = _filled_in(found, environ) + [secret for setting in found for secret in _from_files(setting, environ)]
    return [text for text in texts if not plain_words(text)]


def project_secrets(files: Mapping[str, str], environ: Mapping[str, str] = os.environ) -> list[str]:
    """The secrets in a project's `files` (path -> text): those in its Kilo configs (config_secrets), and in the settings at the top of a Markdown file.

    The second are an agent's or a command's, one a line. A secret anywhere
    else, such as in the text of a rule, isn't found.
    """
    found: list[str] = []
    for path, text in files.items():
        if path in CONFIG_PATHS:
            found += config_secrets(parse_jsonc(text), environ)
        elif path.endswith(".md") and (settings := FRONTMATTER.match(text)):
            for name, double, single, plain in FRONTMATTER_SETTING.findall(settings[1]):
                found += config_secrets({name: double or single or re.split(r"\s#", plain)[0].strip()}, environ)
    return found


def _secret_settings(settings: object, keyed_by_id: bool, id_keyed: tuple[str, ...], never: tuple[str, ...] = ()) -> list[str]:
    """The strings in `settings` that are secrets, by the rules in provider_secrets, as they are written there.

    Args:
        keyed_by_id: whether the names in `settings` are ids (a provider's, model's or variant's) rather than setting names.
        id_keyed: the settings in it whose names are.
        never: the settings in it that hold no secret, whatever they are called.
    """
    found: list[str] = []
    pending: list[tuple[object, bool]] = [(settings, keyed_by_id)]
    while pending:
        value, keyed_by_id = pending.pop()
        if isinstance(value, dict):
            for name, item in value.items():
                if not keyed_by_id and name in never:
                    continue
                if not keyed_by_id and (_secret_name(str(name)) or str(name).lower().endswith(SEVERAL_SECRETS)):
                    found += _strings(item)
                else:
                    if not keyed_by_id and str(name).lower().endswith("headers") and isinstance(item, dict):
                        found += _header_secrets(item)
                    pending.append((item, not keyed_by_id and name in id_keyed))
        elif isinstance(value, list):
            pending.extend((item, False) for item in value)
        elif isinstance(value, str) and URL_SCHEME.match(value):
            found += url_credentials(value)
    return found


def _filled_in(found: list[str], environ: Mapping[str, str]) -> list[str]:
    """`found` less each that is a whole reference, and those with an {env:NAME} in them as Kilo fills it in too."""
    texts = [text for text in found if not (ENV_REFERENCE.fullmatch(text) or FILE_REFERENCE.fullmatch(text))]
    return texts + [ENV_REFERENCE.sub(lambda name: environ.get(name[1], ""), text) for text in texts if ENV_REFERENCE.search(text)]


def hide_from_records(secrets: Iterable[str]) -> None:
    """Have other_secrets return `secrets` too, for as long as this process runs."""
    _FOUND.update(secrets)


def other_secrets(environ: Mapping[str, str] = os.environ) -> list[str]:
    """What a record is redacted of besides the secrets the run was given: those hide_from_records was told of, and the user's own.

    An agent's shell can read the variables Whitney was started with from
    Whitney's process (`/proc/<pid>/environ`), whatever the harness is given.
    A variable is a secret by its name, as a setting is, unless its value is
    a few plain words or a path that is there; and so is the login in any
    address, and in a proxy variable, which may leave out the scheme. One whose name doesn't say so, such as a webhook's address,
    isn't found.
    """
    found = sorted(_FOUND) + proxy_secrets(environ)
    for name, value in environ.items():
        value = value.strip()  # one set from a file can end in its line break
        if URL_SCHEME.match(value):
            found += url_credentials(value)
        if _secret_name(name) or name.lower().endswith(SECRET_VARIABLE_ENDINGS):
            found += [] if plain_words(value.replace("_", " ")) or os.path.lexists(value) else [value]
    return found


def _refreshed_login(environ: Mapping[str, str]) -> list[str]:
    """The tokens in a run's own copy of the login, where Kilo writes new ones when it refreshes it; [] if there is none that can be read.

    Only what looks like a token, so an agent can't keep a command of its
    own out of the record by writing it there. Tokens that were replaced
    again, or whose file the agent then deleted, aren't found.
    """
    return [text for text in _string_values(_key_file(str(kilo_auth_path(environ)), environ)) if LOOKS_LIKE_A_TOKEN.fullmatch(text)]


def _from_files(setting: str, environ: Mapping[str, str]) -> list[str]:
    """The secrets that Kilo takes from files for `setting`: the text of each it names as {file:...}, and the setting with them filled in.

    An address is one only if it has a login in it (url_credentials), and a
    few plain words aren't. Kilo fills in {env:NAME} first, so a path can have
    one. A path is read as Kilo reads it in the global config: from that
    config's folder, with ~/ for the user's HOME. In a local run, where both
    folders are temporary, Kilo itself finds only a path from the root.
    """
    setting = ENV_REFERENCE.sub(lambda name: environ.get(name[1], ""), setting)
    texts = {reference: _key_file(reference[len("{file:"):-1], environ) for reference in FILE_REFERENCE.findall(setting)}
    if not any(texts.values()):
        return []
    whole = FILE_REFERENCE.sub(lambda reference: texts[reference[0]], setting)
    return [
        secret
        for text in (*texts.values(), whole)
        for secret in (url_credentials(text) if URL_SCHEME.match(text) else [text])
        if not plain_words(secret)
    ]


def _key_file(path: str, environ: Mapping[str, str]) -> str:
    """The text of the file at `path` as Kilo takes it, less a byte order mark and the space around it; "" if there is none that can be read."""
    home = Path(environ.get("HOME", Path.home()))
    folder = Path(environ.get("XDG_CONFIG_HOME") or home / ".config") / "kilo"
    file = home / path[2:] if path.startswith("~/") else folder / path
    try:
        if not file.is_file():  # nor is a pipe, which would never end
            return ""
        with file.open("rb") as opened:
            return opened.read(MAX_KEY_FILE_BYTES).decode("utf-8-sig", errors="replace").strip()
    except OSError:
        return ""


def _header_secrets(headers: dict) -> list[str]:
    """The values in `headers` that could be a key though the header's name doesn't say so: not in PLAIN_HEADERS, a few plain words or a URL."""
    return [
        text
        for name, value in headers.items()
        if name.lower() not in PLAIN_HEADERS and not _secret_name(name)
        for text in _strings(value)
        if not plain_words(text) and not URL_SCHEME.match(text)
    ]


def plain_words(text: str) -> bool:
    """Whether `text` is a few plain words, such as a team's name or the `not-needed` that stands in for a key, and so no secret."""
    return len(text) <= MAX_PLAIN_WORDS_LENGTH and PLAIN_WORDS.fullmatch(text) is not None


def may_hold_key(headers: dict) -> bool:
    """Whether one of `headers` could be a key, by its name or its value."""
    return any(_secret_name(name) for name in headers) or bool(_header_secrets(headers))


def _secret_name(name: str) -> bool:
    """Whether a setting called `name` holds a secret: its last word is in SECRET_OPTION_WORDS, or ends in one of SECRET_IN_A_NAME."""
    words = [word.lower() for word in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", name)]
    return bool(words) and (words[-1] in SECRET_OPTION_WORDS or words[-1].endswith(SECRET_IN_A_NAME))


def _strings(value: object) -> list[str]:
    """Every string in `value`, a JSON value."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in _strings(item)]
    if isinstance(value, list):
        return [text for item in value for text in _strings(item)]
    return []


def url_credentials(url: str) -> list[str]:
    """The pieces of `url` that hide its `user:pass@` part: that part, the part with its host, and the whole URL; and the keys after its path (_query_keys).

    A password alone can be shorter than MIN_SECRET_LENGTH, which redact
    skips; these longer pieces hide it wherever it is printed with its user,
    as a URL, an error or an `env` line shows it. The URL is read with a
    pattern, not a parser, so a malformed one (`http://[::1`) raises nothing
    and its user is still found. Up to the last `@` before the first `/`,
    `?` or `#`: an unencoded `@` in a password is covered, but an unencoded
    `/`, `?` or `#` cuts it short. From these pieces redact makes the login
    as programs print it without the URL (_login_forms).
    """
    url = url.strip()
    authority = URL_AUTHORITY.match(url).group(1)
    userinfo = authority.rpartition("@")[0]
    return (list(dict.fromkeys([f"{userinfo}@", authority, url])) if userinfo else []) + _query_keys(url)


def _query_keys(url: str) -> list[str]:
    """The value of each parameter in the query or fragment of `url` whose name marks a secret, such as `api_key`, as written and decoded.

    Not a few plain words, or a whole {env:NAME}. A key in the path can't be told from the rest of it, and isn't found.
    """
    parameters = [parameter.partition("=") for parameter in re.split("[?#&;]", url)[1:]]
    return [
        text
        for name, _, value in parameters
        if _secret_name(unquote(name)) or f"_{name}".lower().endswith(SECRET_VARIABLE_ENDINGS)
        for text in dict.fromkeys([value, unquote(value)])
        if text and not plain_words(text) and not ENV_REFERENCE.fullmatch(text)
    ]


def may_hold_key_or_login(url: str) -> bool:
    """Whether `url` has a login in it (may_hold_login) or a key after its path, and so can't be logged."""
    return may_hold_login(url) or bool(_query_keys(url))


def may_hold_login(url: str) -> bool:
    """Whether `url` has a `user:pass@` part, or one that an unencoded `/`, `?` or `#` in the password cuts short."""
    authority = URL_AUTHORITY.match(url).group(1)
    return "@" in authority or ("@" in url and re.search(r":(?!\d*$)[^:\]]*$", authority) is not None)


def sent_login(url: str) -> list[str]:
    """What gives away the login in `url`, wherever a server repeats what it was sent; [] without one.

    That is the password, as written there and percent-decoded, as it's sent,
    and the base64 of `user:password` that a Basic Authorization header holds.
    A user with no password is a token, so it counts as one.

    Also [] for a login that can't be told from the rest of a reply, which
    may_hold_login still knows of: a password shorter than MIN_SECRET_LENGTH,
    of a few plain words, or with a character that isn't printable ASCII,
    which a reply has more ways to write; or a login that an unencoded `/`,
    `?` or `#` cuts short.
    """
    user, password = _login(url)
    given_away = login_pieces(unquote(user), unquote(password))
    return list(dict.fromkeys([password or user, *given_away])) if given_away else []


def _login(url: str) -> tuple[str, str]:
    """The user and password in `url`, as written there; each is empty if it has none."""
    user, _, password = URL_AUTHORITY.match(url).group(1).rpartition("@")[0].partition(":")
    return user, password


def login_pieces(user: str, password: str) -> list[str]:
    """What sent_login gives for a login already decoded: the password, and the base64 of both; [] for one it can't tell from the rest of a reply."""
    secret = password or user
    if len(secret) < MIN_SECRET_LENGTH or plain_words(secret) or not (secret.isascii() and secret.isprintable()):
        return []
    return [secret, _basic(user, password)]


def _basic(user: str, password: str) -> str:
    """What a Basic Authorization header holds of a login."""
    return base64.b64encode(os.fsencode(f"{user}:{password}")).decode()


def basic_login(value: str) -> tuple[str, str] | None:
    """The user and password in a header's `value` that is a Basic login, which any server it reaches can read, or None."""
    found = BASIC.fullmatch(value.strip())
    try:
        user, colon, password = base64.urlsafe_b64decode(found[1] + "==").decode("latin-1").partition(":") if found else ("", "", "")
    except ValueError:  # it isn't base64
        return None
    return (user, password) if colon else None


def header_logins(values: Iterable[str]) -> list[str]:
    """What gives away the login in each of `values`, those of headers, that is a Basic one, as login_pieces gives it."""
    return [piece for login in map(basic_login, values) if login for piece in login_pieces(*login)]


def address_keys(url: str) -> list[str]:
    """Each part of `url`'s path or query that could be a key, as written there and as a server decodes it; [] without one.

    That is any part but a version, such as `v1`, and a few plain words. One
    shorter than MIN_SECRET_LENGTH is given too, and kept out of the log's
    record of the address, but it can't be told from the rest of a reply.
    """
    url = url.strip()
    after = url[URL_AUTHORITY.match(url).end():]
    path = re.match(r"[^?#]*", after)[0]
    parts = PATH_PARTS.split(path) + QUERY_PARTS.split(after.removeprefix(path))
    parts = [part for part in parts if part and not (VERSION.fullmatch(part) or plain_words(part))]
    return list(dict.fromkeys(text for part in parts for text in (part, unquote(part), unquote_plus(part))))


def may_hold_secret(url: str) -> bool:
    """Whether `url` could have a login, or a key in its path or query, and so isn't written out. Any query counts."""
    return "@" in url or "?" in url or bool(address_keys(url))


def telling_keys(url: str) -> list[str]:
    """The address_keys of `url` less any that only names something (NAMES_SOMETHING): what an answer and a run's record are redacted of."""
    return [key for key in address_keys(url) if not NAMES_SOMETHING.fullmatch(key)]


def address_secrets(environ: Mapping[str, str] = os.environ, providers: Iterable[str] = ()) -> list[str]:
    """What gives away the login (address_logins) or a key in each address that a variable has Inspect call in Docker mode.

    Such a variable is that of a provider Inspect knows, or of one of
    `providers`, those in the global Kilo config. A project can have others
    that end in _BASE_URL, and its own name can be in them.
    """
    names = dict.fromkeys(address_variable(provider, environ) for provider in (*providers, *KEY_VARIABLES))
    return address_logins(environ) + [key for name in names if name for key in telling_keys(environ[name])]


def address_logins(environ: Mapping[str, str] = os.environ) -> list[str]:
    """The login in each address that Inspect may call in Docker mode, or call through, as sent_login gives it.

    They are in the variables that send its calls to another address than the
    provider's own (docker_model.address_variable), and in PROXY_VARIABLES.
    A password that sent_login gives nothing for stops a run on such an
    address, but not one that goes through a proxy, as most are asked only to
    connect. There it's hidden with its user, as proxy_secrets does locally.
    """
    found = [piece for name, address in environ.items() if name.endswith("_BASE_URL") for piece in sent_login(address)]
    for proxy in [environ[name] for name in PROXY_VARIABLES if name in environ]:
        user, password = map(unquote, _login(proxy))
        found += sent_login(proxy) or ([f"{user}:{password}", _basic(user, password)] if password else [])
    return found


def without_secrets(value: object, keyed_by_id: bool = False) -> object:
    """Provider settings less all that a container shouldn't have: each secret (as provider_secrets finds them), header and
    address, and anything that Kilo would fill in from the host's environment or files. `keyed_by_id` is as there."""
    if isinstance(value, list):
        return [without_secrets(item) for item in value if not _of_the_hosts(item)]
    if not isinstance(value, dict):
        return value
    return {
        name: without_secrets(item, not keyed_by_id and name in ID_KEYED_SETTINGS)
        for name, item in value.items()
        if keyed_by_id or not _kept_from_a_container(name, item)
    }


def _kept_from_a_container(name: str, item: object) -> bool:
    if isinstance(item, bool):  # setCacheKey
        return False
    if isinstance(item, (int, float)):  # maxTokens, which counts
        return _secret_name(name)
    return _secret_name(name) or name.lower().endswith(NOT_FOR_A_CONTAINER) or kilo_models.names_a_login(name) or _of_the_hosts(item)


def _of_the_hosts(value: object) -> bool:
    return isinstance(value, str) and OF_THE_HOSTS.search(value) is not None


def proxy_secrets(environ: Mapping[str, str] = os.environ) -> list[str]:
    """The credentials in the proxy variables (PROXY_VARIABLES) a local run passes Kilo, which the agent's shell can print.

    Each value's url_credentials; a proxy variable may leave out the scheme.
    """
    return [piece for name in PROXY_VARIABLES if name in environ for piece in url_credentials(environ[name])]


# A colour code or another control sequence that report_text.printable takes out (ANSI there), as written or JSON-escaped,
# in a text that is itself JSON or not: one backslash, two, or up to four for JSON in JSON in JSON.
COLOUR = re.compile(
    r"(?:(?:\x1b|(?<!\\)\\{1,4}u001[bB])\[|\x9b|(?<!\\)\\{1,4}u009[bB])[0-?]*[ -/]*[@-~]|(?:\x1b|(?<!\\)\\{1,4}u001[bB])[()][0-9A-Z]"
)


def redact(text: str, secrets: Iterable[str]) -> str:
    """`text` with each secret of at least MIN_SECRET_LENGTH characters replaced by REDACTED, however it is written there.

    An event is JSON text, so a line break, quote or backslash in a secret is
    escaped in it: once, or twice where the tool printed a JSON file. A
    program can also write any character of one as an address, JSON or a page
    does (%2B, \\u002b, &#43;). Each long line of a secret of several is
    replaced on its own too, since a tool such as `cat -n` or `sort` prints
    the lines apart. So is what follows a scheme such as `Bearer`, which an
    error can quote without it, and the login in a URL as a request sends it
    (_login_forms).

    A secret that the agent itself put in another form, such as `base64` of a
    key, encoded twice, reversed or in two pieces, isn't found.

    The report takes colour codes out of what it quotes, which would join up
    a secret with one in it. So a text that holds such a secret loses its
    codes here, and the secret is found before anything quotes or cuts it.
    """
    text = _replaced(text, secrets)
    without_colours = COLOUR.sub("", text)
    redacted = _replaced(without_colours, secrets) if without_colours != text else text
    return text if redacted == without_colours else redacted


def _replaced(text: str, secrets: Iterable[str]) -> str:
    """`text` with each secret, however it is written there, replaced by REDACTED."""
    decoded = _decoded(text)  # only to look in: finding every spelling in `text` itself takes far longer
    for secret, looks_like, escaped in _to_hide(tuple(secrets)):
        if looks_like in decoded and decoded.count(looks_like) > text.count(secret):  # more of them than are written as they are
            text = re.sub(rf"(?<!\\)\\*{however_written(secret)}", REDACTED, text)  # with all the backslashes before it, or one left could spoil the JSON
        for form in escaped:
            text = text.replace(form, REDACTED)
    return text


@functools.lru_cache
def _to_hide(secrets: tuple[str, ...]) -> list[tuple[str, str, list[str]]]:
    """What redact looks for, the longest first: each text to hide, how _decoded gives it, and it JSON-escaped twice, once and not at all."""
    # A variable can end in the line break of the file it was set from. Without that, a few plain words are no secret.
    secrets += tuple(bare for secret in secrets if not plain_words(bare := secret.strip()))
    secrets += tuple(form for secret in secrets for form in _login_forms(secret))
    texts = {part for secret in secrets for part in (secret, _after_a_scheme(secret)) if len(part) >= MIN_SECRET_LENGTH}
    texts |= {line.strip() for text in texts for line in text.splitlines() if len(line.strip()) >= MIN_SECRET_LINE}
    return [
        (text, _decoded(text), list(dict.fromkeys([_json_escaped(_json_escaped(text)), _json_escaped(text), text])))
        for text in sorted(texts, key=len, reverse=True)
    ]


def _after_a_scheme(secret: str) -> str:
    """What follows a scheme in `secret`, such as the key in `Bearer <key>` or `ApiKey <key>`; "" if nothing does that could be a key."""
    if match := AFTER_A_SCHEME.fullmatch(secret):
        return "" if plain_words(match[1]) else match[1]
    match = AFTER_ANOTHER_SCHEME.fullmatch(secret)
    return "" if match is None or plain_words(match[1]) or ORDINARY.fullmatch(match[1]) else match[1]


def _login_forms(secret: str) -> list[str]:
    """If `secret` is the `user:pass@` that url_credentials takes from a URL: that login as programs print it on its own. Else [].

    That is the `Basic` header a request sends it in, which `curl -v` prints
    for a proxy, the user and password as they are and percent-decoded, and
    the password alone, or the token that stands in the place of a user,
    unless it is a few plain words. redact skips what is too short.
    """
    if not secret.endswith("@"):
        return []
    forms = []
    for login in dict.fromkeys([secret[:-1], unquote(secret[:-1])]):
        user, colon, password = login.partition(":")
        forms += [f"Basic {_basic(user, password)}", *(alone for alone in (login, password if colon else user) if not plain_words(alone))]
    return forms


def _decoded(text: str) -> str:
    """`text` with each character written as %2B, \\u002b, &#43;, &#x2B; or &amp; as itself, and without its backslashes."""
    for pattern, base in WRITTEN_AS_A_NUMBER:
        text = pattern.sub(lambda number: chr(int(number[1], base)), text)
    return WRITTEN_BY_NAME.sub(lambda name: html.unescape(name[0].lower()), text).replace("\\", "")


def _json_escaped(text: str) -> str:
    """`text` as it stands between the quotes of a JSON string."""
    return json.dumps(text, ensure_ascii=False)[1:-1]


# A run's record as it was before redact_run took the secrets out, for the scorer to judge: the dict that whitney.tasks
# set for the sample. In memory only: what is stored, quoted or logged is the redacted text.
AS_IT_RAN: ContextVar[dict | None] = ContextVar("as_it_ran", default=None)


def redact_run(run: dict, secrets: list[str]) -> dict:
    """A copy of `run` with the secrets redacted from its entries (redact_entries), since it goes into the eval log.

    If that takes what the run cost out of its events, which a project's own
    text could do, the copy says it in an entry of its own, `cost`
    (costs.run_cost_record). AS_IT_RAN keeps the run as it was. Redacted a
    second time, as a captured local Kilo run is, it only adds the entries
    that weren't there the first, and the run keeps its `cost`.
    """
    from whitney.costs import run_cost_record

    if (kept := AS_IT_RAN.get()) is not None:
        kept.update({**run, **kept})
    redacted = redact_entries(run, secrets)
    cost = run.get("cost") or run_cost_record(run)
    return redacted if cost == run_cost_record({"events": redacted.get("events")}) else {**redacted, "cost": cost}


def redact_entries(record: dict, secrets: list[str]) -> dict:
    """A copy of `record` with the secrets redacted from every string in its entries, names included.

    Every entry, not only events and stderr: a captured request (`sent`)
    can hold a key in a field of its own, such as a tool result the agent's
    shell printed it into (docs/spike-findings.md, "Phase 5 Task 31"). The
    entries' own names are Whitney's and stay: one whose name was gone, such
    as ended_early, would count as not there.
    """
    return {name: _redacted(value, secrets) for name, value in record.items()}


def _redacted(value, secrets: list[str]):
    """`value`, a JSON-like value, with `secrets` redacted from each string in it; other values are kept."""
    if isinstance(value, str):
        return redact(value, secrets)
    if isinstance(value, dict):
        return {_redacted(name, secrets): _redacted(item, secrets) for name, item in value.items()}
    if isinstance(value, list):
        return [_redacted(item, secrets) for item in value]
    return value


async def _run_kilo(
    sbox, state: AgentState, model: str, auto: bool, env: dict | None, timeout: int, named: dict[str, str] | None = None
) -> dict:
    cwd = (await sbox.exec(["pwd"], cwd=PROJECT_DIR)).stdout.strip()
    store().set(RUN_STORE_KEY, STARTED)  # only now: a run that breaks before Kilo starts has spent nothing
    return await run_harness(sbox, _kilo_command(state, model, auto, **(named or {})), PROJECT_DIR, {**(env or {}), "PWD": cwd}, timeout)


async def sandbox_project(sbox) -> Path:
    """The sample's project folder on this machine, given a path that repeats from run to run (whitney.steady_folders)."""
    settle(sbox)
    return Path((await sbox.exec(["pwd"], cwd=PROJECT_DIR)).stdout.strip())


async def _run_local(
    sbox, state: AgentState, model: str, auto: bool, env: dict | None, timeout: int,
    local_project_files: dict[str, str] | None, local_output_targets: dict[str, str] | None = None,
    named: dict[str, str] | None = None, secrets: list[str] | None = None,
) -> dict:
    passed = {"named": named} if named else {}
    if secrets:
        passed["secrets"] = secrets
    if local_project_files is None:
        project_dir = await sandbox_project(sbox)
        return await _run_local_process(project_dir, state, model, auto, env, timeout, **passed)

    with staged_project(local_project_files) as project_dir:
        run = await _run_local_process(project_dir, state, model, auto, env, timeout, **passed)
        if local_output_targets:
            hidden = _every_secret(env, secrets)
            run["copied_outputs"], run["missing_outputs"] = await copy_outputs(sbox, project_dir, local_output_targets, hidden)
        return run


async def _run_local_process(
    project_dir: Path, state: AgentState, model: str, auto: bool, env: dict | None, timeout: int,
    named: dict[str, str] | None = None, secrets: list[str] | None = None,
) -> dict:
    """Run Kilo on the host in `project_dir`, in a temporary HOME, and return its record redacted of the run's secrets.

    Args:
        secrets: more values to redact, such as the literal ones in the
            overlay (provider_secrets), so every secret goes in one
            longest-first pass and none is left half-redacted.
    """
    check_no_inherited_instructions(project_dir)
    run_env = env or {}
    with kilo_home(inside=project_dir.parent) as home:
        process_env = {
            **{name: os.environ[name] for name in LOCAL_ENV_PASSTHROUGH if name in os.environ},
            **run_env,
            **home.env,
            **isolated_git_env(project_dir),
            "PWD": str(project_dir),
            "TMPDIR": own_temp(project_dir),
            "KILO_CONFIG_CONTENT": NO_PROJECT_TOOLS,
            **STAYS_HERE,
        }
        folder = project_dir if module_source(project_dir) else None  # given only to a Kilo that starts elsewhere
        command = _kilo_command(state, model, auto, **(named or {}), folder=folder)
        run = await run_process(command, Path("/") if folder else project_dir, process_env, timeout, "kilo run")
        hide_from_records([*home.secrets, *_refreshed_login(home.env)])
    check_nothing_was_planted(project_dir)
    return redact_run(run, _every_secret(env, secrets))


def _every_secret(env: dict | None, secrets: list[str] | None) -> list[str]:
    """What a local run's record and the files copied from it are redacted of: the variables in `env`, the proxy's login, `secrets` and other_secrets."""
    return [value for name, value in (env or {}).items() if name != "KILO_CONFIG"] + proxy_secrets() + (secrets or []) + other_secrets()


def module_source(project_dir: Path) -> Path | None:
    """The first of MODULE_SOURCES that Kilo, started in `project_dir`, would find there or above, which anyone may have written.

    One that another user of the machine adds after this look is missed, as
    check_nothing_was_planted says of instructions.
    """
    real = project_dir.resolve()  # as Kilo's runtime sees it, when TMPDIR is a link
    return next((path for folder in (real, *real.parents) for name in MODULE_SOURCES if (path := folder / name).exists()), None)


def check_nothing_was_planted(project_dir: Path, **claude_codes: bool) -> None:
    """check_no_inherited_instructions again, once the harness has ended: on a shared machine another user can add a file after the first look.

    One that was added and removed again meanwhile isn't found, so on such a
    machine TMPDIR should be a folder whose parents only you can write to.

    Args:
        claude_codes: for a Claude Code run, that check's claude_code, and is_a_repository as it was when the run
            began, whatever the agent has made of the project's .git since.

    Raises:
        RuntimeError: as check_no_inherited_instructions. The run isn't scored.
    """
    try:
        check_no_inherited_instructions(project_dir, **claude_codes)
    except RuntimeError as error:
        raise RuntimeError(
            f"{error} It wasn't there when the run began, so the agent, or someone else who can write to that folder, put it there meanwhile. "
            "Whitney doesn't score a run that may have read it: run it again."
        ) from error


def check_no_inherited_instructions(project_dir: Path, *, claude_code: bool = False, is_a_repository: bool | None = None) -> None:
    """Refuse to run if a folder above `project_dir` holds a file the harness would read.

    Workspaces live in the temporary folder, which anyone can write to on a
    shared runner; a planted CLAUDE.md, .claude/CLAUDE.md or AGENTS.md there
    would add instructions the eval never declared. The names checked are
    INHERITED_INSTRUCTION_NAMES, each looked for in every parent folder. A
    skill folder (KILO_SKILL_DIRS) counts only when that folder or one above
    it holds a .git: Kilo reads them only up to a git worktree root.

    Args:
        claude_code: True for a Claude Code run, which also reads
            CLAUDE_CODE_ASSET_DIRS from every folder above a project that
            holds no .git of its own; they are then looked for too.
        is_a_repository: whether it does; None looks.

    Raises:
        RuntimeError: names the first such file found, or the first name
            that can't be checked (on Python 3.11 and 3.12, a path inside a
            folder the user can't read), so the run never starts unchecked.
    """
    project_dir = Path(project_dir).resolve()
    if claude_code and is_a_repository is None:
        is_a_repository = (project_dir / ".git").exists()
    claude_codes = CLAUDE_CODE_ASSET_DIRS if claude_code and not is_a_repository else ()
    for folder in project_dir.parents:
        # Kilo reads skill folders only up to a git worktree root, so without one here they aren't looked for.
        names = [name for name in INHERITED_INSTRUCTION_NAMES if name not in KILO_SKILL_DIRS or _in_a_repository(folder)]
        names = list(dict.fromkeys([*names, *claude_codes]))
        for name in names:
            path = folder / name
            try:
                found = path.exists()
            except OSError as error:
                raise RuntimeError(
                    f"can't check {path}, which the harness would read if it were there ({error.strerror or error}). "
                    "Set TMPDIR to a folder you can read, with none of these files above it."
                ) from error
            if found:
                advice = (
                    f"Set TMPDIR to a folder with none above it, or remove {USERS_OWN[name]}."
                    if name in USERS_OWN
                    else "Remove it, or set TMPDIR to a folder with none above it."
                )
                raise RuntimeError(
                    f"{path} is above the project, where the harness would read it as instructions or "
                    f"config the eval never declared. {advice}"
                )


def _in_a_repository(folder: Path) -> bool:
    """True if `folder`, or a folder above it, holds a .git; one that can't be checked counts, so the run is refused."""
    for candidate in (folder, *folder.parents):
        try:
            if (candidate / ".git").exists():
                return True
        except OSError:
            return True
    return False


@contextlib.contextmanager
def staged_project(files: dict[str, str]) -> Iterator[Path]:
    """A temporary host folder, PROJECT_DIR, holding `files`; removed on exit.

    Raises:
        ValueError: a path is absolute or climbs out with "..".
    """
    with SteadyFolder("kilo-eval-") as temporary_dir:
        project_dir = Path(temporary_dir) / PROJECT_DIR
        project_dir.mkdir(parents=True)
        for relative, content in files.items():
            path = Path(relative)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError(f"local project file path must be relative: {relative!r}")
            destination = project_dir / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(content, encoding="utf-8")
        yield project_dir


async def copy_outputs(sbox, project_dir: Path, targets: dict[str, str], secrets: Iterable[str] = ()) -> tuple[list[str], list[str]]:
    """Copy each project-relative file in `targets` to its absolute sandbox path, less `secrets`, since Inspect logs what is written there.

    Returns:
        (sandbox paths written, source files that weren't there). Every
        mapping is checked, even after a missing one. A symlink counts as
        missing: copying it would put whatever host file it points to in
        the sandbox.

    Raises:
        ValueError: a source isn't relative to the project or a target isn't absolute.
    """
    copied, missing = [], []
    for source_relative, sandbox_path in targets.items():
        source, target = Path(source_relative), Path(sandbox_path)
        if source.is_absolute() or ".." in source.parts or not target.is_absolute():
            raise ValueError("local output mapping must use a relative source and absolute sandbox target")
        source_path = project_dir / source
        if source_path.is_symlink() or not source_path.is_file():
            missing.append(source_relative)
            continue
        # Any byte that isn't UTF-8 is replaced: an error about it would quote the whole file, before it's redacted.
        await sbox.write_file(sandbox_path, redact(source_path.read_text(encoding="utf-8", errors="replace"), secrets))
        copied.append(sandbox_path)
    return copied, missing


async def run_process(
    command: list[str], cwd: Path, env: dict[str, str] | None, timeout: int, name: str, stdin: int | None = None
) -> dict:
    """Run `command` on the host and return {exit_code, events (stdout), stderr}; 124 on timeout.

    `cwd` is a project that isn't trusted to choose what runs, so its files
    and the PATH entries that would point into it have no say in which
    program `command` names (whitney.version_managers.program).

    Args:
        name: how the timeout message names the command.
        env: the subprocess's variables; None inherits the caller's.
        stdin: passed to the subprocess; None inherits the caller's.

    Raises:
        OSError: there is no such program, or it can't be started.
    """
    env = {**(os.environ if env is None else env)}
    env["PATH"] = absolute_path(env)
    command = [*program(command[0], {**os.environ, "PATH": env["PATH"]}), *command[1:]]
    # Not asyncio's create_subprocess_exec. That gives us the process only once its output is connected, when it may
    # have started a tool already, and a cancel before then kills the agent alone and leaves the tool (issue #222).
    with contextlib.ExitStack() as starting:
        starting.enter_context(ctrl_c_held())  # until the agent is one that what is pressed can stop
        process = subprocess.Popen(
            command,
            cwd=cwd,
            env=env,
            stdin=stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,  # its own process group, so a timeout can stop the tools it started too
        )
        # Pressed again and again, Ctrl-C can end Whitney before it has stopped every agent (issue #243). One that
        # lands as a last resort begins, before that one can hold it, ends it there, so there are two.
        last_resort = functools.partial(_kill_with_its_commands, process)
        for _ in range(2):
            atexit.register(last_resort)
        # They are taken back only when there is nothing left for them to do, so never in a `finally`:
        # Ctrl-C can cut short what comes before.
        with process:
            try:
                starting.close()  # what was pressed while it started takes effect here
                stdout, stderr = await asyncio.wait_for(_output(process), timeout=timeout)
            except TimeoutError:
                _kill_with_its_commands(process)
                atexit.unregister(last_resort)
                return {"exit_code": 124, "events": "", "stderr": f"{name} timed out after {timeout}s"}
            except BaseException:
                # Cancelled: Ctrl-C, an Inspect time limit, or another sample's error.
                # The agent is in its own session, so Ctrl-C never reaches it; left
                # alone it would keep running tools and calling the model.
                _kill_with_its_commands(process)
                atexit.unregister(last_resort)
                raise
    # A tool the agent started can outlive it, such as a build still writing
    # into the run's temporary HOME, which then can't be removed (issue #125).
    _kill_process_group(process.pid)
    atexit.unregister(last_resort)
    return {
        "exit_code": process.returncode,
        "events": stdout.decode(errors="replace"),
        "stderr": stderr.decode(errors="replace"),
    }


async def _output(process: subprocess.Popen) -> tuple[bytes, bytes]:
    """All that `process` writes to stdout and stderr, once it has ended and nothing it started holds either open."""

    async def read(pipe) -> bytes:
        reader = asyncio.StreamReader()
        connect = asyncio.get_running_loop().connect_read_pipe
        transport, _ = await connect(lambda: asyncio.StreamReaderProtocol(reader), pipe)
        with contextlib.closing(transport):
            return await reader.read()

    stdout, stderr = await asyncio.gather(read(process.stdout), read(process.stderr))
    while process.poll() is None:  # not process.wait in a thread: asyncio has few, and other runs may need them
        await asyncio.sleep(0.01)
    return stdout, stderr


def _kill_with_its_commands(process: subprocess.Popen) -> None:
    """Kill a harness, and every command below it, whichever process group each is in.

    Claude Code runs each shell command in a session of its own. Once the
    harness has gone nothing says which commands were its own, so they are
    looked up first. One that outlived the command it was started from, such
    as a server left in the background, can't be found.
    """
    with ctrl_c_held():  # pressed again, it would leave them running, or stopped and never killed
        groups = [process.pid]
        try:
            if process.poll() is None:  # once it has ended, its pid may be another program's
                _kill_process_group(process.pid, signal.SIGSTOP)  # so that it starts no more meanwhile
                groups += _groups_below(process.pid)
        finally:
            for group in groups:
                _kill_process_group(group)


def _groups_below(pid: int) -> set[int]:
    """The process groups of the processes that `pid` started, that those started, and so on; none if `ps` can't be run, or doesn't answer.

    Every group it returns is killed, so it only ever goes down from `pid`, and leaves out Whitney's own.
    """
    look = ["ps", "-axo", "pid=,ppid=,pgid="]
    try:  # in a session of its own, where Ctrl-C in the terminal doesn't end it, and with a limit, since Ctrl-C waits
        listed = subprocess.run(look, capture_output=True, start_new_session=True, check=True, timeout=PS_TIMEOUT).stdout
    except (OSError, subprocess.SubprocessError):  # half a list could name the wrong group
        return set()
    children: dict[int, list[tuple[int, int]]] = {}
    for line in listed.splitlines():
        child, parent, group = map(int, line.split())
        children.setdefault(parent, []).append((child, group))
    groups, pending = set(), [pid]
    while pending:
        for child, group in children.pop(pending.pop(), []):
            pending.append(child)
            groups.add(group)
    return groups - {os.getpgrp()}


def _kill_process_group(pid: int, number: int | None = None) -> None:
    # The group may exit between the timeout or cancel and the kill. Until it is collected, macOS says PermissionError.
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, number or signal.SIGKILL)  # not a default above: Windows has no SIGKILL, and imports this


def _kilo_command(
    state: AgentState, model: str, auto: bool, agent_name: str | None = None, command_name: str | None = None,
    thinking: bool = False, folder: Path | None = None,
) -> list[str]:
    """The `kilo run` command for the state's last message, for a Kilo that works in `folder` if it's started elsewhere.

    `--agent NAME` and `--command NAME` go before the `--`, in the form plan
    Task 16 captured (docs/spike-findings.md, "Case 4"), and so does
    `--variant high --thinking` with `thinking` (docs/spike-findings.md, "Phase 5 Task 31").
    """
    command = ["kilo", "run", "--pure", "--format", "json", "-m", model]
    if auto:
        command.append("--auto")
    if agent_name:
        command += ["--agent", agent_name]
    if command_name:
        command += ["--command", command_name]
    if thinking:
        command += capture.KILO_THINKING
    if folder:
        command += ["--dir", str(folder)]
    # "--" ends the options: without it, a prompt such as "--version" is read as one.
    return [*command, "--", state.messages[-1].text]


def append_final_message(state: AgentState, run: dict, model: str) -> None:
    """End a local run's transcript on the agent's final reply, the one the reply checks judge, or on a note that it has none.

    Both targets use it. The note is a user message: as an assistant message it
    would be the run's answer, which IFEvalCode's scorer grades, and Inspect's
    viewer moves system messages to the top.

    Args:
        run: the run's record, already redacted: its `events` go into the eval log.
    """
    reply = final_reply(run["events"])
    message = ChatMessageUser(content=NO_REPLY_NOTE) if reply is None else ChatMessageAssistant(content=reply, model=model)
    state.messages.append(message)
