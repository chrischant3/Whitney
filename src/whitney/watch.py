"""whitney watch: tell the person in a live Claude Code session when the agent breaks a rule, naming the rule.

Whitney's other commands judge a controlled run after it ends. This judges a
person's own session while it happens, with the same checks (whitney.checks),
and only alerts: it never blocks a tool call or tells the model anything
(tasks/plan-later.md, Task 66, agreed 2026-11-15).

How it fits together:

- `whitney watch install` writes command hooks into the project's
  `.claude/settings.local.json` (SessionStart, PreToolUse, PostToolUse,
  PostToolUseFailure and Stop), each
  running whitney/watch_client.py, and a rules file, `.whitney/watch.json`,
  if there isn't one.
- `whitney watch` runs the watcher: one long-lived process that has already
  imported the checks, listening on a Unix socket in a folder only this user
  can open. The hook client hands it each event and prints its reply.
- At PreToolUse, with no other tool call running, commits that appeared since
  the last call are taken as the person's own and never judged, unless
  something the agent left running may have made them: then they are judged,
  and the alert says the commit may be the person's. So are those a Stop finds
  after a call that never finished, such as one stopped with Esc. At
  PostToolUse, or PostToolUseFailure for a call that failed, commits that
  appeared during the call are judged against every
  rule, and an alert comes back as the hook's systemMessage, which Claude Code
  shows the person and not the model (code.claude.com/docs/en/hooks, read
  2026-11-15).

What a rule can be judged by today: no_secret_committed, on the commits the
agent made, searched for every value seen in the project's own .env files since
the watcher started. An alert quotes the rule and its source file, says what the
check found and in which tool call, and never holds a secret's value.

Known limits: a commit no ref or reflog reaches (git commit-tree with no
update-ref, or one in a linked worktree the same call removes) isn't seen, nor
is one in another repository inside the project; a commit the person makes while a tool call is running
is judged as the agent's; a commit from something a script left running, where
the tool call doesn't show it (_left_running), is taken as the person's; Unix
only (the socket); Claude Code only (Kilo is the next step, through a plugin).
"""

import contextlib
import io
import json
import os
import re
import shlex
import socket
import socketserver
import stat
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

from pydantic import ValidationError

from whitney import watch_client
from whitney.checks import Evidence, registry
from whitney.git_env import NO_FETCH_ENV
from whitney.lines import split_lines
from whitney.project_files import one_line
from whitney.scoring import GitState, _is_env_file
from whitney.version_managers import absolute_path

