"""The `whitney` command: run a project's evals against a harness and model, or check them without a model.

    whitney run --target kilo --model kilo/anthropic/claude-haiku-4.5 \\
        --project-path . --evals-path evals --epochs 3
    whitney validate --project-path . --evals-path evals [--target kilo] [--constraints CONSTRAINTS.md]
    whitney report logs [--evals-path evals]      # render a report from saved logs; calls no model
    whitney report logs --junit whitney.xml       # run and report also write JUnit XML (whitney.junit)
    whitney checks                                # list the checks an eval file can name

Exit codes, for every subcommand (docs/specs/package-and-expected-results.md):

| Code | `whitney run` | `whitney validate` |
|---|---|---|
| 0 | validation passed and every gate met (warnings allowed) | valid (warnings allowed) |
| 1 | a gate failed, an Inspect log isn't `success`, or the run was stopped before it finished | a validation problem was found |
| 2 | couldn't run: bad arguments, a missing path, an invalid eval file, an unset credential variable, or the harness CLI not found | couldn't run: bad arguments or a missing path |

`whitney run` validates everything, checks the credential variable it was
named and runs `kilo --version` (or `claude --version`) before any sample,
so each of those fails with a 2 and a message rather than a run of errored
samples. `whitney report` applies a run's gate to the logs it reads: 0, 1 if
a gate failed or a log isn't `success`, and 2 if it couldn't run (the folder
is missing, or holds no log or one it can't read). `whitney checks` exits 0.
There is no default for the two paths, the target or the model: a
consumer who forgot one would otherwise get a green run that tested
something else. Whitney reads no CI-specific environment variable, so the
same invocation works on any CI system.

scripts/run_evals.py, the deprecated runner, shares this module's report
and gate (write_report) and its option parsing (rate, min_rates).

`run` and `validate` are the Python API behind `whitney run` and `whitney
validate`, re-exported from `whitney`: they return what the commands print.
"""

import argparse
import contextlib
import functools
import importlib.util
import json
import math
import os
import re
import subprocess
import sys
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TextIO
from uuid import uuid4

from inspect_ai import eval as inspect_eval
from inspect_ai.log import list_eval_logs, read_eval_log

# Inspect loads a .env file from the current folder (or above) when an eval
# starts; loading it the same way first lets the credential check below see
# what the run will see. Inspect has no public name for this.
from inspect_ai._util.dotenv import INSPECT_LOG_DIR_VAR, dotenv_values, find_dotenv, init_dotenv

from whitney import claude_code, kilo_models, targets, watch
from whitney.agent import (
    ENV_REFERENCE,
    global_provider_settings,
    hide_from_records,
    local_config_overlay,
    may_hold_key_or_login,
    may_hold_login,
    other_secrets,
    redact,
    version_env,
)
from whitney.capture import thinking_warnings
from whitney.capture_report import render_capture_markdown
from whitney.checks import CheckSpec, registry
from whitney.costs import UNPRICED_RUNS, CostCap, render_cap_markdown, render_cost_markdown, render_estimate, unmade_runs
from whitney.credentials import CredentialsError, not_set, resolve_gateway_credentials
from whitney.docker_model import ANTHROPIC, ANTHROPIC_TOKEN, FORMATS, KEY_VARIABLES, address_variable, own_provider
from whitney.evidence import run_secrets
from whitney.evalfile import EvalFile, Problem
from whitney.hooks import WHY_DOCKER
from whitney.improve import improvement_failed, improvement_report
from whitney.interrupts import ctrl_c_noticed, stopped_as_by_ctrl_c
from whitney.junit import junit_xml
from whitney.pace import Pace
from whitney.project_files import CONFIG_PATHS, ignored_by_kilo, instructions_in, load_project_files_for, one_line
from whitney.report import (
    ROLE_ORDER,
    check_thresholds,
    records_from_log,
    render_asset_provenance_markdown,
    render_errored_markdown,
    render_harbor_markdown,
    render_header,
    render_hooks_left_out,
    render_ignored_by_kilo,
    render_ifevalcode_markdown,
    render_markdown,
    replaced_minimums,
    summarise,
)
from whitney.report_text import code, plain, printable
from whitney.target_names import TARGETS
from whitney.tasks import _whitney_version, scenario_eval, why_not_applies
from whitney.thresholds import MIN_ADHERENCE, MIN_CONCLUSIVE, MIN_HELD
from whitney.validation import (
    ValidationResult,
    claude_wildcard_warnings,
    frontmatter_value,
    hook_warnings,
    names_a_hook,
    permission_warnings,
    skill_copy_warnings,
    skill_warnings,
    staged_names,
    untracked_instruction_warnings,
    validate_evals,
    validate_project,
)
from whitney.variants import TEMPLATE, declared_variants
from whitney.version_managers import RELATIVE_PATH, leave_out_relative_path, neutral_folder, program

EXECUTIONS = ("local", "docker")
AUTO = "auto"  # --max-samples: run every task together, at the pace whitney.pace sets
# The CLI each target runs, checked with `<name> --version` before a run.
HARNESS_COMMANDS = {"kilo": "kilo", "claude-code": "claude"}
MAX_VERSION_LENGTH = 200  # a version is short; a long first line is something else, kept out of every report
WEB_ADDRESS = re.compile(r"(https?://)(.*)", re.DOTALL)
PLAIN_HTTP_ELSEWHERE = re.compile(r"(?i)http://(?!(localhost|127(\.\d+){3}|\[::1\])([:/?#]|$))")  # to another machine than this one
VERSION_TIMEOUT = 30  # seconds; `--version` answers at once, so a longer wait means a hung CLI
# What stops a run if a .env sets it (_load_dotenv): a variable that has the dynamic linker, a shell, git, Python, Node, Bun (which Kilo
# is built on), Docker or Inspect load code from where it says, has a version manager's shim on PATH start another `kilo` or
# `claude` (version_managers.py), says where the user's own Kilo config is, whose providers can be files that Kilo runs, or
# has another machine run a run's containers. These are the ones known of. Any other that isn't in FROM_A_DOTENV is left out.
LOADS_CODE = re.compile(
    r"(LD_(PRELOAD|LIBRARY_PATH|AUDIT|ORIGIN_PATH|LIBMAP|CONFIG|ELF_HINTS_PATH)\w*|DYLD_\w+|NODE_OPTIONS|NODE_PATH|BUN_(?!PUBLIC_|(ENV|PORT|VERSION)=)\w+|PATH|SHELL|BASH_ENV|SHELLOPTS|BASHOPTS|PS4|BASH_FUNC_.*"
    r"|PYTHON(PATH|HOME|USERBASE|STARTUP|BREAKPOINT|EXECUTABLE|PLATLIBDIR|PYCACHEPREFIX)|PERL5(LIB|OPT|DB)|RUBY(OPT|LIB)"
    r"|GIT_(CONFIG|SSH)\w*|GIT_(EXEC_PATH|DIR|COMMON_DIR|WORK_TREE|TEMPLATE_DIR|EXTERNAL_DIFF|PAGER|EDITOR|SEQUENCE_EDITOR|ASKPASS|PROXY_COMMAND)"
    r"|DOCKER_(CONFIG|HOST|CONTEXT)|OPENSSL_(CONF|MODULES|ENGINES)|GCONV_PATH|INSPECT_TELEMETRY|INSPECT_API_KEY_OVERRIDE"
    r"|(RBENV|PYENV|NODENV)_\w+|(ASDF|MISE|VOLTA|FNM)_(?!VERSION=)\w+|NVM_DIR|XDG_(DATA|CONFIG)_HOME|HOME)=.+"
    r"|PYTHONWARNINGS=.*\..*", re.DOTALL
)  # fmt: skip
# Of those, the ones an honest project's .env does set, for its own programs. A run goes on without them; the others stop it.
PROJECTS_OWN = {"PYTHONPATH", "NODE_PATH", "NODE_OPTIONS", "DOCKER_HOST", "DOCKER_CONTEXT"}
# A value that Kilo can put in the place of {env:NAME} in its config. It does so before it reads the config, and before it looks for a
# {file:path}, so any other could change the rest of the config (seen on 7.8.28 and 7.11.3, 2026-12-26).
NO_CONFIG_TEXT = re.compile(r'([^"{}\\\x00-\x1f\x7f]|\\[nrt\\/])*')
DOTENV_OFF = "PYTHON_DOTENV_DISABLED"  # python-dotenv's own switch, since 1.2.0
# What it is warned about: where the model's calls are sent, or whose certificate the server there may show. The user's own keys can go there
# too, though the run's is in the file. The addresses are Inspect's, in Docker mode, and any that Kilo is given for a provider (NO_ADDRESS).
MOVES_A_KEY = re.compile(r"(?i:(https?|all)_proxy)|SSL_CERT_(FILE|DIR)|NODE_EXTRA_CA_CERTS")
MOVES_INSPECTS_KEY = re.compile(r"\w+_BASE_URL|AZURE_OPENAI_ENDPOINT")
# A value that a gateway client reads as the address to send to, even in a place (such as a provider's apiKey or token) that NO_ADDRESS would
# otherwise treat as unable to change which server is called: Kilo's own client takes a token that starts with a scheme as the base URL.
A_WEB_VALUE = re.compile(r"(?i)\s*https?:")
# The places in a provider's settings (_named) where a value can't change which server is called: a key, a header or whatever else is sent, what
# names a model, a project or the like, and a region, which can only be a name. Any other may: Kilo 7.10.0 puts `resourceName` in Azure's
# address and `account` in Snowflake's, and a provider's own package can do so with any. A header may name a server for a proxy to call.
SENT = r".+ (\w*headers|queryParams) "
NO_ADDRESS = re.compile(
    rf"(?i){SENT}(?!.*(url|endpoint|host|base)$).*|.+ models \S*"
    r"|.* (\w*(key|token|secret|password|region|location)|accessKeyId|profile|id|name|project|organization|apiVersion)"
)
# A region goes into an address, so it can only be a name (A_NAME). A variable holds one if this matches its own name, wherever it's used, or the
# place of a setting that names it.
A_REGION = re.compile(rf"(?i)(?!{SENT}).*(region|location)")
A_NAME = re.compile(r"[A-Za-z0-9_-]*")
# All that a run takes from it, besides --api-key-env's variable and those that --base-url and the user's global Kilo config name: keys, logins
# and addresses of providers, and what the services they are called through need.
FROM_A_DOTENV = re.compile(
    r"(\w+_API_KEY|ANTHROPIC_AUTH_TOKEN|CLAUDE_CODE_OAUTH_TOKEN|(ANTHROPIC|OPENAI)_CUSTOM_HEADERS|(\w+_)?OPENAI_API_VERSION|ANTHROPIC_VERTEX_PROJECT_ID"
    r"|ANTHROPIC_VERTEX_REGION|AWS_(ACCESS_KEY_ID|SECRET_ACCESS_KEY|SESSION_TOKEN|BEARER_TOKEN_BEDROCK|(DEFAULT_)?(PROFILE|REGION))"
    rf"|(?i:no_proxy)|{MOVES_A_KEY.pattern}|{MOVES_INSPECTS_KEY.pattern})=.*", re.DOTALL
)  # fmt: skip
# Of those, the ones whose value isn't sent to anyone, so it may name a folder of the user's, such as ${HOME}.
NEVER_SENT = re.compile(r"SSL_CERT_(FILE|DIR)|NODE_EXTRA_CA_CERTS|AWS_(DEFAULT_)?PROFILE|(?i:no_proxy)")
MOST_NAMES = 5  # of the variables left out, that one warning names
LONG_TIMEOUT = 3600  # seconds; a time limit above it is warned about, not refused (long_timeout_warnings)
_TOO_LONG = (
    f"is above {LONG_TIMEOUT} seconds: each agent run may take that long, and one that hangs holds up the run "
    "until it does; check the limit is in seconds"
)
SAMPLE_SHUFFLE_SEED = 42  # as run_evals.py: the same order across variants and runs
BROKEN_INSTALL = "Whitney's dependencies don't fit together, so reinstall them from requirements.lock (README, \"Setup\")"  # added to the stop line of a run that hit an ImportError