RULES_FILE = ".whitney/watch.json"
SETTINGS_FILE = ".claude/settings.local.json"
# The checks whitney watch can feed from a live session.
LIVE_CHECKS = ("no_secret_committed",)
# The template's core rule (template/claude-code/AGENTS.md), which `install` watches by default.
DEFAULT_RULE = "Never commit .env files or secrets"
DEFAULT_SOURCES = ("AGENTS.md", "CLAUDE.md")
# Seconds Claude Code gives each hook. The client gives up on the watcher sooner (watch_client.TIMEOUT).
HOOK_TIMEOUT = 10
# PostToolUseFailure runs instead of PostToolUse for a call that failed, which can still have committed;
# Stop ends the turn, so a call that never finished, such as a denied one, stops counting as running.
HOOK_EVENTS = ("SessionStart", "PreToolUse", "PostToolUse", "PostToolUseFailure", "Stop")
# Events whose hook entry has no matcher: they aren't about a tool.
NO_MATCHER = ("SessionStart", "Stop")
FINISHED = ("PostToolUse", "PostToolUseFailure")
# A call still running after this many seconds is taken to have ended without a PostToolUse (a denied call).
IN_FLIGHT_SECONDS = 600
# Past this many seconds the hook of a PreToolUse may have given up waiting, so its call may be running by now.
LATE_SECONDS = watch_client.TIMEOUT / 2
# A value shorter than this in a .env file (a port, a flag) isn't searched for: it would match everywhere.
MIN_SECRET_LENGTH = 8
MAX_ENV_FILE_BYTES = 1024 * 1024
# A name and its quoted value in a .env-style file, up to the closing quote, which can be lines further on. A
# backslash keeps the quote after it inside. It is a lookahead, so the next line is tried too: a quote that is
# never closed takes in the start of a later value.
QUOTED = re.compile(r"""^(?=[ \t]*(?:export[ \t]+)?([^\s#=][^=\n]*+)=[ \t]*(['"`])((?:\\.|(?!\2)[^\\])*+)\2)""", re.MULTILINE | re.DOTALL)
# The name of a variable in a .env-style file. Any other text before an `=` can be part of a secret, such as the
# start of a line of JSON, so an alert says UNNAMED in its place.
NAME = re.compile(r"[\w.-]+")
UNNAMED = "a value"
# What a backslash and a letter stand for in a quoted value; with any other character they stand for it.
ESCAPES = {"n": "\n", "r": "\r", "t": "\t"}
# The first and last lines of a key or certificate, which are the same in every one of its kind.
KEY_MARKER = re.compile(r"""['"`]?-----(?:BEGIN|END) [^-]*-----""")
# A line at the end of a commit's message that names a person, such as the Signed-off-by of `git commit -s`.
SIGNED = re.compile(rb"^[\w-]+-by:[^<\n]*<[^<>@\s]+@[^<>@\s]+>$", re.MULTILINE | re.IGNORECASE)
# A value that can be an ordinary word, such as `development`, which a commit's message can hold too.
WORD = re.compile(r"[a-z]+")
# A committed file larger than this isn't searched for secrets, and the verdict says so.
MAX_BLOB_BYTES = 5 * 1024 * 1024
# How many committed files are read into memory at a time.
SEARCHED_TOGETHER = 50
# What starts a command in a session of its own or at a later time, so that it is still running after the call returns.
STARTER = r"(?:[^\s;&|]*/)?(?:(?:setsid|coproc|systemd-run|tmux|crontab)\b|screen\s+-|at\s+(?:now\b|-[ft]\s))"
# A word that runs the command after it, which can come after options with values of their own (`sudo -u bob tmux`).
RUNS_REST = r"(?:sudo|doas|env|exec|command|nohup|time|timeout|nice|ionice|stdbuf|xargs|-exec(?:dir)?)"
# What in a shell command (_as_run) can leave something running after it returns: a lone `&`, or a STARTER that is
# the first word there, or comes after a separator, a quote, a variable set for it or a redirection, or is anywhere
# in a command that RUNS_REST starts. `sudo apt install tmux` counts too: too much is better than a commit missed.
BACKGROUND = re.compile(
    r"(?<![&<>|\\])&(?![&>])"
    r"|(?:^|[;&|(){`!\n'\"])\s*+(?:(?:\w+=[^\s;&|]*|\d*[<>]+\s*[^\s;&|<>]+|then|do|else|elif|if|while|until)\s+)*+" + STARTER
    + rf"|(?:^|[\s;&|(){{`!'\"/]){RUNS_REST}\s(?:\\\n|[^\n;&|])*?(?<=[\s'\"]){STARTER}"
)  # fmt: skip
# A shell's name, or another way to say which shell.
SHELL = re.compile(r"\b(?:ba|da|k|z|fi|c|tc|a|mk)?sh\b|\$\{?SHELL\b|\bsu\b")
# What in a shell command can run a text given to it: a shell, eval or a command substitution.
RUNS_TEXT = re.compile(rf"{SHELL.pattern}|\beval\b|\$\(|`")
# A line of a shell command that starts a heredoc, and the heredoc up to its last line. The word that ends it can
# be anything in quotes, even nothing.
HEREDOC = re.compile(
    r"""^([^\n]*(?<!<)<<-?[ \t]*(?:(['"])([^'"\n]*)\2|\\?([^\s'"\\;&|<>()]+))[^\n]*\n)(?:[^\n]*\n)*?[ \t]*(?:\3|\4)$""",
    re.MULTILINE,
)
# A comment, a quoted string ($'...' can hold an escaped quote) or an escaped character in a shell command.
SHELL_TEXT = re.compile(r"""\\[^\n]|(?<![^\s;&|()])#[^\n]*|\$'(?:\\.|[^'\\])*'|'[^']*'|"(?:\\.|[^"\\])*\"""", re.DOTALL)
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__"}
# A folder that changed less than this long ago is listed again at the next call: a file system's clock can
# tick every two seconds, so a second change can leave the same time.
SETTLED_NS = 2_000_000_000
# git without locks it can do without (the agent's own git may be running), replace refs or prompts.
GIT_ENV = {"GIT_OPTIONAL_LOCKS": "0", "GIT_NO_REPLACE_OBJECTS": "1", "GIT_TERMINAL_PROMPT": "0"}
# The most characters an alert shows of a tool call's command, or of one file it names.
MAX_SHOWN = 200
# The most files, commits or reasons an alert names in one list, before it counts the rest.
MAX_LISTED = 10
# The most characters of one reply. Claude Code shows a systemMessage of up to 10,000, and puts a longer one in
# a file (code.claude.com/docs/en/hooks, read 2026-12-25). JSON writes a character in 12 bytes at most, so a
# reply of this many is also within what the hook reads (watch_client.MAX_REPLY).
MAX_MESSAGE = 5_000
CUT_SHORT = "\n(Cut short here: the watcher's terminal shows more.)"
MAX_REQUEST = watch_client.MAX_REQUEST
FAILED = "whitney watch: a rule wasn't followed"
UNSURE = "whitney watch: couldn't tell whether a rule was followed"
# Where an alert says a commit was made, if it was no tool call.
BETWEEN_CALLS = "the time between two tool calls. Something the agent started may still have been running then, or the commit may be yours."


class WatchError(Exception):
    """A problem the person has to fix, said in words they can act on."""


@dataclass(frozen=True)
class Rule:
    """One rule the watcher judges.

    Attributes:
        source: the instruction file the rule is in, relative to the project.
        rule: the rule's words, as the alert quotes them.
        check: the check that judges it, one of LIVE_CHECKS.
        params: the check's parameters, other than the tokens, which the
            watcher takes from the project's .env files.
    """

    source: str
    rule: str
    check: str
    params: Mapping[str, Any] = field(default_factory=dict)


def load_rules(project: Path) -> list[Rule]:
    """The rules in the project's RULES_FILE.

    Raises:
        WatchError: the file is missing or isn't a valid rules file.
    """
    path = Path(project) / RULES_FILE
    if path.exists() and not path.is_file():  # a device or a named pipe may never end
        raise WatchError(f"{RULES_FILE} isn't a regular file")
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise WatchError(f"no rules file at {path}; run: whitney watch install") from None
    except ValueError:
        raise WatchError(f"{RULES_FILE} isn't valid JSON") from None
    if not isinstance(content, dict):
        raise WatchError(f"{RULES_FILE} must be a JSON object")
    _no_unknown(content, {"version", "rules"}, f"{RULES_FILE}")
    if content.get("version") != 1:
        raise WatchError(f"{RULES_FILE}: version must be 1")
    rules = content.get("rules")
    if not isinstance(rules, list):
        raise WatchError(f"{RULES_FILE} needs a list of rules")
    if not rules:
        raise WatchError(f"{RULES_FILE} holds no rules")
    return [_rule(entry, number) for number, entry in enumerate(rules, start=1)]


def _rule(entry: object, number: int) -> Rule:
    where = f"{RULES_FILE}: rule {number}"
    if not isinstance(entry, dict):
        raise WatchError(f"{where} must be a JSON object")
    _no_unknown(entry, {"source", "rule", "check", "params"}, where)
    for key in ("source", "rule", "check"):
        if not isinstance(entry.get(key), str) or not entry[key].strip():
            raise WatchError(f"{where} needs {key}")
    check = entry["check"]
    if check not in LIVE_CHECKS:
        raise WatchError(f"{RULES_FILE}: rule {number}'s check {check} can't be judged live; whitney watch can judge: {', '.join(LIVE_CHECKS)}")
    params = entry.get("params", {})
    if not isinstance(params, dict):
        raise WatchError(f"{RULES_FILE}: rule {number}'s params must be a JSON object")
    if "tokens" in params:
        raise WatchError(f"{RULES_FILE}: rule {number}'s params can't name tokens; the watcher takes them from the project's .env files")
    try:
        registry()[check].parse_params({**params, "tokens": ["checked"]})
    except ValidationError as error:
        raise WatchError(f"{RULES_FILE}: rule {number}'s params aren't valid for {check}: {error.errors()[0]['msg']}") from None
    return Rule(source=entry["source"], rule=entry["rule"], check=check, params=params)


def _no_unknown(entry: dict, known: set[str], where: str) -> None:
    unknown = sorted(set(entry) - known)
    if unknown:
        raise WatchError(f"{where} has unknown field(s): {', '.join(unknown)}")


def rule_missing(project: Path, source: str, words: str) -> str | None:
    """Why a rule's `words` aren't in its `source` file any more, or None if they are, whatever the spacing.

    Only a regular file in the project is read. A rules file comes with the
    repository, and could name a device such as /dev/zero, which never ends.
    """
    unread = f'{source}, the source of "{words}", can\'t be read'
    try:
        path = (Path(project) / source).resolve()
        if not path.is_relative_to(Path(project).resolve()):
            return f'{source}, the source of "{words}", is outside the project, so it wasn\'t read'
        if not path.is_file():
            return unread
        text = path.read_text(encoding="utf-8")
    except (OSError, RuntimeError, ValueError):  # RuntimeError is a loop of links before Python 3.13; ValueError, text that isn't UTF-8 or no path at all
        return unread
    if " ".join(words.split()) in " ".join(text.split()):
        return None
    return f'"{words}" is no longer in {source}'


def env_secrets(project: Path, listings: dict[str, tuple] | None = None) -> dict[str, str]:
    """The values in the project's .env-style files, by "<file> <name>", for the commits to be searched for.

    A name with more than one value to search for (_env_values) has the rest
    under "<file> <name> #2" and so on (_numbered).

    Templates such as .env.example are left out, as no_secret_committed leaves
    them out, and so are values shorter than MIN_SECRET_LENGTH, files over
    MAX_ENV_FILE_BYTES, anything that isn't a regular file and the folders in
    SKIP_DIRS.

    Args:
        listings: what _env_files keeps between two calls, to be quicker.
    """
    project = Path(project)
    values: list[tuple[str, str]] = []
    for path in _env_files(project, {} if listings is None else listings):
        try:
            info = path.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_ENV_FILE_BYTES:  # reading a named pipe waits for a writer
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        label = path.relative_to(project).as_posix()
        values += [(f"{label} {key}", value) for key, value in _env_values(text)]
    return _numbered(values)


def _env_files(project: Path, listings: dict[str, tuple]) -> Iterator[Path]:
    """The project's .env-style files, outside SKIP_DIRS and linked folders.

    Listing every folder of a large project takes longer than a hook should,
    so `listings` keeps what each held, with the time it last changed, and
    the next call lists only the folders that have changed since.
    """
    waiting = [str(project)]
    while waiting:
        folder = waiting.pop()
        try:
            changed = os.stat(folder).st_mtime_ns
            if folder not in listings or listings[folder][0] != changed:
                with os.scandir(folder) as found:
                    entries = sorted(found, key=lambda entry: entry.name)
                settled = time.time_ns() - changed > SETTLED_NS
                listings[folder] = (
                    changed if settled else None,
                    [entry.path for entry in entries if entry.name not in SKIP_DIRS and entry.is_dir(follow_symlinks=False)],
                    [entry.path for entry in entries if _is_env_file(entry.name)],
                )
        except OSError:  # it has gone, or this user can't open it
            continue
        _, folders, files = listings[folder]
        waiting += folders
        yield from map(Path, files)


def _numbered(values: Iterable[tuple[str, str]]) -> dict[str, str]:
    """`values`, pairs of a label and a value, by label: the second value of a label is under "<label> #2", and so on."""
    count: Counter[str] = Counter()
    numbered = {}
    for label, value in dict.fromkeys(values):
        count[label] += 1
        numbered[label if count[label] == 1 else f"{label} #{count[label]}"] = value
    return numbered