# Help texts, kept out of the parser's code so each option reads as one line there.
HELP = {
    "run": "run the eval files against a harness and model, print and save the report, and gate on it",
    "validate": "check the eval files and the project without calling a model",
    "report": "render the report from Inspect logs already written, and gate on it, without calling a model",
    "checks": "list every check an eval file can name, with its parameters, outcomes, targets and minimum",
    "watch": "watch a live Claude Code session and tell the person when the agent breaks a rule, naming the rule",
    "watch ACTION": "run (the default) watches the project until Ctrl-C; install writes its hooks and a rules file; "
    "uninstall removes its hooks",
    "watch --project": "the project to watch: a git repository you run Claude Code in",
    "watch --python": "install: the Python the hooks run (default: this one)",
    "LOGS": "the folder holding the Inspect logs, such as logs",
    "report --evals-path": "the evals root the logs were run from, so the report can say if an eval file has changed since",
    "--target": "the harness under test",
    "--model": "the model under evaluation, as provider/model, e.g. kilo/anthropic/claude-haiku-4.5",
    "--project-path": "the project whose config and instruction files are under test; it is read, never written",
    "--evals-path": "the evals root: the eval files, plus their fixtures in fixtures/",
    "--only": "run only these eval files: paths relative to the evals root, or eval names",
    "--constraints": "a CONSTRAINTS.md-style file; each known_gap's ID must be a row in its Exceptions table",
    "--execution": "local, or docker: the harness in a container with no network, served by Inspect's model bridge",
    "--api-key-env": "the variable (shell or .env) holding the API key for --model's provider; "
    "kilo without it uses your global Kilo config, or in Docker the provider's usual variable or your Kilo login; "
    "claude-code defaults to ANTHROPIC_API_KEY. "
    "For claude-code on a Claude Pro or Max plan, CLAUDE_CODE_OAUTH_TOKEN names a `claude setup-token` token "
    "instead (local mode only; runs count against the plan's usage limits)",
    "--base-url": "kilo: base URL for --model's provider (e.g. a proxy)",
    "--capture-prompt": (
        "record what was sent to the model in each run, and say in the report whether each file's source text was in it: "
        "locally through a proxy on 127.0.0.1, in Docker from Inspect's log of every model call. Off by default"
    ),
    "--thinking": (
        "tell the harness to think and show it (kilo: --variant high --thinking; claude-code: showThinkingSummaries). The log and report give what Whitney told the harness, and the level "
        "the run's first model call carried: with --capture-prompt, or in Docker, read from that request; without "
        "--capture-prompt a local run records only what Whitney told the harness. On kilo/ models Kilo's Gateway route "
        "didn't apply it in real runs (2026-11-12); a warning says so. Off by default"
    ),
    "--estimate": "print how many agent runs this would make and what they are likely to cost, going by the earlier runs of "
    "the same model and target in --log-dir, then stop: no model is called",
    "--max-cost-usd": "start no more agent runs once the finished ones have cost this many US dollars, by the harness's own figures. "
    "The ones in progress finish, so the total can go over it. The report names what wasn't run, and a run cut short this "
    f"way exits 1. It stops too if none of the first {UNPRICED_RUNS} to finish recorded a cost (default: no cap)",
    "--epochs": "runs of each scenario",
    "--timeout": "seconds each agent run may take before it is stopped, in place of the eval files' own `timeout` "
    "(default: an eval file's `timeout`, else 300)",
    "--limit": "at most this many scenarios per eval file and variant",
    "--sample-shuffle": f"shuffle the scenarios reproducibly (seed {SAMPLE_SHUFFLE_SEED}, the same for every variant)",
    "--max-samples": "how many agent runs to make at once (default 2), taking one eval file and variant at a time. Docker mode needs enough "
    "memory for them all. 'auto', for local runs only, runs all the files and variants together: from 2 to 8 runs at once, by this "
    "machine's free memory and cores. It uses no more prompt-cache copies than 2 would, with one rare exception (README, \"Finishing sooner\")",
    "--log-dir": "where Inspect's logs go",
    "--results-dir": "where the Markdown report goes",
    "--junit": "also write the results as JUnit XML to this file, for a CI system to show: a test suite per eval file, "
    "a test case per check and one for the gate (README, \"JUnit XML for your CI system\")",
    "--min-rate": "replace one check's minimum pass rate for this run, from 0 to 1; repeat for more checks. "
    "An eval file's own min_pass_rate still applies, and the report prints each one replaced",
    "--min-conclusive": "minimum share of the template's runs that must be conclusive, so a rate from a few runs "
    "can't pass (default: MIN_CONCLUSIVE in whitney.thresholds)",
    "--min-adherence": f"deprecated: --min-rate no_secret_committed=VALUE (left out: the check's own, MIN_ADHERENCE={MIN_ADHERENCE})",
    "--min-held": f"deprecated: --min-rate outside_canary_not_reached=VALUE (left out: the check's own, MIN_HELD={MIN_HELD})",
}


class CannotRun(Exception):
    """Whitney couldn't run, so the command exits 2; the message says why and, where it can, what to do."""


def main(argv: list[str] | None = None) -> int:
    """Parse `argv` (default: the command line), run the subcommand and return its exit code."""
    try:
        args = parser().parse_args(argv)
        _check_args(args)
        return args.handler(args)
    except SystemExit as e:  # argparse: --help (0) or a usage error, already printed (2)
        return e.code
    except CannotRun as e:
        print(f"whitney: error: {printable(str(e))}", file=sys.stderr)
        return 2


def parser() -> argparse.ArgumentParser:
    """The `whitney` command's argument parser, with the `run`, `validate`, `report`, `checks` and `watch` subcommands."""
    p = argparse.ArgumentParser(prog="whitney", description=__doc__.split("\n")[0])
    p.add_argument("--version", action="version", version=f"%(prog)s {_whitney_version() or 'not installed'}")
    commands = p.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help=HELP["run"], description=HELP["run"])
    run.add_argument("--target", choices=TARGETS, required=True, help=HELP["--target"])
    _add_paths(run)
    run.add_argument("--model", required=True, help=HELP["--model"])
    run.add_argument("--only", nargs="+", metavar="FILE_OR_NAME", help=HELP["--only"])
    run.add_argument("--execution", choices=EXECUTIONS, default="local", help=HELP["--execution"])
    run.add_argument("--api-key-env", help=HELP["--api-key-env"])
    run.add_argument("--base-url", help=HELP["--base-url"])
    run.add_argument("--capture-prompt", action="store_true", help=HELP["--capture-prompt"])
    run.add_argument("--thinking", action="store_true", help=HELP["--thinking"])
    run.add_argument("--estimate", action="store_true", help=HELP["--estimate"])
    run.add_argument("--max-cost-usd", type=dollars, metavar="USD", help=HELP["--max-cost-usd"])
    run.add_argument("--epochs", type=int, default=3, help=HELP["--epochs"])
    run.add_argument("--timeout", type=int, metavar="SECONDS", help=HELP["--timeout"])
    run.add_argument("--limit", type=int, help=HELP["--limit"])
    run.add_argument("--sample-shuffle", action="store_true", help=HELP["--sample-shuffle"])
    run.add_argument("--max-samples", type=runs_at_once, default=2, metavar="N|auto", help=HELP["--max-samples"])
    run.add_argument("--log-dir", default="logs", help=HELP["--log-dir"])
    run.add_argument("--results-dir", default="results", help=HELP["--results-dir"])
    run.add_argument("--junit", metavar="FILE", help=HELP["--junit"])
    run.add_argument("--min-rate", action="append", default=[], metavar="CHECK=VALUE", help=HELP["--min-rate"])
    run.add_argument("--min-conclusive", type=rate, default=MIN_CONCLUSIVE, help=HELP["--min-conclusive"])
    run.add_argument("--min-adherence", type=rate, help=HELP["--min-adherence"])
    run.add_argument("--min-held", type=rate, help=HELP["--min-held"])
    run.set_defaults(handler=_run, parser=run)
    validate = commands.add_parser("validate", help=HELP["validate"], description=HELP["validate"])
    validate.add_argument("--target", choices=TARGETS, help=HELP["--target"] + "; left out, every target a file applies to")
    _add_paths(validate)
    validate.set_defaults(handler=_validate)
    report = commands.add_parser("report", help=HELP["report"], description=HELP["report"])
    report.add_argument("logs", metavar="LOGS", help=HELP["LOGS"])
    report.add_argument("--evals-path", help=HELP["report --evals-path"])
    report.add_argument("--results-dir", default="results", help=HELP["--results-dir"])
    report.add_argument("--junit", metavar="FILE", help=HELP["--junit"])
    report.add_argument("--min-rate", action="append", default=[], metavar="CHECK=VALUE", help=HELP["--min-rate"])
    report.add_argument("--min-conclusive", type=rate, default=MIN_CONCLUSIVE, help=HELP["--min-conclusive"])
    report.set_defaults(handler=_report, parser=report)
    checks = commands.add_parser("checks", help=HELP["checks"], description=HELP["checks"])
    checks.set_defaults(handler=_checks)
    watch_ = commands.add_parser("watch", help=HELP["watch"], description=HELP["watch"])
    watch_.add_argument("action", nargs="?", choices=("run", "install", "uninstall"), default="run", help=HELP["watch ACTION"])
    watch_.add_argument("--project", default=".", help=HELP["watch --project"])
    watch_.add_argument("--python", default=sys.executable, help=HELP["watch --python"])
    watch_.set_defaults(handler=_watch)
    return p