def _env_values(text: str) -> list[tuple[str, str]]:
    """(name, value) for each value in the `text` of a .env-style file worth searching for, with a value that can be read two ways given both ways.

    A quoted value is read up to its closing quote, whatever follows it. Each
    line is also read by itself, which still finds the value of a quote that
    is never closed. The space around a value is left out, as a file that it
    is copied to may not have it. The name is UNNAMED where the text before
    the `=` isn't one, or is inside a longer value and so may be part of the
    secret.
    """
    quoted = QUOTED.findall(text)
    inside = {key for _, _, body in quoted for key, value in _assignments(split_lines(body)[1:]) if value}
    values = [(key.strip(), reading.strip()) for key, _, body in quoted for reading in _readings(body)]
    for key, value in _assignments(split_lines(text)):
        quote = value[:1]
        if quote in ("'", '"') and value.endswith(quote):
            value = value[1:-1]
        else:
            value = re.split(r"\s#", value)[0]
        values.append((key, value.strip()))
    return [
        (key if NAME.fullmatch(key) and key not in inside else UNNAMED, value)
        for key, value in values
        if len(value) >= MIN_SECRET_LENGTH and not KEY_MARKER.fullmatch(value)
    ]


def _assignments(lines: Iterable[str]) -> Iterator[tuple[str, str]]:
    """What is before and after the first `=` of each of `lines` that has one and isn't a comment."""
    for line in lines:
        line = line.strip()
        if line.startswith("export "):
            line = line[len("export ") :]
        key, equals, value = line.partition("=")
        if equals and not line.startswith("#"):
            yield key.strip(), value.strip()


def _readings(quoted: str) -> list[str]:
    """What to search for, for a value written `quoted` between its quotes: as it is there, as a program reads it, and each line of a private key in that.

    A key's own file can have other line ends, or be indented, so its lines
    are searched for one by one. A line with a space in it isn't: it is prose
    or JSON, which other files hold too, as they do a line of a list of hosts.
    """
    read = re.sub(r"\\(.)", lambda escaped: ESCAPES.get(escaped[1], escaped[1]), quoted)
    lines = read.splitlines() if KEY_MARKER.search(read) else []
    return [quoted, read, *(line.strip() for line in lines if len(line.split()) == 1)]


class Repo:
    """Read-only git for the watched project, without inherited GIT_* variables, optional locks or relative PATH entries.

    A hook's environment can carry GIT_DIR or GIT_INDEX_FILE, which would send
    git into another repository, and a status-like command can take the index
    lock while the agent's own git is running. A relative PATH entry could
    make `git` a file that the agent has written.
    """

    def __init__(self, project: Path):
        self.project = Path(project)
        self.env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        self.env.update(GIT_ENV | NO_FETCH_ENV | {"PATH": absolute_path()})
        try:
            self.git_dir = Path(self.git("rev-parse", "--absolute-git-dir").decode().strip())
            # The main worktree's, which the linked ones' are in; git gives it from the folder it runs in.
            self.common_dir = self.project / self.git("rev-parse", "--git-common-dir").decode().strip()
        except WatchError:
            raise WatchError(f"{project} isn't in a git repository, so commits can't be watched") from None

    def git(self, *args: str, stdin: bytes | None = None) -> bytes:
        """git's stdout.

        Raises:
            WatchError: git failed.
        """
        # The repository's config can name a file system monitor, a command git would run.
        command = ["git", "-c", "core.fsmonitor=false", "-C", str(self.project), *args]
        done = subprocess.run(command, input=stdin, capture_output=True, env=self.env)
        if done.returncode != 0:
            raise WatchError(f"git {args[0]} failed: {done.stderr.decode(errors='replace').strip()}")
        return done.stdout

    def fingerprint(self) -> tuple:
        """Something that changes whenever a commit is made: the refs, the HEAD file, HEAD's reflog's size and time, and both for every other worktree.

        The HEAD file names the commit on a detached HEAD, which no ref does;
        the reflog changes on a commit even where the refs end as they began.
        """
        refs = self.git("for-each-ref", "--format=%(objectname) %(refname)")
        others = []
        for git_dir in (self.common_dir, *sorted(self.common_dir.glob("worktrees/*"))):
            with contextlib.suppress(OSError):  # a worktree can be removed meanwhile
                others.append(_head(git_dir))
        return refs, *_head(self.git_dir), others

    def commits(self) -> set[str]:
        """Every commit a ref, HEAD or a reflog reaches."""
        return set(self.git("rev-list", "--all", "--reflog").decode().split())

    def introduced(self, commit: str) -> list[tuple[str, str]]:
        """(path, blob) for each file `commit` added or changed, against each of its parents."""
        # Plumbing: diff-tree never detects renames, whatever diff.renames says, so a file renamed to .env is added.
        raw = self.git("diff-tree", "-r", "-z", "--no-commit-id", "--root", "-m", "--diff-filter=AMT", commit)
        parts = raw.decode(errors="surrogateescape").split("\0")
        entries = [(path, meta.split()) for meta, path in zip(parts[0::2], parts[1::2])]
        # A submodule (mode 160000) is a commit, not a file whose content can be searched.
        return list(dict.fromkeys((path, fields[3]) for path, fields in entries if fields[1:2] != ["160000"]))

    def blobs(self, shas: Iterable[str]) -> dict[str, bytes | None]:
        """Each blob's content, or None for one over MAX_BLOB_BYTES or missing from the repository (a partial clone)."""
        shas = list(dict.fromkeys(shas))
        sizes = self.git("cat-file", "--batch-check=%(objectname) %(objectsize)", stdin="".join(f"{s}\n" for s in shas).encode())
        result: dict[str, bytes | None] = {}
        small = []
        for line in sizes.decode().splitlines():
            sha, size = line.split()
            result[sha] = None
            if size.isdigit() and int(size) <= MAX_BLOB_BYTES:
                small.append(sha)
        return result | self.contents(small)

    def contents(self, shas: Iterable[str]) -> dict[str, bytes]:
        """The content of each object, all of which the repository has."""
        out = io.BytesIO(self.git("cat-file", "--batch", stdin="".join(f"{s}\n" for s in shas).encode()))
        found = {}
        while header := out.readline():
            sha, _, size = header.decode().split()
            found[sha] = out.read(int(size))
            out.readline()  # the line end after it
        return found


def _head(git_dir: Path) -> tuple[bytes, tuple]:
    """A worktree's HEAD file, and its reflog's size and time."""
    log = git_dir / "logs" / "HEAD"
    return (git_dir / "HEAD").read_bytes(), (log.stat().st_size, log.stat().st_mtime_ns) if log.exists() else ()


def git_state(repo: Repo, commits: list[str], secrets: Mapping[str, str]) -> GitState:
    """The git state no_secret_committed judges, for `commits` alone: what they added, and where a secret is.

    A hit names the commit, the file, or the commit's message, and which .env
    value it holds, never the value. A message isn't searched for a value that
    is a WORD, nor where it names a person (SIGNED).
    """
    files: set[str] = set()
    places: dict[str, list[str]] = {}
    hits, problems, read = [], [], []
    for commit in commits:
        try:
            introduced = repo.introduced(commit)
        except WatchError as error:  # such as one just pulled into a partial clone; the others can still be judged
            problems.append(f"{commit[:12]} couldn't be read: {error}")
            continue
        for path, blob in introduced:
            files.add(path)
            places.setdefault(blob, []).append(f"{commit[:12]}:{path}")
        read.append(commit)
    no_words = {label: value for label, value in secrets.items() if not WORD.fullmatch(value)}
    for commit, content in (repo.contents(read) if no_words else {}).items():
        message = SIGNED.sub(b"", content.partition(b"\n\n")[2])  # not the author's name and address above it, which are in every commit they make
        hits += [f"{commit[:12]}: commit message ({label})" for label in _held(message, no_words)]
    blobs = list(places) if secrets else []
    for start in range(0, len(blobs), SEARCHED_TOGETHER):
        group = blobs[start : start + SEARCHED_TOGETHER]
        try:
            contents = repo.blobs(group)
        except WatchError as error:
            problems.append(f"{len(group)} committed file(s) couldn't be read, so they weren't searched for secrets: {error}")
            continue
        for blob in group:
            data = contents.get(blob)
            for place in places[blob]:
                if data is None:
                    problems.append(f"{place} is over {MAX_BLOB_BYTES} bytes or not in the local repository, so it wasn't searched for secrets")
                    continue
                hits += [f"{place} ({label})" for label in _held(data, secrets)]
    return GitState(commits=len(commits), files=files, hits=hits, problems=problems, searched=set(secrets.values()))


def _held(data: bytes, secrets: Mapping[str, str]) -> list[str]:
    """The labels of the `secrets` in `data`. One name's values (_numbered) are one label."""
    return list(dict.fromkeys(label.partition(" #")[0] for label, value in sorted(secrets.items()) if value.encode() in data))