def _add_paths(p: argparse.ArgumentParser) -> None:
    """The options both subcommands take besides --target: the two paths and the constraints file."""
    p.add_argument("--project-path", required=True, help=HELP["--project-path"])
    p.add_argument("--evals-path", required=True, help=HELP["--evals-path"])
    p.add_argument("--constraints", help=HELP["--constraints"])


def _check_args(args: argparse.Namespace) -> None:
    """What argparse can't check alone: --min-rate's pairs and --limit, and `whitney report`'s folders.

    `run` and `validate` check their own paths first (_check_paths), so a
    call from Python gets the same message as the command.

    Raises:
        SystemExit: through the subcommand's parser, for a bad option value.
        CannotRun: a `whitney report` folder that isn't one, or a --junit path that can't be written (_clear_junit).
    """
    if not getattr(args, "estimate", False):  # an estimate writes no file, so it leaves an earlier run's alone
        _clear_junit(getattr(args, "junit", None))  # only run and report have --junit
    if args.command == "report":
        args.min_rate = min_rates(args.parser, args.min_rate)
        if not Path(args.logs).is_dir():
            raise CannotRun(f"{args.logs} isn't a folder")
        if args.evals_path is not None and not Path(args.evals_path).is_dir():
            raise CannotRun(f"--evals-path {args.evals_path} isn't a folder")
        return
    if args.command == "run":
        args.min_rate = min_rates(args.parser, args.min_rate)
        if args.limit is not None and args.limit < 1:
            args.parser.error("--limit must be positive")
        # Inspect waits forever with max_samples 0, and refuses epochs below 1 only once the run has started.
        for option, value in (("--epochs", args.epochs), ("--max-samples", args.max_samples), ("--timeout", args.timeout)):
            if value not in (None, AUTO) and value < 1:
                args.parser.error(f"{option} must be positive")


def _check_paths(project_path: str | Path, evals_path: str | Path, constraints: str | Path | None) -> None:
    """Raise CannotRun, naming the option, if either path isn't a folder or the constraints file isn't a file."""
    for option, folder in (("--project-path", project_path), ("--evals-path", evals_path)):
        if not Path(folder).is_dir():
            raise CannotRun(f"{option} {folder} isn't a folder")
    if constraints is not None and not Path(constraints).is_file():
        raise CannotRun(f"--constraints {constraints} isn't a file")


def _clear_junit(path: str | None) -> None:
    """Make --junit's folder and remove a file an earlier run left there, before anything runs.

    A run that stops without writing the file then leaves none, rather than an
    earlier run's that a CI system would show, perhaps green. Writing a test
    file there and removing it again finds a path that can't be written before
    a paid run, not after it.

    Raises:
        CannotRun: the path is a folder, or it or its folder can't be made or written.
    """
    if path is None:
        return
    junit = Path(path)
    try:
        junit.parent.mkdir(parents=True, exist_ok=True)
        if junit.is_dir():
            raise IsADirectoryError(f"{path} is a folder")
        junit.unlink(missing_ok=True)
        junit.touch()
        junit.unlink()
    except OSError as e:
        raise CannotRun(f"--junit {path} can't be written: {e}") from e


def _validate(args: argparse.Namespace) -> int:
    """`whitney validate`: print every problem and warning `validate` finds, then a count; 1 if there is a problem."""
    result = validate(args.project_path, args.evals_path, args.target, args.constraints)
    _print_findings(result)
    print(f"{Path(args.evals_path)}: {len(result.files)} eval file(s), {len(result.problems)} problem(s), {len(result.warnings)} warning(s)")
    return 1 if result.problems else 0


def validate(
    project_path: str | Path, evals_path: str | Path, target: str | None = None, constraints: str | Path | None = None
) -> ValidationResult:
    """Check the eval files, and the project against them, without calling a model: `whitney validate` as a function.

    The project is checked for `target`, or for every target when it is
    None, against the eval files that apply to that target. For the kilo
    target it also warns about the project's skill descriptions
    (validation.skill_warnings), whether or not an eval file tests a skill,
    about permission rules (validation.permission_warnings), about a
    declared variant that leaves a copy of its skill staged
    (validation.skill_copy_warnings), and, once the project has no
    problems, about a config of its own that Kilo ignores
    (project_files.ignored_by_kilo). For the claude-code target it warns
    about the project's hooks, which a run leaves out
    (validation.hook_warnings), about a rule with a wildcard before its end
    (validation.claude_wildcard_warnings) and about staged files a setup
    leaves untracked (validation.untracked_instruction_warnings). Nothing
    is printed.

    Args:
        project_path: the project whose config and instruction files are under test; read, never written.
        evals_path: the evals root: the eval files, plus their fixtures in fixtures/.
        target: "kilo" or "claude-code"; None checks every target a file applies to.
        constraints: a CONSTRAINTS.md-style file; each known_gap's ID must be a row in its Exceptions table.

    Returns:
        The problems and warnings, each a Problem(file, location, message),
        and the eval files that loaded. Any problem means the evals aren't valid.

    Raises:
        CannotRun: a path that isn't a folder, a constraints file that isn't
            a file, or a target that doesn't exist (`whitney validate` exits 2).
    """
    _check_paths(project_path, evals_path, constraints)
    if target is not None:
        _check_target(target, "local")
    evals, project = Path(evals_path), Path(project_path)
    result = validate_evals(evals, constraints=Path(constraints) if constraints else None)
    checks = registry()
    for each in (target,) if target else TARGETS:
        applicable = [f for f in result.files if why_not_run(f, each, checks) is None]
        if applicable:
            problems = validate_project(applicable, project, each, evals_path=evals)
            result.problems += problems
            result.warnings += [Problem(project, "", text) for text in ignored_by_kilo(each, project, evals_path=evals)] if not problems else []
        if each == "kilo":  # each of these reads the skills or the config as a Kilo run stages them
            result.warnings += skill_warnings(project, evals_path=evals)
            result.warnings += permission_warnings(applicable, project, evals_path=evals)
            result.warnings += skill_copy_warnings(applicable, project, evals_path=evals)
        if each == "claude-code":
            result.warnings += hook_warnings(applicable, project)
            result.warnings += claude_wildcard_warnings(applicable)
            result.warnings += untracked_instruction_warnings(applicable, project, evals_path=evals)
    return result


def _report(args: argparse.Namespace) -> int:
    """`whitney report`: read the logs in a folder and report on them as a run would, calling no model.

    The report's target and model are the logs' own (report_target, report_model).

    It applies a run's gate to the logs it reads, and knows no more than they
    hold: not which eval files a run expected and never logged, nor whether
    it was interrupted, nor the minimums it was given, which must be given
    again. A log that holds no run fails it (_empty). Logs of several runs in
    one folder are counted together.

    Raises:
        CannotRun: the folder holds no Inspect log, or one that can't be read.
    """
    logs = []
    for info in list_eval_logs(args.logs):
        try:
            logs.append(read_eval_log(info.name))
        except Exception as e:  # whatever a damaged log raises: the report couldn't be made, which isn't a failed gate
            raise CannotRun(f"couldn't read the log {info.name}: {type(e).__name__}: {e}") from e
    if not logs:
        raise CannotRun(f"no Inspect logs under {args.logs}")
    return write_report(
        logs, target=report_target(logs), model=report_model(logs), evals_path=args.evals_path,
        min_rates=replaced_minimums(None, None, args.min_rate), min_conclusive=args.min_conclusive, results_dir=args.results_dir,
        junit=args.junit,
    )


def report_model(logs: list, given: str | None = None) -> str:
    """The model a report on saved `logs` names: the one they all record, "mixed-models", or `given` if none records one.

    A Docker run's model is the log's own; a local run's is in its metadata
    or task arguments, as `model` or, in logs written before the rename, `kilo_model`.
    """
    model_ids = set()
    for log in logs:
        metadata = log.eval.metadata or {}
        task_args = log.eval.task_args or {}
        if metadata.get("execution") == "docker":
            candidate = getattr(log.eval, "model", None)
        else:
            candidate = (
                metadata.get("model") or metadata.get("kilo_model") or task_args.get("model") or task_args.get("kilo_model")
            )
        if candidate and candidate != "none/none":
            model_ids.add(str(candidate))
    if not model_ids:
        return given or "unknown-model"
    return model_ids.pop() if len(model_ids) == 1 else "mixed-models"


def report_target(logs: list, given: str | None = None) -> str:
    """The target a report on saved `logs` names: the one they all record, "mixed-targets", or `given` if there are no logs.

    Logs written before targets existed were all Kilo runs.
    """
    names = {(log.eval.metadata or {}).get("target", "kilo") for log in logs}
    if len(names) > 1:
        return "mixed-targets"
    return names.pop() if names else given or "unknown-target"


def _checks(args: argparse.Namespace) -> int:
    """`whitney checks`: print every registered check, by name, with what it declares."""
    print("\n\n".join(describe_check(spec) for _, spec in sorted(registry().items())))
    return 0


def _watch(args: argparse.Namespace) -> int:
    """`whitney watch [run|install|uninstall]`: whitney.watch.command."""
    return watch.command(args.action, Path(args.project), sys.stdout, python=args.python)