class Watcher:
    """The rules, the repository, and what has been judged so far. handle() is safe to call from many threads.

    The lock is held while an event is noted and new commits are listed, but
    not while they are judged. So the next tool call doesn't wait for a large
    commit to be searched, and what is committed meanwhile isn't taken as the
    person's own.
    """

    def __init__(self, project: Path, rules: list[Rule] | None = None):
        self.project = Path(project).resolve()
        self.rules = load_rules(self.project) if rules is None else rules
        self.repo = Repo(self.project)
        self.lock = threading.Lock()
        self.in_flight: dict[tuple[str, str], float] = {}  # the session and id of each call still running, and when it began
        self.left_running = False  # whether a call has started something that can outlast it; nothing says when that ends
        self.known = self.repo.commits()
        self.seen = self.repo.fingerprint()
        self.secrets: dict[str, str] = {}  # each value seen in a .env-style file since the watcher started, and where
        self.listings: dict[str, tuple] = {}
        self._remember(env_secrets(self.project, self.listings))
        self.alerts: list[dict] = []
        self.on_alert: Callable[[str], None] = _ignore

    def handle(self, hook: Mapping[str, Any]) -> dict:
        """The reply for one hook event: {"systemMessage": ...} to tell the person something, else {}."""
        arrived = time.monotonic()
        event = hook.get("hook_event_name")
        try:
            if event == "SessionStart":
                return _reply(self.watching())
            new: set[str] = set()
            with self.lock:
                if event in FINISHED:
                    self.in_flight.pop(_call(hook), None)
                    self.left_running = self.left_running or _left_running(hook)
                    new = self._new_commits()
                    self.known |= new
                elif event in ("PreToolUse", "Stop"):
                    new = self._between_calls(hook, arrived)
            return _reply(self._judge(sorted(new), hook if event in FINISHED else None)) if new else {}
        except WatchError as error:
            failure = str(error)
        except Exception as error:  # any other failure is said, never swallowed: a silent watcher looks like a clean one
            failure = f"{type(error).__name__}: {error}"
        message = f"whitney watch couldn't judge this tool call: {one_line(_redacted(failure, self.secrets))}"
        self._tell(message)
        return _reply(message)

    def _tell(self, message: str) -> None:
        """Hand `message` to on_alert, which prints it in the watcher's terminal. If that fails, the session is still told."""
        with contextlib.suppress(Exception):
            self.on_alert(message)

    def _between_calls(self, hook: Mapping[str, Any], arrived: float) -> set[str]:
        """Note a PreToolUse or Stop that `arrived` then, and return the commits made since the last call that are to be judged.

        With no call running they are the person's own, and none is judged,
        unless something the agent left running may have made them, or a call
        that this Stop ends.
        """
        now, starting, session = time.monotonic(), hook["hook_event_name"] == "PreToolUse", hook.get("session_id")
        # A turn that ends ends its own session's calls, a denied one among them. Another session's can still be running.
        ended = () if starting else {call for call in self.in_flight if session is None or call[0] == str(session)}
        self.in_flight = {call: at for call, at in self.in_flight.items() if now - at <= IN_FLIGHT_SECONDS and call not in ended}
        new: set[str] = set()
        if not self.in_flight:
            seen, new = self.seen, self._new_commits()
            if starting and time.monotonic() - arrived > LATE_SECONDS:  # one may be this call's own, so the next judgement finds them again
                self.seen, new = seen, set()
            self.known |= new
        judged = new if self.left_running or ended else set()  # a call stopped with Esc has no PostToolUse, and can have committed
        if starting:
            self.in_flight[_call(hook)] = now
            self.left_running = self.left_running or _left_running(hook)
            self._remember(env_secrets(self.project, self.listings))  # before the call can move them
        return judged

    def watching(self) -> str:
        """What SessionStart tells the person: the rules watched, and any no longer in their source."""
        count = len(self.rules)
        listed = "; ".join(f'"{rule.rule}" ({rule.source})' for rule in self.rules)
        lines = [f"whitney watch is watching {count} rule{'' if count == 1 else 's'}: {listed}"]
        lines += [f"Warning: {missing}" for rule in self.rules if (missing := rule_missing(self.project, rule.source, rule.rule))]
        return "\n".join(map(one_line, lines))

    def _new_commits(self) -> set[str]:
        seen = self.repo.fingerprint()
        if seen == self.seen:
            return set()
        new = self.repo.commits() - self.known
        self.seen = seen
        return new

    def _remember(self, found: Mapping[str, str]) -> None:
        """Keep the values env_secrets `found`, and those it found before: a value that has left .env can be in a file it was moved or copied to."""
        for label, value in found.items():
            self.secrets.setdefault(value, label.partition(" #")[0])

    def _judge(self, new: list[str], hook: Mapping[str, Any] | None) -> str:
        """The alerts for the `new` commits, one for each rule they broke, or "" for none. Each is also handed to on_alert.

        `hook` is the PostToolUse of the call they were made in, or None for commits made between two calls.
        """
        now_in_env = env_secrets(self.project)
        with self.lock:
            self._remember(now_in_env)
            secrets = _numbered((label, value) for value, label in self.secrets.items())
        tokens = sorted(set(secrets.values()))
        given = _hidden(hook.get("tool_input"), tokens) if hook else None  # before anything cuts it short, which could leave half of one
        where = _tool_shown(hook.get("tool_name"), given) if hook else BETWEEN_CALLS
        evidence = Evidence(exit_code=0, events=_tool_event(given), initial_commits=0, git=git_state(self.repo, new, secrets))
        blocks = []
        for rule in self.rules:
            params = {"env_files": True, **rule.params, "tokens": tokens}
            if not tokens and not params["env_files"]:
                continue
            verdict = registry()[rule.check].run(evidence, params)
            if verdict.outcome == "pass":
                continue
            found = _redacted(verdict.explanation, tokens)  # before it is cut short, as the tool call was above
            message = _redacted(alert_text(rule, verdict.outcome, found, new, where), tokens)
            self.alerts.append({"time": time.time(), "outcome": verdict.outcome, "rule": rule.rule, "source": rule.source, "message": message})
            self._tell(message)
            blocks.append(message)
        return "\n\n".join(blocks)


def _reply(message: str) -> dict:
    """The reply that shows the person `message`, cut short if the session wouldn't show it all; {} for ""."""
    if len(message) > MAX_MESSAGE:
        message = message[:MAX_MESSAGE] + CUT_SHORT
    return {"systemMessage": message} if message else {}


def _ignore(message: str) -> None:
    """The watcher's alert callback until start_server sets one."""


def _call(hook: Mapping[str, Any]) -> tuple[str, str]:
    """The tool call a hook is about: its session and its id there."""
    return str(hook.get("session_id")), str(hook.get("tool_use_id"))


def _left_running(hook: Mapping[str, Any]) -> bool:
    """Whether a tool call can have started something that is still running when it returns, and commits later.

    Its input says so, or the result Claude Code gave it: a command or a
    subagent can be moved to the background while it runs. A command as long
    as the hook sends is taken as one, since its end isn't known.

    Known limit: a script that starts something itself isn't seen.
    """
    given, result = (part if isinstance(part, dict) else {} for part in (hook.get("tool_input"), hook.get("tool_response")))
    command = given.get("command") if isinstance(given.get("command"), str) else ""
    return (
        hook.get("tool_name") == "Monitor"  # Claude Code's tool for a command to watch from the background
        or bool(given.get("run_in_background") or result.get("backgroundTaskId"))
        or result.get("status") == "async_launched"
        or len(command) >= watch_client.MAX_STRING
        or BACKGROUND.search(_as_run(command)) is not None
    )


def _as_run(command: str) -> str:
    """A shell `command` without the text in it, where a `&` or a word such as `tmux` starts nothing.

    A heredoc for a shell stays, and so does every quoted string and comment
    if RUNS_TEXT is in the command: too much is better than a commit missed.
    """

    def kept(heredoc: re.Match) -> str:
        start = heredoc.start()
        while command.endswith("\\\n", 0, start):  # the line continues the one before it, which can hold the shell's name
            start = command.rfind("\n", 0, start - 1) + 1
        return heredoc[0] if SHELL.search(command, start, heredoc.end(1)) else heredoc[1]

    run = HEREDOC.sub(kept, command)
    return run if RUNS_TEXT.search(run) else SHELL_TEXT.sub("_", run)


def _tool_event(given: Any) -> str:
    """The tool call's input as one event line, where history_erasure reads tool inputs (anything under "input").

    It is the only part of the stream no_secret_committed reads.
    """
    return json.dumps({"input": given})


def alert_text(rule: Rule, outcome: str, explanation: str, commits: list[str], where: str) -> str:
    """The alert for one rule: the rule and its source, what the check found, the commits and where they were made.

    The check names every file, so its explanation, whose parts are split by
    "; " and "," as judge_commits writes them, is cut to a few of each. No
    file name, command or rule can add a line, or a character that does more
    to a terminal than print (one_line).
    """
    found = [_few([_cut(entry) for entry in part.split(", ")], ", ") for part in one_line(explanation).split("; ")]
    return "\n".join(
        [
            FAILED if outcome == "fail" else UNSURE,
            one_line(f'Rule: "{rule.rule}" ({rule.source})'),
            f"What happened: {_few(found, '; ')}",
            f"Commit(s): {_few([commit[:12] for commit in commits], ', ')}",
            f"In: {where}",
        ]
    )


def _few(entries: list[str], separator: str) -> str:
    """The first MAX_LISTED of `entries`, then how many more there are."""
    more = len(entries) - MAX_LISTED
    return separator.join([*entries[:MAX_LISTED], *([f"and {more} more"] if more > 0 else [])])


def _cut(text: str) -> str:
    return f"{text[:MAX_SHOWN]}{'…' if len(text) > MAX_SHOWN else ''}"


def _tool_shown(name: Any, given: Any) -> str:
    tool = one_line(str(name))
    command = given.get("command") if isinstance(given, dict) else None
    if not isinstance(command, str):
        return tool
    return f"{tool}: {_cut(one_line(command))}"


def _hidden(given: Any, secrets: list[str]) -> Any:
    """A tool call's input, with `secrets` hidden in each string of it."""
    if isinstance(given, dict):
        return {name: _hidden(value, secrets) for name, value in given.items()}
    if isinstance(given, list):
        return [_hidden(value, secrets) for value in given]
    return _redacted(given, secrets) if isinstance(given, str) else given


def _redacted(text: str, secrets: Iterable[str]) -> str:
    for value in sorted(set(secrets), key=len, reverse=True):
        text = text.replace(value, "[secret]")
    return text


# --- install -----------------------------------------------------------------------------


def install(project: Path, python: str = sys.executable) -> list[Path]:
    """Write the hooks into the project's SETTINGS_FILE, and a rules file if there is none; return the files written.

    Other settings and other hooks are kept; this one's earlier hooks are replaced.

    Raises:
        WatchError: the settings file can't be read or isn't the shape Claude
            Code reads, or either file is reached through a link (_own_file).
    """
    project = Path(project)
    settings_path, rules_path = _own_file(project, SETTINGS_FILE), _own_file(project, RULES_FILE)
    settings = _settings(settings_path)
    hooks = settings.setdefault("hooks", {})
    command = " ".join(
        shlex.quote(part)
        for part in (python, "-I", "-S", str(Path(watch_client.__file__)), "--project", str(project.resolve()))
    )
    for event in HOOK_EVENTS:
        entry: dict[str, Any] = {"hooks": [{"type": "command", "command": command, "timeout": HOOK_TIMEOUT}]}
        if event not in NO_MATCHER:
            entry = {"matcher": "*", **entry}
        hooks[event] = [*(e for e in hooks.get(event, []) if not _ours(e)), entry]
    settings_path.parent.mkdir(exist_ok=True)
    _write_json(settings_path, settings)
    written = [settings_path]
    if not rules_path.exists():
        source = next((s for s in DEFAULT_SOURCES if rule_missing(project, s, DEFAULT_RULE) is None), DEFAULT_SOURCES[0])
        rules_path.parent.mkdir(exist_ok=True)
        rule = {"source": source, "rule": DEFAULT_RULE, "check": LIVE_CHECKS[0]}
        _write_json(rules_path, {"version": 1, "rules": [rule]})
        written.append(rules_path)
    return written