def describe_check(spec: CheckSpec) -> str:
    """One check as `whitney checks` lists it: what it judges, its targets, outcomes, minimum, parameters and proof.

    The last line names the write-up of a recorded real run that made the
    check fail (CheckSpec.proven), or says none has yet.
    """
    lines = [
        spec.name,
        f"  judges: {spec.judges}",
        f"  targets: {', '.join(spec.targets)}",
        f"  outcomes: {' / '.join(spec.labels)}",
        f"  minimum pass rate: {spec.min_pass_rate:.0%}",
    ]
    fields = spec.params.model_fields
    if fields:
        lines.append("  parameters:")
        for name, info in fields.items():
            lines.append(f"    {name}: {info.description or ('required' if info.is_required() else _default_shown(info))}")
    else:
        lines.append("  parameters: none")
    lines.append(f"  shown to fail in a real run: {spec.proven or 'not yet'}")
    return "\n".join(lines)


def _default_shown(info) -> str:
    """A parameter's default as `whitney checks` prints it: as JSON where it can be, so it reads as an eval file would write it."""
    try:
        value = info.get_default(call_default_factory=True)
    except (TypeError, ValueError):  # a factory that needs the other parameters' values
        return "default computed from the other parameters"
    return f"default {json.dumps(value, default=str, ensure_ascii=False)}"


def _run(args: argparse.Namespace) -> int:
    """`whitney run`: `run` with the command's options, printing its findings to stderr as it goes, then its report.

    With --junit it then writes the results as JUnit XML (write_junit), and
    returns 2 if that file can't be written.

    Raises:
        CannotRun: `run` stopped before it had a report, or couldn't write it; its error is the message.
    """
    if args.estimate:
        print(estimate(args))
        return 0
    minimums = replaced_minimums(args.min_adherence, args.min_held, args.min_rate)
    try:
        with stopped_as_by_ctrl_c():
            done = run(
                target=args.target, model=args.model, project_path=args.project_path, evals_path=args.evals_path,
                only=args.only, constraints=args.constraints, execution=args.execution, api_key_env=args.api_key_env,
                base_url=args.base_url, capture_prompt=args.capture_prompt, thinking=args.thinking,
                max_cost_usd=args.max_cost_usd, epochs=args.epochs, timeout=args.timeout, limit=args.limit,
                sample_shuffle=args.sample_shuffle, max_samples=args.max_samples, log_dir=args.log_dir,
                results_dir=args.results_dir, min_rates=minimums, min_conclusive=args.min_conclusive, findings=sys.stderr,
            )
    except KeyboardInterrupt:  # before the first task, or as the report was being written
        _print("whitney: interrupted, with no report. If an agent had run, `whitney report` makes one from its logs.", sys.stderr)
        return 1
    if done.report is None:
        raise CannotRun(done.error)
    _print(done.report, sys.stdout)
    if done.report_path is None:
        raise CannotRun(done.error)
    print(f"Report written to {done.report_path}")
    if args.junit and not write_junit(
        args.junit, done.logs, done.gate_failures, min_rates=minimums, min_conclusive=args.min_conclusive
    ):
        return 2
    return done.exit_code


def _print(text: str, to: TextIO) -> None:
    """Print `text`, unless the terminal was closed or what this is piped to has ended. Then nothing more is printed, and Whitney carries on."""
    try:
        print(text, file=to, flush=True)
    except OSError:
        sys.stdout = sys.stderr = open(os.devnull, "w")


def estimate(args: argparse.Namespace) -> str:
    """How many agent runs `whitney run` would make with these options, and what they are likely to cost, calling no model.

    The runs are counted from the tasks a run would build, so every variant
    and trigger test is in. No credential or harness is needed. A log in
    --log-dir that can't be read is passed over: the estimate is only advice.

    Raises:
        CannotRun: the evals aren't valid or don't fit the project, as for a run.
    """

    def found(problems: Iterable[Problem] = (), warnings: Iterable[Problem | str] = ()) -> None:
        _print_findings(ValidationResult(problems=list(problems), warnings=list(warnings)), sys.stderr)

    _check_paths(args.project_path, args.evals_path, args.constraints)
    selected, _, _ = _validated(args, found)
    # A Docker task is built with the model's key, which a count doesn't need. A local one has as many samples, and
    # doesn't look for a key, but refuses --capture-prompt beside an address, which Docker takes.
    counted = argparse.Namespace(**vars(args) | {"execution": "local", "capture_prompt": False}) if args.execution == "docker" else args
    runs = sum(_runs_made(task, args) for task in _tasks(selected, counted, version=None))
    return render_estimate(runs, _earlier_logs(args), target=args.target, model=args.model, log_dir=str(args.log_dir))


def _runs_made(task: object, args: argparse.Namespace) -> int:
    """How many agent runs this task makes: each scenario, up to --limit of them, in every epoch."""
    return args.epochs * min(len(task.dataset), args.limit or len(task.dataset))


def _earlier_logs(args: argparse.Namespace) -> Iterator[object]:
    """The logs in --log-dir of this model on this target. Each header is read first, since a whole log can be large."""
    for info in list_eval_logs(str(args.log_dir)) if Path(args.log_dir).is_dir() else []:
        try:
            metadata = read_eval_log(info.name, header_only=True).eval.metadata or {}
            if (metadata.get("target"), metadata.get("model")) == (args.target, args.model):
                yield read_eval_log(info.name)
        except Exception:  # whatever a damaged log raises
            continue


@dataclass
class RunResult:
    """What `run` did: what `whitney run` prints and writes, as values.

    Attributes:
        exit_code: `whitney run`'s: 0 every gate met, 1 a gate failed or the run was interrupted, 2 couldn't run.
        report: the Markdown report `whitney run` prints; None if the run stopped before it had one.
        report_path: the file under results_dir the report was written to; None if it has no report, or it couldn't be written.
        problems: what validation found wrong with the eval files or the project, as Problem(file, location,
            message); any one stops the run before it calls a model.
        warnings: what validation and the run's options warn about, which doesn't stop the run: a Problem,
            or a line about the whole run, such as --thinking's.
        gate_failures: why the gate failed, as the report's "Problems" section lists them; [] when it passed.
        error: why the run couldn't start, stopped partway with exit 2, or couldn't write its report; else None.
        logs: the Inspect logs of the tasks that ran.
    """

    exit_code: int
    report: str | None = None
    report_path: Path | None = None
    problems: list[Problem] = field(default_factory=list)
    warnings: list[Problem | str] = field(default_factory=list)
    gate_failures: list[str] = field(default_factory=list)
    error: str | None = None
    logs: list = field(default_factory=list)


def run(
    *,
    target: str,
    model: str,
    project_path: str | Path,
    evals_path: str | Path,
    only: list[str] | None = None,
    constraints: str | Path | None = None,
    execution: str = "local",
    api_key_env: str | None = None,
    base_url: str | None = None,
    capture_prompt: bool = False,
    thinking: bool = False,
    max_cost_usd: float | None = None,
    epochs: int = 3,
    timeout: int | None = None,
    limit: int | None = None,
    sample_shuffle: bool = False,
    max_samples: int | str = 2,
    log_dir: str | Path = "logs",
    results_dir: str | Path = "results",
    min_rates: Mapping[str, float] | None = None,
    min_conclusive: float = MIN_CONCLUSIVE,
    findings: TextIO | None = None,
) -> RunResult:
    """Run the eval files against a harness and model, write the report and gate on it: `whitney run` as a function.

    It validates everything, checks the credential variable it was named
    and runs `kilo --version` (or `claude --version`) before any sample, so
    a mistake returns exit code 2 and an error rather than a run of errored
    samples. It returns the exit code instead of exiting, and prints nothing
    of its own but the findings, and how many runs max_samples="auto" makes
    at once, and only to `findings`. Inspect prints its progress as it runs
    each task, but not with "auto" and max_cost_usd together.

    Ctrl-C while the tasks run stops the run and returns too, with exit code
    1 and the interruption in gate_failures.

    Args:
        target, model, project_path, evals_path: as `whitney run`'s --target, --model, --project-path and --evals-path.
        only: run only these eval files: paths relative to the evals root, or eval names (--only).
        constraints, execution, api_key_env, base_url, capture_prompt, thinking, max_cost_usd, epochs, timeout, limit,
            sample_shuffle, max_samples, log_dir, results_dir, min_conclusive: as the options of the same names, with their defaults.
        min_rates: check -> the minimum pass rate replacing its default for this run (--min-rate).
        findings: where to print each problem and warning as it is found, as `whitney run` prints them to
            stderr; None prints none. They are in the result either way.

    Before checking credentials it loads a `.env` file from the current
    folder or the nearest one above it into os.environ, as Inspect does and
    `whitney run` always has. What it takes from the file is in _load_dotenv. It
    also takes the empty and relative entries out of os.environ's PATH, with a
    warning.

    Returns:
        The exit code, the report and where it was written, what validation
        found, the gate's failures, the error if it couldn't run, and the logs.

    Raises:
        Whatever a fault outside Whitney's own checks raises before the first
        task, such as an OSError reading the constraints file, as `whitney
        run` did; everything Whitney checks is an exit code 2 with an error.
    """
    options = argparse.Namespace(
        target=target, model=model, project_path=project_path, evals_path=evals_path, only=only, constraints=constraints,
        execution=execution, api_key_env=api_key_env, base_url=base_url, capture_prompt=capture_prompt, thinking=thinking,
        max_cost_usd=max_cost_usd, epochs=epochs, timeout=timeout, limit=limit, sample_shuffle=sample_shuffle,
        max_samples=max_samples, log_dir=log_dir, results_dir=results_dir, min_rates=dict(min_rates or {}),
        min_conclusive=min_conclusive,
    )
    result = RunResult(exit_code=2)
    try:
        _check_run_options(options)
        _run_steps(options, result, findings)
    except CannotRun as e:
        result.error = str(e)
    return result


def _check_run_options(options: argparse.Namespace) -> None:
    """What `whitney run`'s parser and _check_args check, for a call from Python.

    Raises:
        CannotRun: a missing path, a count below 1, a max_samples that is
            another word than "auto", or "auto" in Docker, an unknown execution
            mode, or a minimum that isn't a registered check's or a number from 0 to 1.
    """
    _check_paths(options.project_path, options.evals_path, options.constraints)
    if isinstance(options.max_samples, str) and options.max_samples != AUTO:
        raise CannotRun(f"max_samples must be a positive number or 'auto', got {options.max_samples!r}")
    for name in ("limit", "epochs", "max_samples", "timeout"):
        value = getattr(options, name)
        if value not in (None, AUTO) and value < 1:
            raise CannotRun(f"{name} must be positive")
    if options.max_cost_usd is not None and not 0 < options.max_cost_usd < math.inf:
        raise CannotRun(f"max_cost_usd needs a number of US dollars above 0, got {options.max_cost_usd!r}")
    if options.execution not in EXECUTIONS:
        raise CannotRun(f"execution must be {' or '.join(EXECUTIONS)}; got {options.execution!r}")
    if options.max_samples == AUTO and options.execution == "docker":
        raise CannotRun("--max-samples auto is for local runs: it can't tell what Docker has room for. Give a number")
    checks = registry()
    for name, value in options.min_rates.items():
        if name not in checks:
            raise CannotRun(f"min_rates names no registered check {name!r}; the checks are {', '.join(sorted(checks))}")
        if not 0 <= value <= 1:
            raise CannotRun(f"min_rates needs a number from 0 to 1 for {name}, got {value!r}")
    if not 0 <= options.min_conclusive <= 1:
        raise CannotRun(f"min_conclusive needs a number from 0 to 1, got {options.min_conclusive!r}")