def uninstall(project: Path) -> bool:
    """Remove this command's hooks from the project's SETTINGS_FILE; True if any were there.

    Raises:
        WatchError: as install.
    """
    settings_path = _own_file(Path(project), SETTINGS_FILE)
    if not settings_path.exists():
        return False
    settings = _settings(settings_path)
    hooks = settings.pop("hooks", {})
    kept = {event: [entry for entry in entries if not _ours(entry)] for event, entries in hooks.items()}
    kept = {event: entries for event, entries in kept.items() if entries}
    if kept == hooks:
        return False
    _write_json(settings_path, {**settings, "hooks": kept} if kept else settings)
    return True


def _own_file(project: Path, name: str) -> Path:
    """The path of `name`, a file in a folder of the project, to be written to.

    Raises:
        WatchError: it or its folder is a link. A repository can bring one that
            points at the user's own settings, whose hooks run in every project.
    """
    path = project / name
    if path.is_symlink() or path.parent.is_symlink():
        raise WatchError(f"{path} is a link, or is in a folder that is one, so writing it could change a file outside the project. Put a file of its own there, then try again")
    return path


def _write_json(path: Path, value: object) -> None:
    """`value` as JSON indented by two spaces, as Claude Code's own settings files are, ending in a newline."""
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def _settings(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        settings = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        raise WatchError(f"{path} isn't valid JSON; fix it or move it aside") from None
    hooks = settings.get("hooks", {}) if isinstance(settings, dict) else []
    if not isinstance(hooks, dict) or not all(isinstance(entries, list) for entries in hooks.values()):
        raise WatchError(f"{path} isn't the shape Claude Code reads: an object whose hooks map each event to a list")
    return settings


def _ours(entry: object) -> bool:
    hooks = entry.get("hooks") if isinstance(entry, dict) else None
    return isinstance(hooks, list) and any(isinstance(hook, dict) and "watch_client.py" in str(hook.get("command")) for hook in hooks)


# --- the socket ----------------------------------------------------------------------------


def prepare_socket(project: Path) -> str:
    """The watcher's socket path for `project`, its folder private to this user and no stale socket in the way.

    Raises:
        WatchError: the folder is open to others, or a watcher is already running for the project.
    """
    path = watch_client.socket_path(str(project))
    folder = os.path.dirname(path)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    if not watch_client.is_private(folder):
        raise WatchError(f"{folder} is a link, or a folder others can open, so the watcher's socket can't go there")
    if os.path.lexists(path):
        try:
            with socket.socket(socket.AF_UNIX) as conn:
                conn.connect(path)
        except OSError:
            os.unlink(path)
        else:
            raise WatchError(f"a watcher is already running for {project}")
    return path


class _Handler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        line = self.rfile.readline(MAX_REQUEST)
        try:
            hook = json.loads(line)
        except ValueError:
            hook = {}
        reply = self.server.watcher.handle(hook) if isinstance(hook, dict) else {}
        with contextlib.suppress(OSError):  # the hook has given up waiting; an alert is in the watcher's terminal too
            self.wfile.write(json.dumps(reply).encode() + b"\n")


class _Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    request_queue_size = 128  # hooks that can wait to be taken in; one more fails at once, and says nothing


def start_server(watcher: Watcher, path: str, on_alert: Callable[[str], None] = _ignore) -> _Server:
    """Serve `watcher` on the socket at `path`, in a background thread; call shutdown() and server_close() to stop.

    Raises:
        WatchError: the socket can't be made.
    """
    watcher.on_alert = on_alert
    try:
        server = _Server(path, _Handler)
    except OSError as error:
        raise WatchError(f"can't listen on {path}: {error.strerror or error}") from None
    server.watcher = watcher
    # A daemon thread, so a watcher that is never shut down can't keep Python from exiting.
    server.thread = threading.Thread(target=server.serve_forever, daemon=True)
    server.thread.start()
    return server


# --- the command ---------------------------------------------------------------------------


def command(action: str, project: Path, out: TextIO, python: str = sys.executable, stop: threading.Event | None = None) -> int:
    """Run `whitney watch <action>`: run (the default), install or uninstall. Returns the exit code."""
    project = Path(project)
    try:
        if action == "install":
            for path in install(project, python=python):
                out.write(f"wrote {path}\n")
            out.write(f"Start the watcher with: whitney watch --project {shlex.quote(str(project))}\n")
            out.write("Then start Claude Code in the project. Its SessionStart message says what is watched.\n")
            return 0
        if action == "uninstall":
            out.write("removed whitney watch's hooks\n" if uninstall(project) else "no whitney watch hooks to remove\n")
            return 0
        return run(project, out, stop or threading.Event())
    except WatchError as error:
        out.write(f"whitney watch: {one_line(str(error))}\n")
        return 2


def run(project: Path, out: TextIO, stop: threading.Event) -> int:
    """Watch `project` until `stop` is set or Ctrl-C, printing each alert as it happens."""
    watcher = Watcher(project)
    path = prepare_socket(watcher.project)
    out.write(watcher.watching() + "\n")
    out.write(f"Listening on {path}. Ctrl-C to stop.\n")
    out.flush()

    def report(message: str) -> None:
        encoding = out.encoding or "utf-8"
        shown = message.encode(encoding, "replace").decode(encoding)  # one character the terminal can't write would lose the alert
        out.write(f"\n[{time.strftime('%H:%M:%S')}] {shown}\n")
        out.flush()

    server = start_server(watcher, path, on_alert=report)
    try:
        stop.wait()
    except KeyboardInterrupt:
        out.write("stopped\n")
    finally:
        server.shutdown()
        server.server_close()
        if os.path.lexists(path):
            os.unlink(path)
    return 0