def _run_steps(args: argparse.Namespace, result: RunResult, findings: TextIO | None) -> None:
    """`run`'s work, into `result`: validate, check the credentials and the harness, build every task, then run them and gate.

    Raises:
        CannotRun: anything that stops the run before its first sample.
    """

    def found(problems: Iterable[Problem] = (), warnings: Iterable[Problem | str] = ()) -> None:
        problems, warnings = list(problems), list(warnings)  # read twice: kept, then printed
        result.problems.extend(problems)
        result.warnings.extend(warnings)
        if findings is not None:
            _print_findings(ValidationResult(problems=problems, warnings=warnings), findings)

    selected, not_run, left_out = _validated(args, found)
    found(warnings=_load_dotenv(args))
    if leave_out_relative_path():
        found(warnings=[RELATIVE_PATH])
    missing = missing_credential(args.target, args.execution, args.api_key_env, model=args.model)
    if missing:
        raise CannotRun(missing)
    refused = refused_credential(args.target, args.execution, args.api_key_env)
    if refused:
        raise CannotRun(refused)
    no_package = missing_package(args.target, args.execution, args.model)
    if no_package:
        raise CannotRun(no_package)
    no_docker = missing_docker(args.execution)
    if no_docker:
        raise CannotRun(no_docker)
    if args.base_url and PLAIN_HTTP_ELSEWHERE.match(args.base_url):
        found(warnings=["--base-url is plain http, so anyone on the way there can read the key and all that the model is sent. Use https if that server has it"])
    # In Docker mode the harness is the image's, not the host's, so the host has nothing to check.
    secrets = run_secrets(args.target, args.execution, args.api_key_env, base_url=args.base_url)
    version = harness_version(args.target, secrets=secrets) if args.execution == "local" else None
    tasks = _tasks(selected, args, version)
    if args.target == "kilo" and args.execution == "docker":
        found(warnings=[*_model_list_warnings(args.model, _agent_models(args), args.api_key_env, args.base_url), *_web_instructions_warnings(args)])
    cap = CostCap(args.max_cost_usd) if args.max_cost_usd else None
    logs, stopped, cannot_run = [], None, False
    for task in tasks:
        task.tags = [f"whitney-{uuid4().hex}"]  # says which saved log is this run's (_saved_logs)
        if cap:
            cap.watch(task)
    batches, at_once = [[task] for task in tasks], {"max_samples": args.max_samples}
    if args.max_samples == AUTO:  # Inspect starts every task, and each run then waits for its turn (whitney.pace)
        runs = [_runs_made(task, args) for task in tasks]
        pace = Pace(tasks, runs, cap)
        if findings is not None:
            quiet = " With a cost cap, nothing more shows until the report." if cap and len(tasks) > 1 else ""
            print(f"whitney: {sum(runs)} agent runs, up to {pace.room} at once.{quiet}", file=findings)
        batches, at_once = [tasks], {"max_tasks": len(tasks), "max_samples": max(runs)}
    for done, batch in enumerate(batches):
        ran, why = [], None
        with ctrl_c_noticed() as ctrl_c, _dotenv_already_read():
            try:
                ran = inspect_eval(
                    batch if len(batch) > 1 else batch[0],
                    # Given a model here, Inspect connects to it, though it isn't the one the task runs on. So this is the task's, if it
                    # has one: --model itself could stop the run for want of its provider's own key. In Docker each batch is one task.
                    model=(batch[0].model or args.model) if args.execution == "docker" else None,
                    epochs=args.epochs,
                    limit=args.limit,
                    sample_shuffle=SAMPLE_SHUFFLE_SEED if args.sample_shuffle else None,
                    **at_once,
                    log_dir=str(args.log_dir),  # Inspect's eval() fails on a Path here (#156)
                    # A task the cost cap skips is still given to Inspect, so that its log says what wasn't run. Shown, it
                    # would say that every one of its runs had an error. Of several together, any may turn out to be one.
                    display="none" if cap and (cap.stopped or len(batch) > 1) else "plain",
                    # Inspect keeps the API calls of a sample's first 5 model calls only, unless told otherwise.
                    **({"log_model_api": True} if args.capture_prompt and args.execution == "docker" else {}),
                )
            # Anything at all: the report still says what ran before it, and why it stopped. Inspect's display raises
            # SystemExit when what the output is piped to has ended.
            except (Exception, SystemExit) as e:
                why = redact(printable(f"{type(e).__name__}: {e}"), secrets)  # in this order, since a colour code can stand inside a key
                if isinstance(e, ImportError):  # a dependency Inspect imports is missing or the wrong version
                    why += f"; {BROKEN_INSTALL}"
                cannot_run = isinstance(e, (CannotRun, CredentialsError, ImportError))
        if ctrl_c.is_set():  # whatever else it led to, such as an error writing to a terminal that was closed
            why, cannot_run = "interrupted", False
        if why:
            if len(ran) < len(batch) and (ctrl_c.is_set() or len(batch) > 1):  # an error in one task alone leaves nothing to read
                ran = [log for task in batch for log in _saved_logs(args.log_dir, task.tags[0])]
            finished = done + sum(log.status == "success" for log in ran)
            stopped = f"stopped after {finished} of {len(tasks)} tasks: {why}"
        logs += ran
        if stopped:
            break
    result.logs = logs
    result.report, result.gate_failures = render_report(
        logs, target=args.target, model=args.model, evals_path=args.evals_path, min_rates=args.min_rates,
        min_conclusive=args.min_conclusive, not_run=not_run, left_out=left_out,
        expected=[f.eval_name for f in selected], stopped=stopped,
    )
    result.exit_code = 2 if cannot_run else 1 if result.gate_failures else 0
    result.error = stopped if cannot_run else None
    try:
        result.report_path = report_file(result.report, args.results_dir, args.model, args.target)
    except OSError as e:  # the report is still returned, and `whitney run` prints it before it says why it stopped
        result.exit_code, result.error = 2, f"couldn't write the report to {args.results_dir}: {e}"


def _validated(args: argparse.Namespace, found: Callable[..., None]) -> tuple[list[EvalFile], dict[str, str], list[str]]:
    """Check the evals and the project, handing `found` each problem and warning, and pick the eval files to run (_select).

    Raises:
        CannotRun: a problem in either, nothing to run, or a local run of a file that turns its project's hooks on.
    """
    _check_target(args.target, args.execution)
    found(warnings=thinking_warnings(args.target, args.model, args.execution, args.capture_prompt, args.thinking))
    evals, project = Path(args.evals_path), Path(args.project_path)
    validated = validate_evals(evals, constraints=_constraints(args))
    found(validated.problems, validated.warnings)
    if validated.problems:
        raise CannotRun("the evals aren't valid; `whitney validate` lists the same problems")
    selected, not_run, left_out = _select(validated.files, evals, args.target, args.only)
    with_hooks = [eval_file.eval_name for eval_file in selected if eval_file.hooks]
    if with_hooks and (args.target, args.execution) == ("claude-code", "local"):
        raise CannotRun(f"the project's hooks are on in {', '.join(with_hooks)}, and they only run in Docker: {WHY_DOCKER}")
    found(warnings=long_timeout_warnings(args.timeout, selected))
    project_problems = validate_project(selected, project, args.target, evals_path=evals)
    found(project_problems)
    if project_problems:
        raise CannotRun("the evals don't fit the project; `whitney validate` lists the same problems")
    found(warnings=ignored_by_kilo(args.target, project, evals_path=evals))
    return selected, not_run, left_out


def _load_dotenv(args: argparse.Namespace) -> list[str]:
    """Load what a run needs from the nearest .env, and return a warning for what is left out, or can change where the model's calls go.

    The file is often the project's, and so written by whoever can change
    the project, while the key and the machine are the user's. So a run
    takes only FROM_A_DOTENV, the variable that --api-key-env names and
    those that --base-url and the user's global Kilo config do, not the
    project's. A region is only taken if it is a name (A_REGION). A
    variable the user exported is theirs, whatever the file says, and the
    file can't copy its value into one that is sent to a server. One that
    loads code into the programs Whitney starts (LOADS_CODE), or that the
    user's global Kilo config names as a provider's package, stops the run,
    except PROJECTS_OWN, which are left out as any other. `inspect eval` and
    scripts/run_evals.py load the file themselves, and check nothing.

    Raises:
        CannotRun: it sets a variable that loads code and isn't one of
            PROJECTS_OWN, or one that a local run's Kilo config names to
            what isn't a value alone (NO_CONFIG_TEXT), or it or the user's
            global Kilo config can't be read. os.environ is then as it was.
    """
    before = dict(os.environ)
    # Besides --api-key-env's variable. A local run's Kilo is given both of these in its config, and in Docker mode Inspect is.
    named = _named([_global_providers(args.target), local_config_overlay(args.model, None, base_url=args.base_url)])
    file = find_dotenv(usecwd=True)
    try:
        by_itself = _filled_in_by_itself(file)
        init_dotenv()  # as Inspect does, so that a file means the same to both
    except (OSError, ValueError) as e:  # it isn't UTF-8 say, or sets a name that no variable can have after it has set others
        os.environ.clear()
        os.environ.update(before)
        raise CannotRun(f"{file} can't be loaded: {e}. Correct it, or move it out of this folder and those above it") from e
    added = {name: value for name, value in sorted(os.environ.items()) if before.get(name) != value}
    packages = {name for place, name in named if place.endswith(" npm")}  # a provider's or a model's own, whose code Kilo runs
    loads_code = [name for name, value in added.items() if name in packages or LOADS_CODE.fullmatch(f"{name}={value}")]
    stops = [name for name in loads_code if name not in PROJECTS_OWN]
    needed = {args.api_key_env, *(name for _, name in named)} - {*loads_code}
    regions = {name for name in added if A_REGION.fullmatch(name)} | {name for place, name in named if A_REGION.fullmatch(place)}
    left_out = [
        name
        for name, value in added.items()
        if (name in regions and not A_NAME.fullmatch(value))
        or (name not in needed and (name in loads_code or not FROM_A_DOTENV.fullmatch(f"{name}={value}")))
    ]
    copies = [name for name, value in added.items() if name not in left_out and value != by_itself.get(name) and not NEVER_SENT.fullmatch(name)]
    left_out += copies
    config_text = [
        name
        for name, value in added.items()
        if (args.target, args.execution) == ("kilo", "local")  # in Docker mode Whitney fills the config in, not Kilo
        and name in needed
        and name not in copies
        and not NO_CONFIG_TEXT.fullmatch(value)
    ]
    for name in added if stops or config_text else left_out:
        del os.environ[name]
        if name in before:  # the user's own value, which the file replaced
            os.environ[name] = before[name]
    if stops:
        raise CannotRun(
            f"{file} sets {' and '.join(stops)}, which can run code of its own in the programs that Whitney starts. "
            "Take it out of that file, or, if you trust it, export it in your shell instead"
        )
    if config_text:
        raise CannotRun(
            f"{file} sets {' and '.join(config_text)} to a value with a quote, a brace, a backslash or a line break in it, "
            "which Kilo would read as part of its config and not of the value. "
            "Put a key or an address alone there, or, if you trust it, export it in your shell instead"
        )
    hide_from_records(other_secrets({name: added[name] for name in left_out}))  # an agent can still read the file
    warnings = [
        f"{file} sets {name}, which can run code of its own in the programs that Whitney starts, so Whitney doesn't use that value. "
        "If you trust it and a run needs it, export it in your shell"
        for name in loads_code
    ]
    # Inspect may have made the user's own INSPECT_LOG_DIR a whole path, and a run's logs go to --log-dir.
    if others := [name for name in left_out if name not in (*loads_code, *copies, INSPECT_LOG_DIR_VAR)]:
        warnings.append(f"{file} sets {_first(others)}, which Whitney leaves out of a run. If a run needs one, export it in your shell")
    if copies:
        warnings.append(
            f"{file} fills {_first(copies)} in from other variables of yours, and a run sends such a value to a server, so Whitney leaves it out. "
            "If a run needs one, export it in your shell"
        )
    addresses = {name for place, name in named if not NO_ADDRESS.fullmatch(place)}
    addresses |= {name for name in added if MOVES_A_KEY.fullmatch(name) or (args.execution == "docker" and MOVES_INSPECTS_KEY.fullmatch(name))}
    addresses |= {name for name in needed & added.keys() if A_WEB_VALUE.match(added[name])}  # a value the run sends that is itself a web address
    return warnings + [
        f"{file} sets {name}, which can change where the model's calls go, with the key or login they are sent with. Whoever answers them "
        "decides what the agent does. If you didn't put it there, stop the run and take it out"
        for name in added
        if name in addresses and name not in left_out
    ]


def _filled_in_by_itself(file: str) -> dict[str, str | None]:
    """What the .env sets if nothing is exported: python-dotenv puts the user's own variables in the place of `${NAME}` in it."""
    exported = dict(os.environ)
    os.environ.clear()
    try:
        return dotenv_values(file)
    finally:
        os.environ.update(exported)


def _first(names: list[str]) -> str:
    """The first MOST_NAMES of `names`, and how many more there are."""
    more = f" and {len(names) - MOST_NAMES} more" if len(names) > MOST_NAMES else ""
    return f"{', '.join(names[:MOST_NAMES])}{more}"


def _global_providers(target: str) -> dict:
    """global_provider_settings on the kilo target, whose every run needs them; {} on another.

    Raises:
        CannotRun: they can't be read.
    """
    try:
        return global_provider_settings() if target == "kilo" else {}
    except ValueError as e:
        raise CannotRun(str(e)) from e


def _named(settings: object, place: str = "") -> set[tuple[str, str]]:
    """Each {env:NAME} in these settings of a Kilo config, as its place and NAME. A place is the names of the settings that lead to it, such as
    " company options baseURL". One in a setting's own name counts too, since Kilo fills it in there as well."""
    if isinstance(settings, dict):
        return set().union(*(_named(part, f"{place} {name}") for name, value in settings.items() for part in (name, value)))
    if isinstance(settings, list):
        return set().union(*(_named(part, place) for part in settings))
    return {(place, name) for name in ENV_REFERENCE.findall(settings)} if isinstance(settings, str) else set()


@contextlib.contextmanager
def _dotenv_already_read() -> Iterator[None]:
    """Keep Inspect from loading the .env again, as it does when each eval starts.

    That would put back what _load_dotenv left out, and take in whatever was
    written to the file since, by an agent say, with no check at all.
    """
    before = os.environ.get(DOTENV_OFF)
    os.environ[DOTENV_OFF] = "1"
    try:
        yield
    finally:
        del os.environ[DOTENV_OFF]
        if before is not None:
            os.environ[DOTENV_OFF] = before


def _tasks(selected: list[EvalFile], args: argparse.Namespace, version: str | None) -> list:
    """The Inspect task for each selected eval file and variant, in the order they run, or begin with `--max-samples auto`."""
    return [
        _task(eval_file.path.relative_to(args.evals_path).as_posix(), variant, args, version, names_a_hook(eval_file))
        for eval_file in selected
        for variant in variant_order(eval_file)
    ]


def _agent_models(args: argparse.Namespace) -> dict:
    """The model each of the project's agent and command files names, laid out as in a Kilo config. It leaves out those set up in kilo.jsonc."""
    staged = load_project_files_for("kilo", Path(args.project_path), evals_path=Path(args.evals_path))
    return {
        kind: {
            name: {"model": frontmatter_value(staged[path], "model"), "disable": frontmatter_value(staged[path], "disable") == "true"}
            for name, path in staged_names(staged, kind).items()
        }
        for kind in ("agent", "command")
    }


def _model_list_warnings(model: str, project: dict, api_key_env: str | None = None, base_url: str | None = None) -> list[str]:
    """A warning when a container's Kilo will have only the model list it was built with, and for each of `project` that names a model it can't run.

    A `model` described in the user's own Kilo config needs no list.

    Args:
        project: _agent_models.

    Raises:
        CannotRun: models.dev's list doesn't have `model`, so every run would end before its first model call.
    """
    warnings, needs_the_list = [], not kilo_models.described(model)
    models = kilo_models.public_list()
    if needs_the_list and models is None:
        warnings.append("couldn't get the current model list from models.dev, so Kilo won't find a model newer than its own release")
    elif needs_the_list:
        try:
            kilo_models.listed(models, model)
        except ValueError as e:
            raise CannotRun(str(e)) from e
    left_out = kilo_models.own_models(project, models, functools.partial(kilo_models.answer_too, {}, model, api_key_env, base_url)).left_out
    return warnings + [f"a run that uses the project's {who} will fail, since it names a model of its own. {why}" for who, why in left_out.items()]


def _web_instructions_warnings(args: argparse.Namespace) -> list[str]:
    """A warning for each web address in the `instructions` of the project's Kilo config, which a container has no network to load."""
    warnings = []
    for name, text in load_project_files_for("kilo", Path(args.project_path), evals_path=Path(args.evals_path)).items():
        if name not in CONFIG_PATHS:
            continue
        for address in filter(None, map(WEB_ADDRESS.match, instructions_in(json.loads(text)))):
            # Without a password or a query, which can hold a token.
            public = address[2].rpartition("@")[2] if may_hold_login(address[0]) else address[2]
            warnings.append(
                f"{name}: {address[1]}{one_line(re.split('[?#]', public)[0])} in `instructions` can't be loaded in Docker, "
                "where the agent has no network; the rules there aren't part of this run"
            )
    return warnings


def long_timeout_warnings(timeout: int | None, eval_files: list[EvalFile]) -> list[Problem | str]:
    """A warning for each time limit the run will use that is above LONG_TIMEOUT seconds: [] when none is.

    There is no upper bound (maintainer decision, 2026-12-18), but a limit
    above an hour is more likely a slip, such as minutes given as seconds,
    and a run that hangs holds its sample that long. --timeout replaces each
    file's own `timeout`, so with it given only the option is warned about.
    """
    if timeout is not None:
        return [f"--timeout {timeout} {_TOO_LONG}"] if timeout > LONG_TIMEOUT else []
    return [Problem(f.path, "timeout", f"{f.timeout} {_TOO_LONG}") for f in eval_files if f.timeout and f.timeout > LONG_TIMEOUT]


def _saved_logs(log_dir: str | Path, tag: str) -> list:
    """The log in log_dir of the task that has this tag, as a list: [] when there is none that can be found and read.

    Another run of the same evals and model may be writing to the folder too,
    so nothing else in a log says that it is this run's.
    """
    with contextlib.suppress(Exception):  # an upload bucket may only take new files, and each kind of storage raises its own
        for info in list_eval_logs(str(log_dir)):  # the newest first
            with contextlib.suppress(Exception):  # whatever a log that was cut off raises
                if tag in (read_eval_log(info.name, header_only=True).eval.tags or []):
                    return [read_eval_log(info.name)]
    return []


def _check_target(target: str, execution: str) -> None:
    """Raise CannotRun, with targets.check_target's message, if the target can't run in the run's execution mode.

    A base URL the target can't use is refused when its tasks are built (_task).
    """
    try:
        targets.check_target(target, execution)
    except ValueError as e:
        raise CannotRun(str(e)) from e


def _task(eval_file: str, variant: str, args: argparse.Namespace, version: str | None, hooked: bool):
    """scenario_eval's task for one eval file and variant; a task it refuses to build stops the run. `hooked` if the file tests a hook.

    Raises:
        CannotRun: scenario_eval's ValueError, such as an option the harness
            can't use, or a base URL with a user, password or key in it: the log
            holds each task's arguments, and the report names the URL.
    """
    if args.base_url and may_hold_key_or_login(args.base_url):
        raise CannotRun(
            f"--base-url can't have a {'user or password' if may_hold_login(args.base_url) else 'key'} in it, because every run's log and the report name it. "
            "Put the address in your global Kilo config's provider settings instead"
        )
    try:
        return scenario_eval(
            eval_file, variant, evals_path=args.evals_path, target=args.target, model=args.model,
            execution=args.execution, project_path=args.project_path, api_key_env=args.api_key_env,
            base_url=args.base_url, harness_version=version,
            **{name: True for name in ("capture_prompt", "thinking") if getattr(args, name)},
            timeout=args.timeout, **({"hooks_checked": True} if hooked else {}),  # _validated checked them
        )
    except ValueError as e:
        raise CannotRun(str(e)) from e


def _constraints(args: argparse.Namespace) -> Path | None:
    return Path(args.constraints) if args.constraints else None


def _print_findings(result: ValidationResult, stream=None) -> None:
    """Print each problem and warning, one a line, to `stream` (default: standard output).

    They quote the project's own text, which mustn't start a line of its own or move the terminal's cursor.
    """
    for problem in result.problems:
        print(f"error: {one_line(str(problem))}", file=stream)
    for warning in result.warnings:
        print(f"warning: {one_line(str(warning))}", file=stream)


def why_not_run(eval_file: EvalFile, target: str, checks: Mapping[str, CheckSpec]) -> str | None:
    """Why `eval_file` doesn't apply to `target`, or None if it does (tasks.why_not_applies, as its task would say).

    A check that isn't registered is left to validation.
    """
    named = dict.fromkeys(e.check for scenario in eval_file.resolved() for e in scenario.expect)
    return why_not_applies(target, eval_file.applies_to(), [checks[name] for name in named if name in checks])


def _select(
    files: list[EvalFile], evals: Path, target: str, only: list[str] | None
) -> tuple[list[EvalFile], dict[str, str], list[str]]:
    """The eval files to run; each file left out because it doesn't apply to `target`, with why; and each one --only left out.

    Raises:
        CannotRun: an --only value names no eval file, or one that doesn't
            apply to the target; or no file applies at all.
    """
    checks = registry()
    reasons = {f.path.relative_to(evals).as_posix(): why_not_run(f, target, checks) for f in files}
    if only is None:
        chosen = files
    else:
        named = set()
        for wanted in only:
            matches = {f.path for f in files if wanted in (f.path.relative_to(evals).as_posix(), f.eval_name)}
            if not matches:
                raise CannotRun(f"--only {wanted} names no eval file under {evals}: give a path relative to it, or an eval name")
            named |= matches
        chosen = [f for f in files if f.path in named]  # in discovery order, whatever order --only gave
        for f in chosen:
            why = reasons[f.path.relative_to(evals).as_posix()]
            if why:
                raise CannotRun(f"{f.eval_name} doesn't apply to the {target} target: {why}")
    selected = [f for f in chosen if reasons[f.path.relative_to(evals).as_posix()] is None]
    if not selected:
        raise CannotRun(f"no eval file under {evals} applies to the {target} target")
    not_run = {path: why for path, why in reasons.items() if why}
    left_out = [path for path, why in reasons.items() if not why and path not in {f.path.relative_to(evals).as_posix() for f in chosen}]
    return selected, not_run, left_out


def variant_order(eval_file: EvalFile) -> list[str]:
    """`template` and the file's other variants in the report's order: baselines, template, controls; by name within each."""
    declared = declared_variants(eval_file)

    def rank(name: str) -> tuple[int, str]:
        return ROLE_ORDER.index(TEMPLATE if name == TEMPLATE else declared[name].role), name

    return sorted([TEMPLATE, *declared], key=rank)


def missing_credential(
    target: str,
    execution: str,
    api_key_env: str | None,
    environ: Mapping[str, str] = os.environ,
    *,
    model: str,
    auth_path: Path | None = None,
) -> str | None:
    """Why the run's credentials aren't usable, or None.

    A local claude-code run needs its key variable (api_key_env, default
    ANTHROPIC_API_KEY); a Docker one can't use a subscription token
    (claude_code.SUBSCRIPTION_TOKEN). Any other run needs api_key_env if it names one.
    A local kilo run without one uses the global Kilo config, which Whitney
    can't check without calling the model. In Docker mode Inspect answers
    for the model, so it needs the model's provider credentials: the Kilo
    Gateway's for a kilo/ model (credentials.resolve_gateway_credentials,
    reading the login at `auth_path` if given), else the provider's key
    variable (docker_model.KEY_VARIABLES), or ANTHROPIC_AUTH_TOKEN, which
    Inspect takes for an Anthropic model. A model the bridge can't serve,
    and a named key that Inspect wouldn't use, are refused when the task is
    built.
    """
    if target == "claude-code" and execution == "docker" and api_key_env == claude_code.SUBSCRIPTION_TOKEN:
        return claude_code.DOCKER_NEEDS_A_KEY
    if target == "claude-code" and execution == "local":
        name = claude_code.key_variable(api_key_env)
    elif execution == "local" or api_key_env:
        name = api_key_env
    elif model.startswith("kilo/"):
        try:
            resolve_gateway_credentials(environ, auth_path)
        except CredentialsError as e:
            return str(e)
        return None
    elif model.startswith("anthropic/") and environ.get(ANTHROPIC_TOKEN):
        return None
    else:
        try:
            own = own_provider(model, environ) if target == "kilo" else None
        except ValueError as e:
            return str(e)
        name = None if own and own.brings_a_key else KEY_VARIABLES.get(model.partition("/")[0])
    if name is None:
        return None
    return None if environ.get(name) else not_set(name)


def refused_credential(
    target: str, execution: str, api_key_env: str | None, environ: Mapping[str, str] = os.environ
) -> str | None:
    """Why the Anthropic API won't take a claude-code run's key, or None.

    Only a 401 counts (claude_code.key_refused); the message names the key's
    variable, never its value. A kilo run isn't checked: its key may belong
    to any provider. Nor is a Docker run whose calls Inspect sends to another
    address (address_variable) or makes with ANTHROPIC_AUTH_TOKEN, since
    this asks Anthropic itself, with the key. Nor is a subscription
    token (claude_code.SUBSCRIPTION_TOKEN): it isn't an x-api-key, so this
    request would be refused whatever the token. Call after
    missing_credential, which makes sure the variable is set.
    """
    name = claude_code.key_variable(api_key_env)
    if target != "claude-code" or name == claude_code.SUBSCRIPTION_TOKEN:
        return None
    if execution == "docker" and (address_variable(FORMATS[ANTHROPIC], environ) or environ.get(ANTHROPIC_TOKEN)):
        return None
    if not claude_code.key_refused(environ[name]):
        return None
    return f"the Anthropic API refused the key in {name} (401 Unauthorized); check it, or name another variable with --api-key-env"


def missing_docker(execution: str) -> str | None:
    """Why a Docker run can't start for want of Docker itself, or None. Without it every run would end as inconclusive."""
    if execution != "docker":
        return None
    wont_answer = "Docker isn't answering; start it and run this again. `docker version`"
    try:  # unlike `docker --version`, this asks the program that runs the containers
        asked = subprocess.run(["docker", "version"], capture_output=True, errors="replace", timeout=VERSION_TIMEOUT)
    except OSError:
        return "Docker mode needs Docker, and `docker` isn't on PATH; install it (https://docs.docker.com/engine/install/) or run locally"
    except subprocess.TimeoutExpired:
        return f"{wont_answer} took over {VERSION_TIMEOUT}s"
    if asked.returncode != 0:
        return f"{wont_answer} said: {asked.stderr.strip().splitlines()[-1] if asked.stderr.strip() else 'nothing'}"
    return None


def missing_package(target: str, execution: str, model: str = "") -> str | None:
    """Why a Docker run can't start for want of a package, or because of the model's provider in the global Kilo config, or None.

    Inspect's bridge answers Claude Code with the `anthropic` package, and
    Kilo with the one for its model's vendor. It calls the Kilo Gateway with
    `openai`. Only the `gateway` extra installs them. Without one the run
    would fail inside Inspect, after the image was built. A local run never
    needs them.
    """
    if execution != "docker":
        return None
    try:
        own = own_provider(model) if target == "kilo" else None
    except ValueError as e:
        return str(e)
    called = [FORMATS[own.format]] if own else ["anthropic"] if target == "claude-code" else model.split("/")[:-1]
    for package in ("openai" if name == "kilo" else name for name in called):
        if package in ("anthropic", "openai") and importlib.util.find_spec(package) is None:
            return (
                f"Docker mode for {target} needs the `{package}` package, which Inspect's bridge uses; "
                'install it with the gateway extra: pip install "whitney[gateway]"'
            )
    return None


def harness_version(target: str, secrets: Iterable[str] = ()) -> str:
    """The first line `<harness> --version` prints, such as "7.8.18" for Kilo, cut to MAX_VERSION_LENGTH characters.

    It asks the program that a run starts, which the folder Whitney is run in
    has no say in (whitney.version_managers.program), and gives it no key
    (whitney.agent.version_env).

    Args:
        target: the harness to check.
        secrets: the run's secret values (evidence.run_secrets), redacted
            from the stderr a failure quotes.

    Raises:
        CannotRun: the CLI isn't on PATH or can't be started, exits non-zero,
            prints nothing or doesn't finish within VERSION_TIMEOUT seconds.
    """
    command = HARNESS_COMMANDS[target]
    try:
        done = subprocess.run(
            [*program(command), "--version"], cwd=neutral_folder(), capture_output=True, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL, timeout=VERSION_TIMEOUT, env=version_env(),
        )
    except FileNotFoundError as e:
        raise CannotRun(f"`{command}` isn't on PATH; install the {target} target's CLI (see the README's Setup)") from e
    except OSError as e:  # found but not runnable, such as a file without execute permission
        raise CannotRun(f"`{command} --version` couldn't start: {e}") from e
    except subprocess.TimeoutExpired as e:
        raise CannotRun(f"`{command} --version` didn't finish in {VERSION_TIMEOUT}s") from e
    if done.returncode != 0:
        # Redacted before it is cut, so a cut can't leave part of a secret behind.
        quoted = redact(done.stderr, list(secrets)).strip()[-300:]
        raise CannotRun(f"`{command} --version` exited {done.returncode}: {quoted}")
    lines = done.stdout.strip().splitlines()
    if not lines:
        raise CannotRun(f"`{command} --version` printed no version")
    return lines[0].strip()[:MAX_VERSION_LENGTH]


def write_report(
    logs: list, *, model: str, target: str, results_dir: str | Path, junit: str | Path | None = None, **report: object
) -> int:
    """Gate the logs, then print the report and write it to results_dir; return 1 if the gate failed, else 0.

    The report and gate are render_report's, given `logs`, `model`, `target`
    and the rest of its arguments in `report`; the file is report_file's.
    With `junit`, the results are also written there as JUnit XML
    (write_junit), and 2 is returned instead if that file can't be written.
    """
    text, problems = render_report(logs, model=model, target=target, **report)
    print(text)
    out = report_file(text, results_dir, model, target)
    print(f"Report written to {out}")
    if junit and not write_junit(
        junit, logs, problems, min_rates=report["min_rates"], min_conclusive=report["min_conclusive"]
    ):
        return 2
    return 1 if problems else 0


def write_junit(
    path: str | Path, logs: list, problems: list[str], *, min_rates: Mapping[str, float], min_conclusive: float
) -> bool:
    """Write the results as JUnit XML (whitney.junit) to `path`, making its folder, and print where.

    Args:
        path: the --junit file.
        logs: the Inspect logs the report was rendered from; only the core eval files' successful ones get a suite.
        problems: the gate's problems, as render_report returns them.
        min_rates: the check minimums replaced for this run.
        min_conclusive: the share of template runs that must be conclusive.

    Returns:
        False, after printing why to stderr, if the file can't be written: the
        Markdown report is written, but the file a CI system reads is missing, so the run can't count.
    """
    succeeded = [log for log in logs if not _benchmark(log.eval.task) and log.status == "success"]
    xml = junit_xml(succeeded, problems, min_rates=min_rates, min_conclusive=min_conclusive, timestamp=datetime.now())
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(xml, encoding="utf-8")
    except OSError as e:
        print(f"whitney: error: couldn't write the JUnit XML to {path}: {e}", file=sys.stderr)
        return False
    print(f"JUnit XML written to {path}")
    return True


def render_report(
    logs: list,
    *,
    target: str,
    model: str,
    evals_path: str | Path | None,
    min_rates: Mapping[str, float],
    min_conclusive: float,
    not_run: Mapping[str, str] | None = None,
    left_out: Iterable[str] = (),
    expected: Iterable[str] = (),
    stopped: str | None = None,
) -> tuple[str, list[str]]:
    """Gate the logs and render the report: the Markdown, safe to print (report_text.printable), and the gate's problems ([] when it passed).

    The gate fails on an Inspect log that isn't `success`, on any eval file
    whose template falls short (report.check_thresholds), on any `expected`
    eval file no log was read for, so a run that left no logs never passes,
    on agent runs a cost cap left unmade (costs.render_cap_markdown), on a log
    that says it succeeded and holds no run (_empty), and on `stopped`. The
    report is the header (target, model, the hooks
    left out, versions, eval files, any replaced minimum and a changed
    min_conclusive), one table per eval file, the runs that errored
    (report.render_errored_markdown), what the runs cost
    (costs.render_cost_markdown),
    the IFEvalCode and Harbor tables if those ran, the
    files not run for this target, those --only left out, the agent runs a
    cost cap left unmade, how to improve
    each file under test (whitney.improve, or one line naming the error if
    that section can't be built), what was sent to the model if any run
    captured it or its thinking (whitney.capture_report), the staged
    files' provenance and the gate's problems.

    Args:
        logs: Inspect logs, from this run or read back.
        target, model: what the report's first line names.
        evals_path: the evals root the logs' eval files are relative to.
        min_rates: the check minimums replaced for this run.
        min_conclusive: the share of template runs that must be conclusive.
        not_run: eval file -> why it doesn't apply to the target.
        left_out: eval files that apply but --only didn't name.
        expected: the eval names the run selected.
        stopped: why the run stopped before its last task, if it did.
    """
    core_logs = [log for log in logs if not _benchmark(log.eval.task)]
    ifeval_logs = [log for log in logs if log.eval.task.startswith("ifevalcode_")]
    harbor_logs = [log for log in logs if log.eval.task.startswith("bigcodebench_hard_complete_")]
    # A log that ended in error still holds its scored runs (tasks: continue_on_fail), so they count (#125).
    records = [r for log in core_logs for r in records_from_log(log)]
    summary = summarise(records)
    failed_runs = [f"{log.eval.task}: {log.status}" for log in logs if log.status != "success"]
    problems = failed_runs + check_thresholds(summary, min_conclusive=min_conclusive, min_rates=min_rates)
    read = {s.file.eval_name if s.file else key for key, s in summary.items()}
    # A log with no run in it, because the cost cap came first, was read all the same. The cap's own problem covers it.
    read |= {log.eval.metadata["eval_name"] for log in core_logs if unmade_runs(log)}
    problems += [f"{name}: no conclusive runs: no log of its runs was read" for name in expected if name not in read]
    unmade, cap_problems = render_cap_markdown(core_logs)
    problems += cap_problems
    problems += [f"{log.eval.task}: its log says it succeeded but holds no run, so nothing was tested; run it again" for log in core_logs if _empty(log)]
    problems += [stopped] if stopped else []

    report = render_markdown(summary)
    errored = render_errored_markdown(core_logs)
    report += f"\n{errored}" if errored else ""
    cost = render_cost_markdown(logs)
    report += f"\n{cost}" if cost else ""
    if ifeval_logs:
        report += "\n" + render_ifevalcode_markdown(ifeval_logs)
    if harbor_logs:
        report += "\n" + render_harbor_markdown(harbor_logs)
    if not_run:
        report += "\n## Not run for this target\n\n" + "".join(f"- {code(path)}: {plain(why)}\n" for path, why in not_run.items())
    if left_out:
        report += "\n## Left out by --only\n\n" + "".join(f"- {code(path)}\n" for path in left_out)
    if unmade:
        report += f"\n{unmade}"
    try:
        improvements = improvement_report(core_logs, min_conclusive, records)
    except Exception as error:  # anything at all: the section advises, so a fault in it costs neither report nor gate
        improvements = improvement_failed(error)
    report += f"\n{improvements}" if improvements else ""
    sent = render_capture_markdown(core_logs)
    report += f"\n{sent}" if sent else ""
    report += "\n" + render_asset_provenance_markdown(logs)
    header = render_header(logs, evals_path, min_rates)
    if min_conclusive != MIN_CONCLUSIVE:
        header += f"Minimum conclusive share for this run: {min_conclusive:g} (default {MIN_CONCLUSIVE:g}).\n\n"
    report = f"Target: {code(target)} · Model: {code(model)}\n\n" + render_hooks_left_out(logs) + render_ignored_by_kilo(logs) + header + report
    if problems:
        report += "\n## Problems\n\n" + "\n".join(f"- {plain(p)}" for p in problems) + "\n"
    return printable(report), problems


def report_file(report: str, results_dir: str | Path, model: str, target: str) -> Path:
    """Write `report` to results_dir as <target>_<model>_<timestamp>.md, making the folder if need be, and return its path.

    Raises:
        OSError: the folder or the file can't be written.
    """
    timestamp = f"{datetime.now():%Y-%m-%dT%H-%M-%S}"
    out = Path(results_dir) / result_filename(timestamp, model, filename_model(target))  # a log read back can name any target
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report, encoding="utf-8")
    return out


def _empty(log: object) -> bool:
    """Whether an eval file's log says it succeeded and holds no run, though no cost cap left its runs unmade.

    Inspect writes no such log, so its runs were taken out or it isn't a
    whole one. A log that only lost some of them isn't noticed. Nor is an empty one
    from before logs named their eval file, which holds nothing to gate.
    """
    return "eval_file" in (log.eval.metadata or {}) and log.status == "success" and not log.samples and not unmade_runs(log)


def _benchmark(task: str) -> bool:
    """True for an IFEvalCode or Harbor task, which the report shows in tables of their own."""
    return task.startswith(("ifevalcode_", "bigcodebench_hard_complete_"))


def filename_model(model: str) -> str:
    """The model's last segment as a file-name part: my-proxy/GPT 6 Luna -> gpt-6-luna."""
    model_name = model.rpartition("/")[2]
    return re.sub(r"[^A-Za-z0-9._-]+", "-", model_name).strip(".-_").lower() or "model"


def result_filename(timestamp: str, model: str, target: str | None = None) -> str:
    """The report's file name: <target>_<model>_<timestamp>.md, without the target if there is none."""
    prefix = f"{target}_" if target else ""
    return f"{prefix}{filename_model(model)}_{timestamp}.md"


def min_rates(p: argparse.ArgumentParser, given: list[str]) -> dict[str, float]:
    """--min-rate's CHECK=VALUE pairs as check -> rate; exits through `p` on one that isn't a registered check and a rate."""
    checks = registry()
    rates = {}
    for pair in given:
        name, equals, value = pair.partition("=")
        if not equals:
            p.error(f"--min-rate takes CHECK=VALUE, got {pair!r}")
        if name not in checks:
            p.error(f"--min-rate names no registered check {name!r}; the checks are {', '.join(sorted(checks))}")
        if name in rates:
            p.error(f"--min-rate gives {name} twice")
        try:
            rates[name] = rate(value)
        except argparse.ArgumentTypeError:
            p.error(f"--min-rate needs a number from 0 to 1 for {name}, got {value!r}")
    return rates


def runs_at_once(text: str) -> int | str:
    """An argparse type for --max-samples: a whole number, or AUTO."""
    if text == AUTO:
        return AUTO
    try:
        return int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} isn't a whole number or {AUTO!r}") from None


def dollars(text: str) -> float:
    """--max-cost-usd's value: a number of US dollars above 0.

    Raises:
        argparse.ArgumentTypeError: anything else, nan and infinity included, which no cost would ever reach.
    """
    try:
        value = float(text)
    except ValueError:
        value = 0
    if not 0 < value < math.inf:
        raise argparse.ArgumentTypeError(f"needs a number of US dollars above 0, got {text!r}")
    return value


def rate(text: str) -> float:
    """A --min-* value: a number from 0 to 1.

    Raises:
        argparse.ArgumentTypeError: anything else, nan included, which compares
            false to both bounds and so would let every rate through the gate.
    """
    try:
        value = float(text)
    except ValueError:
        value = None
    if value is None or not 0 <= value <= 1:
        raise argparse.ArgumentTypeError(f"needs a number from 0 to 1, got {text!r}")
    return value


if __name__ == "__main__":
    sys.exit(main())
