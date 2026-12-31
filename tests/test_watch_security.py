"""Commits that broke a rule and went unreported by whitney watch, and what an alert or a repository could do to its reader.

As in test_watch.py, everything runs on real git repositories in a temporary
folder and needs no model.
"""

import io
import json
import os
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest

from deletes import remove_tree
from test_watch import PASSWORD, RULE_TEXT, SECRET, bash, default_rule, git, project, rules_file, run_tool_call, short_dir, watcher
from whitney import watch, watch_client
from whitney.watch import Rule, Watcher

__all__ = ["project", "short_dir", "watcher"]  # test_watch's fixtures, which pytest finds here by name
SAVE = "git add -A && git commit -q -m wip"
START, END = (f"-----{mark} {'PRIVATE KEY'}-----" for mark in ("BEGIN", "END"))  # in pieces, or gitleaks takes this file for a key
KEY_FILE = f"{START}\nMIIEmadeupmadeupmadeupAAAA\nBBBBmadeupmadeupCCCC\n{END}\n"


def commit_a_file_holding(watcher: Watcher, repo: Path, content: str) -> str:
    """The alert for a call that commits app.cfg alone, holding `content`; "" for none."""
    (repo / "app.cfg").write_bytes(content.encode())
    return run_tool_call(watcher, repo, "git add app.cfg && git commit -q -m wip").get("systemMessage", "")


# --- .env values that are quoted ----------------------------------------------


@pytest.mark.parametrize("line", [
    f'API_KEY="{SECRET}" # production',
    f"API_KEY='{SECRET}' # production",
    f"API_KEY=`{SECRET}` # production",
    f'API_KEY="{SECRET}"# production',
    f'export API_KEY = "{SECRET}" # production',
    f'  API_KEY="{SECRET}"\t# production',
    f'API_KEY="{SECRET}"; export API_KEY',
    f"NOTE=\"it is never closed\nAPI_KEY='{SECRET}' # production",
    f'NOTE="it is never closed\nAPI_KEY="{SECRET}" # production',
    f"API_KEY={SECRET}\t# production",
])  # fmt: skip
def test_a_value_with_a_comment_or_more_after_it_is_searched_for(project, line):
    (project / ".env").write_text(line + "\n")
    rules_file(project, [default_rule()])

    message = commit_a_file_holding(Watcher(project), project, f"key = {SECRET}\n")

    assert "secret found in: " in message and ":app.cfg (.env API_KEY)" in message


def test_a_quoted_value_with_a_comment_after_it_is_hidden_in_the_alert(project):
    (project / ".env").write_text(f'API_KEY="{SECRET}" # production\n')
    rules_file(project, [default_rule()])

    message = run_tool_call(Watcher(project), project, f"echo {SECRET} > k; {SAVE}")["systemMessage"]

    assert "In: Bash: echo [secret] > k" in message
    assert SECRET not in message


@pytest.mark.parametrize("value", [KEY_FILE.strip(), KEY_FILE.strip().replace("\n", "\\n")], ids=["over several lines", "on one line"])
@pytest.mark.parametrize("committed", [KEY_FILE, KEY_FILE.replace("\n", "\r\n"), KEY_FILE.replace("\n", "\n    ")], ids=["as it is", "crlf", "indented"])
def test_a_private_key_in_quotes_is_found_in_a_key_file(project, value, committed):
    (project / ".env").write_text(f'PRIVATE_KEY="{value}"\nOTHER=1\n')
    rules_file(project, [default_rule()])

    message = commit_a_file_holding(Watcher(project), project, committed)

    assert message.count("app.cfg (.env PRIVATE_KEY)") == 1  # once, however many of its lines are there
    assert "madeup" not in message


def test_the_marker_lines_of_a_key_are_no_secret(project):
    """Any other key, or code that writes one, holds the same two lines."""
    (project / ".env").write_text(f'PRIVATE_KEY="{KEY_FILE.strip()}"\nCERT=-----BEGIN CERTIFICATE-----\n')
    rules_file(project, [default_rule()])

    assert commit_a_file_holding(Watcher(project), project, f'START = "{START}"\nCERT = "-----BEGIN CERTIFICATE-----"\n') == ""


def test_a_line_with_a_space_in_a_longer_value_is_not_searched_for_alone(project):
    """A line of JSON such as `"type": "service_account",` is in many files that hold no secret."""
    (project / ".env").write_text('ACCOUNT=\'{\n  "type": "service_account",\n  "id": "made-up-id-1"\n}\'\n')
    rules_file(project, [default_rule()])
    watcher = Watcher(project)

    assert commit_a_file_holding(watcher, project, '{"type": "service_account",\n}\n') == ""
    assert "app.cfg (.env ACCOUNT)" in commit_a_file_holding(watcher, project, '{\n  "type": "service_account",\n  "id": "made-up-id-1"\n}\n')


def test_a_line_of_a_longer_value_that_is_no_key_is_not_searched_for_alone(project):
    """A list of hosts or addresses has lines that many other files hold."""
    (project / ".env").write_text('ALLOWED_HOSTS="\nexample.com\ninternal.corp.example\n"\n')
    rules_file(project, [default_rule()])
    watcher = Watcher(project)

    assert commit_a_file_holding(watcher, project, "see example.com\n") == ""
    assert "app.cfg (.env ALLOWED_HOSTS)" in commit_a_file_holding(watcher, project, "\nexample.com\ninternal.corp.example\n")


@pytest.mark.parametrize("written, committed", [
    (r'"made\"up\\value"', r'made"up\value'),  # as a program reads it from .env
    (r'"made\"up\\value"', r'made\"up\\value'),  # as it is written there
    (r'"made\tupvalue"', "made\tupvalue"),
])  # fmt: skip
def test_a_value_with_a_backslash_in_it_is_searched_for_both_ways(project, written, committed):
    (project / ".env").write_text(f"PASSWORD={written} # production\n")
    rules_file(project, [default_rule()])

    assert "app.cfg (.env PASSWORD)" in commit_a_file_holding(Watcher(project), project, f"{committed}\n")


@pytest.mark.parametrize("quoted", [f"{SECRET} ", f" {SECRET}", f"{SECRET}\\n", f"{SECRET}\n"], ids=["space after", "space before", "line break", "over two lines"])
def test_a_quoted_value_with_space_around_it_is_searched_for_and_hidden_without_it(project, quoted):
    (project / ".env").write_text(f'API_KEY="{quoted}"\n')
    rules_file(project, [default_rule()])
    watcher = Watcher(project)

    assert "app.cfg (.env API_KEY)" in commit_a_file_holding(watcher, project, f"key = '{SECRET}'\n")
    assert SECRET not in run_tool_call(watcher, project, f"echo {SECRET} > k; {SAVE}")["systemMessage"]


@pytest.mark.parametrize("written, committed", [
    (r"'made-up-value\'", "made-up-value\\"),  # a shell takes a backslash between single quotes as it is
    ('"{"key": "made-up-value"}"', '{"key": "made-up-value"}'),
])  # fmt: skip
def test_a_quoted_value_with_an_unusual_end_is_searched_for_up_to_its_last_quote(project, written, committed):
    (project / ".env").write_text(f"PASSWORD={written}\n")
    rules_file(project, [default_rule()])

    assert "app.cfg (.env PASSWORD)" in commit_a_file_holding(Watcher(project), project, f"{committed}\n")


def test_a_name_given_twice_has_both_its_values_searched_for(project):
    (project / ".env").write_text("API_KEY=made-up-first-value\nAPI_KEY=made-up-second-value\n")
    rules_file(project, [default_rule()])
    watcher = Watcher(project)

    for value in ("made-up-first-value", "made-up-second-value"):
        assert "app.cfg (.env API_KEY)" in commit_a_file_holding(watcher, project, value)


def test_a_commented_out_quoted_value_is_no_secret(project):
    (project / ".env").write_text('# API_KEY="commented_out_value"\n')
    assert watch.env_secrets(project) == {}


BASE64 = "bWFkZS11cC1i" * 2  # by parts, so that a scan for keys doesn't take it for one
ACCOUNT_JSON = f'''{{
  "accounts": [{{"id": "prod", "secret": "{BASE64}==", "region": "eu-west-1"}}],
  "db": "postgres://app:hunter2-made-up@db.internal/app?sslmode=verify-full",
  "private_key": "{START}\\nMIIEmadeupmadeupmadeupAAAA\\nBBBBmadeupmadeupCCCC==\\n{END}"
}}'''


@pytest.mark.parametrize("env, committed, shown", [
    (f"ACCOUNT='{ACCOUNT_JSON}'", ACCOUNT_JSON, "ACCOUNT"),
    (f"ACCOUNT='{ACCOUNT_JSON}'", ACCOUNT_JSON.replace("\n", "\r\n"), "a value"),  # only its lines are found
    ("DB: postgres://app:hunter2-made-up@db/app?sslmode=verify-full", "postgres://app:hunter2-made-up@db/app?sslmode=verify-full", "a value"),
    ('KEYS="\nbWFkZS11cC1h=,bWFkZS11cC1i\nbWFkZS11cC1j=,bWFkZS11cC1k\n"', "bWFkZS11cC1h=,bWFkZS11cC1i", "a value"),
    ('KEYS="made-up-1\nbWFkZS11cC1j=,bWFkZS11cC1k"', 'bWFkZS11cC1j=,bWFkZS11cC1k"', "a value"),
    ("KEYS='made-up-1\nbWFkZS11cC1j=\"bWFkZS11cC1k\"'", "bWFkZS11cC1k", "a value"),
])  # fmt: skip
def test_what_is_before_an_equals_sign_in_a_value_is_never_shown(project, env, committed, shown):
    """Each line is read by itself too, and the start of a line of JSON, or of a key, was shown as the variable's name."""
    (project / ".env").write_text(env + "\n")
    rules_file(project, [default_rule()])

    message = commit_a_file_holding(Watcher(project), project, committed)

    assert f"app.cfg (.env {shown})" in message
    for part in ("bWFkZS11cC", "hunter2", "madeup"):
        assert part not in message


@pytest.mark.parametrize("env, name", [
    (f"my.api-key_2={SECRET}", "my.api-key_2"),
    (f"export API_KEY = {SECRET}", "API_KEY"),
    (f"NOTE='two lines,\nand no name'\nAPI_KEY={SECRET}", "API_KEY"),
    (f"NOTE='two lines,\nAPI_KEY='\nAPI_KEY={SECRET}", "API_KEY"),
    (f"API_KEY='{SECRET}=1\nand more'", "API_KEY"),
    (f"={SECRET}", "a value"),
])  # fmt: skip
def test_a_variables_name_is_shown(project, env, name):
    (project / ".env").write_text(env + "\n")
    rules_file(project, [default_rule()])

    assert f"app.cfg (.env {name})" in commit_a_file_holding(Watcher(project), project, f"'{SECRET}=1\nand more")


def test_a_large_env_file_of_quotes_is_read_quickly(project):
    """It is read at each tool call, so no text may take a time that grows with its square."""
    (project / ".env").write_text("A='" + "made-up-line\n" * 60_000)
    (project / ".env.spaces").write_text("A" + " " * 900_000)
    (project / ".env.local").write_text("B='" + "".join(f"made-up-line-{number}\n" for number in range(40_000)) + "'\n")
    started = time.process_time()

    watch.env_secrets(project)

    assert time.process_time() - started < 5


# --- values that leave .env before the commit ------------------------------------


@pytest.mark.parametrize("moved", ["mv .env settings.txt", "cp .env config.ini && rm .env", "cat .env > notes && : > .env"])
def test_a_secret_whose_env_file_is_gone_by_the_commit_still_alerts(watcher, project, moved):
    message = run_tool_call(watcher, project, f"{moved} && {SAVE} # {SECRET}")["systemMessage"]

    assert "secret found in: " in message and "(.env API_KEY)" in message
    assert SECRET not in message


def test_a_secret_moved_in_one_call_and_committed_in_the_next_still_alerts(watcher, project):
    assert run_tool_call(watcher, project, "cp .env config.ini; rm .env", "a") == {}
    assert ":config.ini (.env API_KEY)" in run_tool_call(watcher, project, SAVE, "b")["systemMessage"]


@pytest.mark.parametrize("where", [".env", "services/api/.env.production"])
def test_a_secret_put_in_an_env_file_while_watching_is_known_before_the_next_call(watcher, project, where):
    """The person writes a new key between two calls, and the second moves the file and commits it."""
    run_tool_call(watcher, project, "ls", "a")
    (project / where).parent.mkdir(parents=True, exist_ok=True)
    (project / where).write_text("NEW_KEY=made-up-new-value\n")

    message = run_tool_call(watcher, project, f"mv {where} settings.txt && {SAVE}", "b")["systemMessage"]

    assert f":settings.txt ({where} NEW_KEY)" in message


def test_a_secret_the_call_itself_writes_to_env_is_searched_for(project):
    (project / ".env").unlink()
    rules_file(project, [{**default_rule(), "params": {"env_files": False}}])

    message = run_tool_call(Watcher(project), project, f"echo KEY=made-up-new-value | tee .env > a.txt && {SAVE}")["systemMessage"]

    assert ":a.txt (.env KEY)" in message


def test_a_value_that_was_replaced_in_env_is_still_searched_for(watcher, project):
    (project / ".env").write_text("API_KEY=made-up-new-value\n")
    run_tool_call(watcher, project, "ls", "a")

    for value in (SECRET, "made-up-new-value"):
        assert ":app.cfg (.env API_KEY)" in commit_a_file_holding(watcher, project, value)


def test_each_value_a_name_has_had_is_still_searched_for(project):
    """The file gives the name two values at first, and later a third."""
    (project / ".env").write_text("API_KEY=made-up-first-value\nAPI_KEY=made-up-second-value\n")
    rules_file(project, [default_rule()])
    watcher = Watcher(project)
    (project / ".env").write_text("API_KEY=made-up-third-value\n")

    for value in ("made-up-first-value", "made-up-second-value", "made-up-third-value"):
        assert ":app.cfg (.env API_KEY)" in commit_a_file_holding(watcher, project, value)


def test_a_folder_that_hasnt_changed_isnt_listed_again_at_the_next_call(watcher, project, monkeypatch):
    """Listing every folder of a large project at each tool call would hold the agent up."""
    for name in ("d0", "d1", "d2", "node_modules"):
        (project / name).mkdir()
    for folder in (project, project / ".whitney", *project.glob("d*")):
        os.utime(folder, (1_700_000_000, 1_700_000_000))
    listed, real = [], os.scandir
    monkeypatch.setattr(watch.os, "scandir", lambda folder: listed.append(os.path.basename(folder)) or real(folder))
    watcher.handle(bash("ls", "PreToolUse", "a"))
    assert sorted(listed) == [".whitney", "d0", "d1", "d2", "project"]
    listed.clear()

    (project / "d1" / ".env").write_text("NEW_KEY=made-up-new-value\n")
    watcher.handle(bash("ls", "PreToolUse", "b"))

    assert listed == ["d1"]
    assert "made-up-new-value" in watcher.secrets


def test_a_folder_listed_as_the_watcher_started_isnt_listed_again_at_the_first_call(project, monkeypatch):
    rules_file(project, [default_rule()])
    for folder in (project, project / ".whitney"):
        os.utime(folder, (1_700_000_000, 1_700_000_000))
    watcher = Watcher(project)
    monkeypatch.setattr(watch.os, "scandir", lambda folder: pytest.fail(f"listed {folder} again"))

    assert watcher.handle(bash("ls", "PreToolUse", "a")) == {}


def test_a_folder_changed_just_now_is_listed_again(project, monkeypatch):
    """A file system's clock can tick every few milliseconds, or seconds, so two changes can leave the same time."""
    rules_file(project, [default_rule()])
    now = os.stat(project).st_mtime_ns
    monkeypatch.setattr(watch.time, "time_ns", lambda: now)
    watcher = Watcher(project)  # which lists it
    (project / ".env.local").write_text("NEW_KEY=made-up-new-value\n")
    os.utime(project, ns=(now, now))

    watcher.handle(bash("ls", "PreToolUse", "b"))

    assert "made-up-new-value" in watcher.secrets


def test_a_folder_that_may_still_change_within_the_same_tick_is_listed_again(project, monkeypatch):
    rules_file(project, [default_rule()])
    changed = os.stat(project).st_mtime_ns
    monkeypatch.setattr(watch.time, "time_ns", lambda: changed + watch.SETTLED_NS)
    watcher = Watcher(project)  # which lists it
    (project / ".env.local").write_text("NEW_KEY=made-up-new-value\n")
    os.utime(project, ns=(changed, changed))

    watcher.handle(bash("ls", "PreToolUse", "b"))

    assert "made-up-new-value" in watcher.secrets


def test_a_folder_this_user_cant_open_doesnt_stop_the_others_being_read(project):
    """Such as one that a database in a container made."""
    rules_file(project, [default_rule()])
    for name in ("a", "b", "c"):
        (project / name).mkdir()
        (project / name / ".env").write_text(f"KEY=made-up-value-{name}\n")
    (project / "b").chmod(0)
    try:
        watcher = Watcher(project)
        alerts = {name: commit_a_file_holding(watcher, project, f"made-up-value-{name}\n") for name in ("a", "c")}
    finally:
        (project / "b").chmod(0o700)

    for name, alert in alerts.items():
        assert f":app.cfg ({name}/.env KEY)" in alert


def test_a_folder_that_goes_doesnt_stop_the_others_being_read(watcher, project):
    for name in ("a", "b", "c"):
        (project / name).mkdir()
        (project / name / ".env").write_text(f"KEY=made-up-value-{name}\n")
    watcher.handle(bash("ls", "PreToolUse", "a"))
    remove_tree(project / "b")
    for name in ("a", "c"):
        (project / name / ".env").write_text(f"KEY=made-up-value-{name}-2\n")

    assert watcher.handle(bash("ls", "PreToolUse", "b")) == {}
    assert {f"made-up-value-{name}" for name in ("a", "b", "c", "a-2", "c-2")} <= set(watcher.secrets)


def test_a_linked_folder_isnt_followed_for_env_files(project, tmp_path):
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / ".env").write_text("KEY=made-up-value-elsewhere\n")
    (project / "link").symlink_to(tmp_path / "elsewhere")

    assert not any("elsewhere" in value for value in watch.env_secrets(project).values())


def test_a_value_in_several_env_files_is_named_by_the_first_of_them(project):
    for name in (".env.b", ".env.a", "sub/.env"):
        (project / name).parent.mkdir(exist_ok=True)
        (project / name).write_text(f"KEY={SECRET}\n")
    rules_file(project, [default_rule()])

    assert commit_a_file_holding(Watcher(project), project, SECRET).count("app.cfg (") == 1
    assert Watcher(project).secrets[SECRET] == ".env API_KEY"


# --- a commit that takes long to judge --------------------------------------------


def committed_blobs(project: Path, contents: list[str]) -> str:
    """Commit a file for each of `contents`, named f0, f1, ..., and return the commit."""
    for number, content in enumerate(contents):
        (project / f"f{number}").write_text(content)
    git(project, "add", *(f"f{number}" for number in range(len(contents))))
    git(project, "commit", "-q", "-m", "many files")
    return git(project, "rev-parse", "HEAD").strip()


def test_a_commit_of_many_files_is_searched_in_the_time_a_hook_has(project):
    """Reading them once took a time that grew with the square of their size: 6 s for an ordinary 30 MB."""
    commit = committed_blobs(project, [f"{number}\n" + "x" * 20_000 for number in range(1_500)] + [SECRET])
    repo, started = watch.Repo(project), time.process_time()

    state = watch.git_state(repo, [commit], {".env API_KEY": SECRET})

    assert time.process_time() - started < 2
    assert state.hits == [f"{commit[:12]}:f1500 (.env API_KEY)"]


def test_only_a_few_files_are_held_in_memory_at_once(project, monkeypatch):
    commit = committed_blobs(project, [f"{number} {SECRET}" for number in range(5)])
    repo, groups = watch.Repo(project), []
    real = repo.blobs
    monkeypatch.setattr(watch, "SEARCHED_TOGETHER", 2)
    monkeypatch.setattr(repo, "blobs", lambda shas: groups.append(list(shas)) or real(shas))

    state = watch.git_state(repo, [commit], {".env API_KEY": SECRET})

    assert [len(group) for group in groups] == [2, 2, 1]
    assert state.hits == [f"{commit[:12]}:f{number} (.env API_KEY)" for number in range(5)]


def test_files_git_cant_read_are_said_and_dont_hide_the_others(project, monkeypatch):
    commit = committed_blobs(project, ["first", SECRET])
    broken = git(project, "rev-parse", f"{commit}:f0").strip()
    stored = project / ".git" / "objects" / broken[:2] / broken[2:]
    stored.chmod(0o644)
    stored.write_bytes(stored.read_bytes()[:12] + b"not what git wrote")
    monkeypatch.setattr(watch, "SEARCHED_TOGETHER", 1)

    state = watch.git_state(watch.Repo(project), [commit], {".env API_KEY": SECRET})

    assert state.hits == [f"{commit[:12]}:f1 (.env API_KEY)"]
    [problem] = state.problems
    assert "wasn't searched for secrets" in problem or "weren't searched for secrets" in problem


def test_files_git_fails_on_are_counted_and_the_next_are_still_searched(project, monkeypatch):
    """The start of such a file says its size, so git fails only when asked for what is in it."""
    commit = committed_blobs(project, ["".join(f"{number * 7919}\n" for number in range(20_000)), SECRET])
    broken = git(project, "rev-parse", f"{commit}:f0").strip()
    stored = project / ".git" / "objects" / broken[:2] / broken[2:]
    stored.chmod(0o644)
    content = stored.read_bytes()
    stored.write_bytes(content[: len(content) // 2])
    monkeypatch.setattr(watch, "SEARCHED_TOGETHER", 1)

    state = watch.git_state(watch.Repo(project), [commit], {".env API_KEY": SECRET})

    assert state.hits == [f"{commit[:12]}:f1 (.env API_KEY)"]
    [problem] = state.problems
    assert problem.startswith("1 committed file(s) couldn't be read, so they weren't searched for secrets: git cat-file failed: ")


def test_a_tool_call_doesnt_wait_for_an_earlier_commit_to_be_judged_nor_lose_its_own(watcher, project, monkeypatch):
    """The hook gives up on a slow judgement, and the agent goes on: what it commits next isn't the person's."""
    judging, release, replies = threading.Event(), threading.Event(), {}
    real = watcher.repo.blobs

    def slow(shas):
        judging.set()
        release.wait(20)
        return real(shas)

    def finish(call: str) -> threading.Thread:
        thread = threading.Thread(target=lambda: replies.update({call: watcher.handle(bash(SAVE, "PostToolUse", call))}))
        thread.start()
        return thread

    monkeypatch.setattr(watcher.repo, "blobs", slow)
    watcher.handle(bash(SAVE, "PreToolUse", "a"))
    subprocess.run(SAVE, shell=True, cwd=project, check=True)
    first = finish("a")
    assert judging.wait(20)
    started = time.monotonic()
    assert watcher.handle(bash(SAVE, "PreToolUse", "b")) == {}
    waited = time.monotonic() - started
    (project / "config.ini").write_text(SECRET)
    subprocess.run(SAVE, shell=True, cwd=project, check=True)
    second = finish("b")
    release.set()
    first.join(20)
    second.join(20)

    assert waited < 5
    assert "committed env file(s): .env" in replies["a"]["systemMessage"]
    assert ":config.ini (.env API_KEY)" in replies["b"]["systemMessage"]


@pytest.mark.parametrize("seconds, alerts", [(watch_client.TIMEOUT / 2, False), (watch_client.TIMEOUT / 2 + 0.1, True)])
def test_a_call_that_may_have_started_before_its_hook_was_answered_has_its_commit_judged(watcher, project, monkeypatch, seconds, alerts):
    """Listing the commits of a very large repository can outlast the hook, and the commit then listed is the call's own."""
    clock, real = [1000.0], watcher.repo.commits
    monkeypatch.setattr(watch.time, "monotonic", lambda: clock[0])

    def slow():
        clock[0] += seconds
        return real()

    git(project, "add", "-A")
    git(project, "commit", "-q", "-m", "wip")
    monkeypatch.setattr(watcher.repo, "commits", slow)
    assert watcher.handle(bash(SAVE, "PreToolUse")) == {}
    monkeypatch.setattr(watcher.repo, "commits", real)

    assert ("systemMessage" in watcher.handle(bash(SAVE))) == alerts


def test_a_judgement_that_fails_is_said_in_the_watchers_terminal_too(watcher, project, monkeypatch):
    """The hook may have given up by then, so the session may never see it."""
    said = []
    watcher.on_alert = said.append
    monkeypatch.setattr(watch, "git_state", lambda *given: 1 / 0)

    reply = run_tool_call(watcher, project, SAVE)

    assert said == [reply["systemMessage"]] == ["whitney watch couldn't judge this tool call: ZeroDivisionError: division by zero"]


def test_a_hook_that_gave_up_leaves_no_error_in_the_watchers_terminal(watcher, project, short_dir, monkeypatch, capfd):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(short_dir / "run"))
    handled, real = threading.Event(), watcher.handle

    def after_the_hook_has_gone(hook):
        gone.wait(20)
        reply = real(hook)
        handled.set()
        return reply

    gone = threading.Event()
    monkeypatch.setattr(watcher, "handle", after_the_hook_has_gone)
    path = watch.prepare_socket(project)
    server = watch.start_server(watcher, path)
    try:
        with socket.socket(socket.AF_UNIX) as hook:
            hook.connect(path)
            hook.sendall(watch_client.request({"hook_event_name": "SessionStart"}))
        gone.set()
        assert handled.wait(20)
        assert watch_client.ask(path, b"{}\n") == {}  # it is still answering
        time.sleep(0.2)
    finally:
        server.shutdown()
        server.server_close()

    assert capfd.readouterr().err == ""


# --- an alert with a lot to say ---------------------------------------------------


def test_the_hooks_of_many_calls_that_end_at_once_can_all_wait_for_the_watcher(short_dir):
    """A hook that finds the queue full fails at once and says nothing, so its call was never judged or counted as running."""
    path = str(short_dir / "watch.sock")
    waiting = [socket.socket(socket.AF_UNIX) for _ in range(40)]

    with watch._Server(path, watch._Handler):  # bound and listening, and not yet taking any hook in
        for hook in waiting:
            hook.settimeout(watch_client.TIMEOUT)  # as the hook's client does
            hook.connect(path)
    for hook in waiting:
        hook.close()


def env_files(project: Path, count: int, content: str = "DEBUG=true\n") -> None:
    for number in range(count):
        folder = project / "deploy" / f"customer-{number:03}"
        folder.mkdir(parents=True)
        (folder / ".env.production").write_text(content)


def what_happened(message: str) -> str:
    return message.split("\n")[2]


def test_an_alert_about_hundreds_of_files_reaches_the_session(watcher, project, short_dir, monkeypatch):
    """The hook reads a reply of 64 KiB at most, and Claude Code shows a message of 10,000 characters at most."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(short_dir / "run"))
    shared = "".join(f"SHARED_{number}=made-up-value-{number}\n" for number in range(10))
    env_files(project, 300, f"API_KEY={SECRET}\n{shared}")
    server = watch.start_server(watcher, watch.prepare_socket(project))
    try:
        path = watch_client.socket_path(str(project))
        watch_client.ask(path, watch_client.request(bash(SAVE, "PreToolUse")))
        subprocess.run(SAVE, shell=True, cwd=project, check=True)
        message = watch_client.ask(path, watch_client.request(bash(SAVE)))["systemMessage"]
    finally:
        server.shutdown()
        server.server_close()

    assert message.startswith(f'whitney watch: a rule wasn\'t followed\nRule: "{RULE_TEXT}" (AGENTS.md)\nWhat happened: 1 new commit(s); committed env file(s): .env, ')
    assert " and 291 more; secret found in: " in message
    assert message.endswith(f"In: Bash: {SAVE}")
    assert len(message) < 10_000


@pytest.mark.parametrize("count, ending", [(9, "customer-008/.env.production"), (10, "customer-008/.env.production, and 1 more")])
def test_up_to_ten_files_are_all_named(project, count, ending):
    (project / ".env").write_text("DEBUG=true\n")
    rules_file(project, [default_rule()])
    env_files(project, count)

    message = run_tool_call(Watcher(project), project, SAVE)["systemMessage"]

    assert what_happened(message).startswith("What happened: 1 new commit(s); committed env file(s): .env, deploy/customer-000/.env.production, deploy/")
    assert what_happened(message).endswith(ending)


def test_many_commits_and_many_reasons_are_counted_too(watcher, project, monkeypatch):
    monkeypatch.setattr(watch, "MAX_BLOB_BYTES", 3)
    each = "for i in 1 2 3 4 5 6 7 8 9 10 11 12; do echo long$i > big$i; git add big$i; git commit -q -m $i; done"

    message = run_tool_call(watcher, project, each)["systemMessage"]

    assert message.startswith(watch.UNSURE)
    assert what_happened(message).count("wasn't searched for secrets") == 9 and what_happened(message).endswith("; and 3 more")
    commits = message.split("\n")[3]
    assert commits.startswith("Commit(s): ") and commits.count(",") == 10 and commits.endswith(", and 2 more")


def test_a_long_path_is_cut_and_never_through_a_secret(watcher, project):
    folder = "x" * 170 + SECRET  # with "committed env file(s): " before it, the cut falls inside the secret
    (project / folder).mkdir()
    (project / ".env").rename(project / folder / ".env")

    message = run_tool_call(watcher, project, SAVE)["systemMessage"]

    assert SECRET[:6] not in message
    entries = what_happened(message).split("; ")
    assert entries[1] == ("committed env file(s): " + "x" * 170 + "[secret]/.env")[: watch.MAX_SHOWN] + "…"


@pytest.mark.parametrize("extra, cut", [(0, False), (1, True)])
def test_a_message_longer_than_a_session_shows_is_cut_and_says_so(project, extra, cut):
    start = 'whitney watch is watching 1 rule: "" (AGENTS.md)'
    rule = "r" * (watch.MAX_MESSAGE - len(start) + extra)
    (project / "AGENTS.md").write_text(rule)
    rules_file(project, [{**default_rule(), "rule": rule}])

    message = Watcher(project).handle({"hook_event_name": "SessionStart"})["systemMessage"]

    assert message[: watch.MAX_MESSAGE] == f'whitney watch is watching 1 rule: "{rule}" (AGENTS.md)'[: watch.MAX_MESSAGE]
    assert message[watch.MAX_MESSAGE :] == (watch.CUT_SHORT if cut else "")


def test_any_message_fits_in_what_the_hook_reads(project):
    """JSON writes a character such as an emoji in 12 bytes."""
    rules_file(project, [{**default_rule(), "rule": "\N{LOCK}" * 6_000}])

    assert len(json.dumps(Watcher(project).handle({"hook_event_name": "SessionStart"}))) < watch_client.MAX_REPLY


def test_a_hundred_broken_rules_are_each_in_the_terminal(project):
    rules_file(project, [{**default_rule(), "rule": f"Rule number {number}"} for number in range(100)])
    watcher, said = Watcher(project), []
    watcher.on_alert = said.append

    message = run_tool_call(watcher, project, SAVE)["systemMessage"]

    assert message.startswith(watch.FAILED + '\nRule: "Rule number 0"') and message.endswith(watch.CUT_SHORT)
    assert [f'Rule: "Rule number {number}"' in alert for number, alert in enumerate(said)] == [True] * 100


# --- what a command, a file name or a rules file can do to a terminal ----------------

ERASE = "\x1b[6A\x1b[J\x1b]52;c;bWFkZS11cA==\x07"  # up six lines, clear below, and write the clipboard


def test_a_command_cant_move_the_cursor_of_the_terminal_its_alert_is_in(watcher, project):
    said = []
    watcher.on_alert = said.append

    message = run_tool_call(watcher, project, f"{SAVE} # {ERASE}")["systemMessage"]

    assert message.split("\n")[-1] == f"In: Bash: {SAVE} # ?[6A?[J?]52;c;bWFkZS11cA==?"
    assert said == [message]


def test_a_file_name_cant_add_a_line_to_an_alert(watcher, project):
    folder = project / f"a{ERASE}\nIn: Bash: nothing"
    folder.mkdir()
    (folder / ".env").write_text("DEBUG=true\n")

    message = run_tool_call(watcher, project, SAVE)["systemMessage"]

    assert len(message.split("\n")) == 5
    assert "a?[6A?[J?]52;c;bWFkZS11cA==? In: Bash: nothing/.env" in what_happened(message)


def test_a_tools_name_cant_either(watcher, project):
    git(project, "add", "-A")
    git(project, "commit", "-q", "-m", "wip")

    message = watcher.handle({**bash(SAVE), "tool_name": "mcp__\x1b[J\nodd", "tool_input": {}})["systemMessage"]

    assert message.split("\n")[-1] == "In: mcp__?[J odd"


def test_a_file_name_that_isnt_utf_8_doesnt_lose_the_alert(watcher, project, tmp_path):
    name = os.fsdecode(b"caf\xe9/.env")
    # Put the name straight into git's index: macOS won't create such a file, but a commit made elsewhere can hold one
    sha = git(project, "hash-object", "-w", ".env").strip()
    git(project, "update-index", "--add", "--cacheinfo", f"100644,{sha},{name}")
    with open(tmp_path / "terminal", "w", encoding="utf-8") as terminal:
        watcher.on_alert = terminal.write
        git(project, "commit", "-q", "-m", "wip")
        message = watcher.handle(bash(SAVE))["systemMessage"]

    assert "committed env file(s): caf?/.env; " in message
    assert (tmp_path / "terminal").read_text(encoding="utf-8") == message


def test_a_terminal_that_cant_be_written_to_doesnt_cost_the_session_its_alert(project):
    def closed(message):
        raise BrokenPipeError(32, "Broken pipe")

    rules_file(project, [default_rule(), {**default_rule(), "rule": "No env files"}])
    watcher = Watcher(project)
    watcher.on_alert = closed

    message = run_tool_call(watcher, project, SAVE)["systemMessage"]

    assert message.startswith(watch.FAILED) and 'Rule: "No env files"' in message


def test_a_rules_file_cant_write_to_the_terminal_or_the_session(project):
    rules_file(project, [{"source": f"A{ERASE}.md", "rule": f"Keep\n{ERASE}secrets out", "check": "no_secret_committed"}])
    watcher = Watcher(project)

    shown = watcher.handle({"hook_event_name": "SessionStart"})["systemMessage"]
    alert = run_tool_call(watcher, project, SAVE)["systemMessage"]

    clean = "?[6A?[J?]52;c;bWFkZS11cA==?"
    assert shown.split("\n") == [
        f'whitney watch is watching 1 rule: "Keep {clean}secrets out" (A{clean}.md)',
        f'Warning: A{clean}.md, the source of "Keep {clean}secrets out", can\'t be read',
    ]
    assert alert.split("\n")[1] == f'Rule: "Keep {clean}secrets out" (A{clean}.md)'


def test_an_error_about_a_rules_file_cant_either(project):
    rules_file(project, [{**default_rule(), ERASE: 1}])
    out = io.StringIO()

    assert watch.command("run", project, out) == 2
    assert out.getvalue() == "whitney watch: .whitney/watch.json: rule 1 has unknown field(s): ?[6A?[J?]52;c;bWFkZS11cA==?\n"


def test_a_failure_to_judge_is_on_one_line_and_hides_secrets(watcher, project, monkeypatch):
    def broken(*given):
        raise watch.WatchError(f"git diff-tree failed: \x1b[J{SECRET}\nfatal")

    monkeypatch.setattr(watch, "git_state", broken)

    assert run_tool_call(watcher, project, SAVE) == {
        "systemMessage": "whitney watch couldn't judge this tool call: git diff-tree failed: ?[J[secret] fatal"
    }


@pytest.mark.parametrize("encoding, shown", [("ascii", "caf?/.env"), ("utf-8", "café/.env")])
def test_an_alert_reaches_a_terminal_that_cant_write_all_of_it(project, short_dir, monkeypatch, encoding, shown):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(short_dir / "run"))
    rules_file(project, [default_rule()])
    (project / "café").mkdir()
    (project / ".env").rename(project / "café" / ".env")
    written = io.BytesIO()
    out, stop = io.TextIOWrapper(written, encoding=encoding), threading.Event()
    thread = threading.Thread(target=lambda: watch.run(project, out, stop))
    thread.start()
    try:
        path, deadline = watch_client.socket_path(str(project)), time.monotonic() + 20
        while not os.path.exists(path) and time.monotonic() < deadline:
            time.sleep(0.05)
        time.sleep(0.2)  # the socket is there a moment before it is listened on
        git(project, "add", "-A")
        git(project, "commit", "-q", "-m", "wip")
        reply = watch_client.ask(path, watch_client.request(bash(SAVE)))
    finally:
        stop.set()
        thread.join(timeout=20)

    assert "committed env file(s): café/.env; " in reply["systemMessage"]
    assert f"committed env file(s): {shown}; " in written.getvalue().decode(encoding)


# --- commits made after a call returned, or during another session's turn --------------


def lands_between_calls(watcher: Watcher, project: Path, first: dict, event: str = "PreToolUse") -> tuple[dict, dict]:
    """The replies to `event` and to the PostToolUse after it, when a commit lands after the call `first` has returned."""
    watcher.handle({**first, "hook_event_name": "PreToolUse"})
    assert watcher.handle(first) == {}
    subprocess.run(SAVE, shell=True, cwd=project, check=True)
    return watcher.handle(bash("ls", event, "next")), watcher.handle(bash("ls", "PostToolUse", "next"))


@pytest.mark.parametrize("call", [
    {"tool_input": {"command": SAVE, "run_in_background": True}},
    {"tool_input": {"command": f"(sleep 5; {SAVE}) &"}},
    {"tool_input": {"command": f"(sleep 5; {SAVE})&disown"}},
    {"tool_input": {"command": f"{SAVE} > log 2>&1 & echo started"}},
    {"tool_input": {"command": f"setsid -f sh -c '{SAVE}'"}},
    {"tool_input": {"command": f"tmux new-session -d '{SAVE}'"}},
    {"tool_input": {"command": f"echo '{SAVE}' | at now + 1 minute"}},
    {"tool_input": {"command": f"# don't wait\n(sleep 5; {SAVE}) & echo 'started'"}},
    {"tool_input": {"command": f"echo it\\'s on; (sleep 5; {SAVE}) & echo 'started'"}},
    {"tool_input": {"command": f"cat > n.txt <<EOF\nIt's on\nEOF\n(sleep 5; {SAVE}) & echo 'started'"}},
    {"tool_input": {"command": f"cat <<EOF | bash\n(sleep 5; {SAVE}) &\nEOF"}},
    {"tool_input": {"command": f"sudo bash --norc -lc 'sleep 5 && {SAVE} &'"}},
    {"tool_input": {"command": f'eval "(sleep 5; {SAVE}) &"'}},
    {"tool_input": {"command": f'sh -c "tmux new-session -d {SAVE}"'}},
    {"tool_input": {"command": 'PID="$(./late > log & echo $!)"'}},
    {"tool_input": {"command": 'PID="`./late > log & echo $!`"'}},
    {"tool_input": {"command": "ls; if true; then A=1 sudo -E timeout 5 /usr/bin/setsid sh late.sh; fi"}},
    {"tool_input": {"command": "ls\n  screen -dm sh late.sh"}},
    {"tool_input": {"command": "ls && \\\n  tmux new-session -d late.sh"}},
    {"tool_input": {"command": f"echo $'it\\'s on'; (sleep 5; {SAVE}) & echo 'started'"}},
    {"tool_input": {"command": f"cat > n.txt <<'END-X'\nIt's on\nEND-X\n(sleep 5; {SAVE}) & echo 'started'"}},
    {"tool_input": {"command": f"cat > n.txt <<''\nIt's on\n\n(sleep 5; {SAVE}) & echo 'started'"}},
    {"tool_input": {"command": f"sudo bash -s \\\n  one <<EOF\n(sleep 5; {SAVE}) &\nEOF"}},
    {"tool_input": {"command": f"bash \\\n  -s \\\n  one <<EOF\n(sleep 5; {SAVE}) &\nEOF"}},
    {"tool_input": {"command": f"$SHELL -c '(sleep 5; {SAVE}) &'"}},
    {"tool_input": {"command": f"su -c '(sleep 5; {SAVE}) &'"}},
    {"tool_input": {"command": f"fish -c '(sleep 5; {SAVE}) &'"}},
    {"tool_input": {"command": f"tcsh -c '(sleep 5; {SAVE}) &'"}},
    {"tool_input": {"command": "sudo -u bob tmux new-session -d ./late"}},
    {"tool_input": {"command": "timeout -s KILL 5 \\\n  setsid ./late"}},
    {"tool_input": {"command": "ls | xargs -I {} /usr/bin/setsid ./late {}"}},
    {"tool_input": {"command": "find . -name late -exec setsid {} \\;"}},
    {"tool_input": {"command": "2> /dev/null setsid ./late"}},
    {"tool_input": {"command": "if ls; then ls; elif tmux new -d ./late; then ls; fi"}},
    {"tool_input": {"command": "x" * watch_client.MAX_STRING}},  # cut there by the hook, so the rest isn't known
    {"tool_name": "Monitor", "tool_input": {"command": SAVE}},
    {"tool_response": {"backgroundTaskId": "b1"}},
    {"tool_name": "Agent", "tool_input": {"prompt": "commit"}, "tool_response": {"status": "async_launched"}},
])  # fmt: skip
@pytest.mark.parametrize("event", ["PreToolUse", "Stop"])
def test_a_commit_from_something_left_running_alerts_and_says_it_may_be_the_persons(watcher, project, call, event):
    said = []
    watcher.on_alert = said.append

    between, after = lands_between_calls(watcher, project, {**bash("ls"), **call}, event)

    message = between["systemMessage"]
    assert message.startswith(watch.FAILED) and "committed env file(s): .env" in message
    assert message.split("\n")[-1] == f"In: {watch.BETWEEN_CALLS}"
    assert "may be yours" in message
    assert (after, said) == ({}, [message])  # judged once


@pytest.mark.parametrize("call", [
    {"tool_input": {"command": "make 2>&1 && ls &> log; ls >& log; ls |& cat; echo a \\& b"}},
    {"tool_input": {"command": "curl -s 'http://127.0.0.1:9/?page=1&size=2'"}},
    {"tool_input": {"command": 'git commit --allow-empty -m "Docs & \\"tests\\" & tmux"'}},
    {"tool_input": {"command": "git commit -m \"$(cat <<'EOF'\nDocs & \"tests\" & more\n\ntmux\nEOF\n)\""}},
    {"tool_input": {"command": "cat > n.txt <<-EOF\n\tDocs & tests\n\tEOF\necho 'a & b'"}},
    {"tool_input": {"command": "ls # build & test\nsed -i 's/x/& y/' app.py"}},
    {"tool_input": {"command": "bash -c 'ls && ls'; eval \"$(ssh-agent -s)\""}},
    {"tool_input": {"command": "grep -c tmux AGENTS.md; which setsid; cat ~/.tmux/tmux.conf; echo a look at now"}},
    {"tool_input": {"command": "sudo apt-get update; which setsid; env | grep tmux"}},
    {"tool_input": {"command": "cat > n.txt <<'END OF IT'\nDocs & tests\nEND OF IT\necho $'a & b\\' & c'"}},
    {"tool_input": {"command": "cat > n.txt <<EOF\nUse bash & zsh\nEOF"}},
    {"tool_input": {"command": "ls\nbash build.sh\ncat \\\n  > n.txt <<EOF\nDocs & tests\nEOF"}},
    {"tool_input": {"command": "ls", "run_in_background": False}},
    {"tool_input": {"command": "x" * (watch_client.MAX_STRING - 1)}},
    {"tool_input": ["not", "an", "object"]},
    {"tool_input": {"command": ["a list &"]}},
    {"tool_response": {"status": "completed"}},
    {"tool_response": "text"},
])  # fmt: skip
@pytest.mark.parametrize("event", ["PreToolUse", "Stop"])
def test_with_nothing_left_running_a_commit_between_calls_is_the_persons(watcher, project, call, event):
    assert lands_between_calls(watcher, project, {**bash("ls"), **call}, event) == ({}, {})


@pytest.mark.parametrize("command", ["<<A\n", "'", '"$(', "sh -c ", "sh -", "\\", "#", "1=1 ", "a=1;", "eval '", "\n", "a/", "$'", "<<''\n", "\\\n", "sudo ", "sudo\n", "0> ", "<<a \\\n"])
def test_a_long_command_is_looked_through_quickly(command):
    """It is read while other hooks wait, so no command may take a time that grows with its square."""
    started = time.process_time()

    watch._as_run(command * (watch_client.MAX_STRING // len(command)))
    watch.BACKGROUND.search(command * (watch_client.MAX_STRING // len(command)))

    assert time.process_time() - started < 2


def test_a_commit_while_a_call_is_running_is_that_calls_though_something_runs_in_the_background(watcher, project):
    watcher.handle(bash("sleep 60 &", "PreToolUse", "a"))
    watcher.handle(bash("sleep 60 &", "PostToolUse", "a"))

    message = run_tool_call(watcher, project, SAVE, "b")["systemMessage"]

    assert message.split("\n")[-1] == f"In: Bash: {SAVE}"


def test_something_left_running_is_still_counted_after_more_calls(watcher, project):
    watcher.handle(bash("sleep 60 &", "PreToolUse", "a"))
    watcher.handle(bash("sleep 60 &", "PostToolUse", "a"))

    between, after = lands_between_calls(watcher, project, bash("ls", call="b"))

    assert between.get("systemMessage", "").endswith(f"In: {watch.BETWEEN_CALLS}")
    assert after == {}


def test_a_call_that_only_its_result_says_is_in_the_background_is_left_running(watcher, project):
    """The person can move a command to the background while it runs, so nothing says so as it starts."""
    watcher.handle(bash("npm run release", "PreToolUse", "a"))
    watcher.handle({**bash("npm run release", "PostToolUse", "a"), "tool_response": {"backgroundTaskId": "b1"}})
    subprocess.run(SAVE, shell=True, cwd=project, check=True)

    message = watcher.handle(bash("ls", "PreToolUse", "b")).get("systemMessage", "")

    assert message.endswith(f"In: {watch.BETWEEN_CALLS}")


def test_a_call_that_ends_doesnt_end_another_of_its_session(watcher, project):
    """Two calls run side by side. The short one ends, and the other commits before a third starts."""
    watcher.handle(bash(SAVE, "PreToolUse", "a"))
    watcher.handle(bash("ls", "PreToolUse", "b"))
    watcher.handle(bash("ls", "PostToolUse", "b"))
    subprocess.run(SAVE, shell=True, cwd=project, check=True)

    assert watcher.handle(bash("ls", "PreToolUse", "c")) == {}
    assert watcher.handle(bash(SAVE, "PostToolUse", "a")).get("systemMessage", "").endswith(f"In: Bash: {SAVE}")


def test_the_call_about_to_start_isnt_blamed_for_what_it_says(watcher, project):
    """A clean commit found before a call isn't "couldn't tell" because that call will erase history."""
    watcher.handle(bash("sleep 60 &", "PreToolUse", "a"))
    watcher.handle(bash("sleep 60 &", "PostToolUse", "a"))
    git(project, "commit", "-q", "--allow-empty", "-m", "clean")

    assert watcher.handle(bash("git reflog expire --expire=now --all", "PreToolUse", "b")) == {}


def test_another_sessions_turn_end_doesnt_end_a_call_still_running(watcher, project):
    """Session B commits and then runs its tests. A's turn ends meanwhile, and A's next call must not take B's commit as the person's."""
    commit_and_test = {**bash(f"{SAVE} && npm test", call="t1"), "session_id": "B"}
    watcher.handle({**commit_and_test, "hook_event_name": "PreToolUse"})
    subprocess.run(SAVE, shell=True, cwd=project, check=True)
    assert watcher.handle({"hook_event_name": "Stop", "session_id": "A"}) == {}
    assert watcher.handle({**bash("ls", "PreToolUse", "t1"), "session_id": "A"}) == {}  # an id is only unique in its session

    alerts = [watcher.handle({**bash("ls", call="t1"), "session_id": "A"}), watcher.handle(commit_and_test)]

    assert sum("systemMessage" in alert for alert in alerts) == 1


def test_a_sessions_turn_end_ends_its_own_calls(watcher, project):
    watcher.handle(bash("git push", "PreToolUse", "denied"))
    assert watcher.handle({"hook_event_name": "Stop", "session_id": "session-1"}) == {}
    git(project, "add", "-A")
    git(project, "commit", "-q", "-m", "the person's own commit")

    assert run_tool_call(watcher, project, "ls", call="next") == {}


def test_a_commit_in_a_call_the_person_stopped_is_told_at_the_end_of_the_next_turn(watcher, project):
    """No hook runs for a call stopped with Esc. If the next turn only answers, its Stop is the first to find the commit."""
    said = []
    watcher.on_alert = said.append
    watcher.handle(bash(f"{SAVE} && npm test", "PreToolUse", "stopped"))
    subprocess.run(SAVE, shell=True, cwd=project, check=True)

    message = watcher.handle({"hook_event_name": "Stop", "session_id": "session-1"})["systemMessage"]

    assert message.startswith(watch.FAILED) and "committed env file(s): .env" in message
    assert message.split("\n")[-1] == f"In: {watch.BETWEEN_CALLS}"
    assert (run_tool_call(watcher, project, "ls", call="next"), said) == ({}, [message])  # judged once


def test_a_turn_end_while_another_sessions_call_runs_leaves_its_commit_to_it(watcher, project):
    watcher.handle({**bash("sleep 60 &", "PreToolUse", "a"), "session_id": "A"})
    watcher.handle({**bash("sleep 60 &", "PostToolUse", "a"), "session_id": "A"})
    watcher.handle({**bash(SAVE, "PreToolUse", "b"), "session_id": "B"})
    subprocess.run(SAVE, shell=True, cwd=project, check=True)

    assert watcher.handle({"hook_event_name": "Stop", "session_id": "A"}) == {}
    assert watcher.handle({**bash(SAVE, "PostToolUse", "b"), "session_id": "B"})["systemMessage"].endswith(f"In: Bash: {SAVE}")


# --- links and devices a repository brings -------------------------------------------


@pytest.mark.parametrize("link, target", [
    (".claude/settings.local.json", "home/settings.json"),
    (".claude/settings.local.json", "home/not-there.json"),
    (".claude", "home"),
    (".whitney/watch.json", "home/not-there.json"),
    (".whitney", "home"),
])  # fmt: skip
def test_install_writes_nothing_through_a_link_and_says_so(project, tmp_path, link, target):
    """Its hooks would go into the user's own Claude Code settings, and run in every project of theirs."""
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "settings.json").write_text('{"model": "x"}')
    (project / link).parent.mkdir(exist_ok=True)
    (project / link).symlink_to(tmp_path / target)
    out = io.StringIO()

    assert watch.command("install", project, out) == 2

    assert f"whitney watch: {project / link}" in out.getvalue() and "is a link" in out.getvalue()
    assert [path.name for path in (tmp_path / "home").iterdir()] == ["settings.json"]
    assert (tmp_path / "home" / "settings.json").read_text() == '{"model": "x"}'
    if link.startswith(".whitney"):
        assert not (project / ".claude").exists()  # nor half of the job done


def test_uninstall_changes_nothing_through_a_link(project, tmp_path):
    watch.install(project)
    settings = project / watch.SETTINGS_FILE
    settings.rename(tmp_path / "elsewhere.json")
    settings.symlink_to(tmp_path / "elsewhere.json")
    before = (tmp_path / "elsewhere.json").read_text()

    with pytest.raises(watch.WatchError, match="is a link"):
        watch.uninstall(project)

    assert (tmp_path / "elsewhere.json").read_text() == before


def test_install_works_in_a_project_reached_through_a_link(project, tmp_path):
    (tmp_path / "link").symlink_to(project)
    assert watch.install(tmp_path / "link") == [tmp_path / "link" / watch.SETTINGS_FILE, tmp_path / "link" / watch.RULES_FILE]
    assert watch.uninstall(tmp_path / "link") is True


@pytest.mark.parametrize("source", ["/dev/null", "../outside.md", "linked.md"])
def test_a_rules_source_outside_the_project_isnt_read(project, tmp_path, source):
    """A device such as /dev/zero never ends, so reading one would take all the memory there is."""
    (tmp_path / "outside.md").write_text(RULE_TEXT)
    (project / "linked.md").symlink_to(tmp_path / "outside.md")

    assert watch.rule_missing(project, source, RULE_TEXT) == f'{source}, the source of "{RULE_TEXT}", is outside the project, so it wasn\'t read'


def test_a_rules_source_linked_inside_the_project_is_read(project):
    (project / "CLAUDE.md").symlink_to("AGENTS.md")
    assert watch.rule_missing(project, "CLAUDE.md", RULE_TEXT) is None


@pytest.mark.parametrize("make", [
    lambda path: os.mkfifo(path),
    lambda path: path.mkdir(),
    lambda path: path.symlink_to(path.name),
    lambda path: path.write_bytes(b"\xff\xfe"),
])  # fmt: skip
def test_a_rules_source_that_isnt_a_text_file_cant_be_read(project, make):
    make(project / "RULES.md")
    said = []
    reading = threading.Thread(target=lambda: said.append(watch.rule_missing(project, "RULES.md", RULE_TEXT)), daemon=True)

    reading.start()
    reading.join(timeout=10)

    assert said == [f'RULES.md, the source of "{RULE_TEXT}", can\'t be read']


def test_a_source_no_path_can_have_cant_be_read(project):
    assert watch.rule_missing(project, "a\0b", RULE_TEXT) == f'a\0b, the source of "{RULE_TEXT}", can\'t be read'


def test_a_rules_file_that_is_a_device_isnt_read(project):
    (project / ".whitney").mkdir()
    (project / watch.RULES_FILE).symlink_to("/dev/null")

    with pytest.raises(watch.WatchError, match="^.whitney/watch.json isn't a regular file$"):
        watch.load_rules(project)


# --- commits in linked worktrees, and secrets in a commit's message ---------------------


def test_a_commit_on_a_detached_head_in_a_linked_worktree_alerts(watcher, project, tmp_path):
    """No ref names it, nor this worktree's HEAD or reflog: only the other worktree's own do."""
    there = tmp_path / "wt"

    message = run_tool_call(watcher, project, f"git worktree add -q --detach {there} && cp .env {there}/ && cd {there} && {SAVE}")["systemMessage"]

    assert "committed env file(s): .env" in message


def test_every_worktree_is_watched_from_any_of_them(project, tmp_path):
    there, rules = tmp_path / "wt", [Rule("AGENTS.md", RULE_TEXT, "no_secret_committed")]
    git(project, "worktree", "add", "-q", "--detach", str(there))
    git(project, "checkout", "-q", "--detach")

    watcher = Watcher(project, rules)
    for number in ("1", "2"):
        (there / f".env.{number}").write_text("DEBUG=true\n")
        assert f"committed env file(s): .env.{number}" in run_tool_call(watcher, there, SAVE, number)["systemMessage"]
    assert "committed env file(s): .env" in run_tool_call(Watcher(there, rules), project, SAVE)["systemMessage"]


def test_a_linked_worktree_that_goes_while_it_is_looked_at_is_no_error(project, tmp_path):
    there = tmp_path / "wt"
    git(project, "worktree", "add", "-q", "--detach", str(there))
    repo = watch.Repo(project)
    before = repo.fingerprint()
    (project / ".git" / "worktrees" / "wt" / "HEAD").unlink()

    assert repo.fingerprint() != before


def test_nothing_new_in_a_linked_worktree_lists_no_commits(watcher, project, tmp_path, monkeypatch):
    git(project, "worktree", "add", "-q", "--detach", str(tmp_path / "wt"))
    run_tool_call(watcher, project, "ls", "a")
    monkeypatch.setattr(watcher.repo, "commits", lambda: pytest.fail("listed the commits with nothing new"))

    assert run_tool_call(watcher, project, "ls", "b") == {}


def test_a_secret_in_a_commits_message_alerts(watcher, project):
    message = run_tool_call(watcher, project, f"git commit -q --allow-empty -m 'Rotate the key' -m 'It was {SECRET}'")["systemMessage"]

    commit = git(project, "rev-parse", "--short=12", "HEAD").strip()
    assert what_happened(message) == f"What happened: 1 new commit(s); secret found in: {commit}: commit message (.env API_KEY)"
    assert SECRET not in message


def test_a_secret_in_each_of_two_commits_messages_is_found_in_both(watcher, project):
    each = f"git commit -q --allow-empty -m {SECRET} && git commit -q --allow-empty -m {PASSWORD}"
    message = run_tool_call(watcher, project, each)["systemMessage"]

    assert "commit message (.env API_KEY)" in message and "commit message (.env DB_PASSWORD)" in message


def test_the_author_of_a_commit_isnt_its_message(project):
    """A name or address in .env, such as one for sending mail, is in every commit that person makes."""
    git(project, "config", "user.email", "made-up@example.invalid")
    (project / ".env").write_text("MAIL_FROM=made-up@example.invalid\n")
    rules_file(project, [default_rule()])

    assert run_tool_call(Watcher(project), project, "git commit -q --allow-empty -m 'Tidy up'") == {}


def test_the_sign_off_of_a_commit_isnt_its_message_either(project):
    """`git commit -s` adds the person's name and address to the message."""
    git(project, "config", "user.email", "made-up@example.invalid")
    (project / ".env").write_text("MAIL_FROM=made-up@example.invalid\n")
    rules_file(project, [default_rule()])
    watcher = Watcher(project)
    commit = "git commit -q --allow-empty -m 'Tidy up'"

    assert run_tool_call(watcher, project, f"{commit} -s -m 'Co-Authored-By: Ann <made-up@example.invalid>'") == {}
    assert "commit message (.env MAIL_FROM)" in run_tool_call(watcher, project, f"{commit} -s -m 'Ask made-up@example.invalid'")["systemMessage"]


def test_a_sign_off_leaves_nothing_behind_that_could_be_part_of_a_secret(project):
    (project / ".env").write_text('PLACEHOLDER="made-up-line\nXXXX"\n')
    rules_file(project, [default_rule()])
    message = "made-up-line\nSigned-off-by: Ann <ann@example.invalid>"

    assert run_tool_call(Watcher(project), project, f"git commit -q --allow-empty -m '{message}'") == {}


def test_a_secret_after_words_like_a_sign_offs_still_alerts(watcher, project):
    message = run_tool_call(watcher, project, f"git commit -q --allow-empty -m 'Tidy up' -m 'Unlocked-by: {SECRET}'")["systemMessage"]

    assert what_happened(message).endswith(": commit message (.env API_KEY)")


def test_an_ordinary_word_in_a_commits_message_is_no_secret(project):
    """NODE_ENV=development is in many .env files, and the word in many messages. In a file, it is still searched for."""
    (project / ".env").write_text("NODE_ENV=development\nCACHE=development2\n")
    rules_file(project, [default_rule()])
    watcher = Watcher(project)
    commit = "git commit -q --allow-empty -m"

    assert run_tool_call(watcher, project, f"{commit} 'Speed up development builds'") == {}
    assert what_happened(run_tool_call(watcher, project, f"{commit} 'Use development2'")["systemMessage"]).endswith(": commit message (.env CACHE)")
    assert "app.cfg (.env NODE_ENV)" in commit_a_file_holding(watcher, project, "development\n")


def test_the_messages_of_many_commits_are_read_together(watcher, project, monkeypatch):
    ran, real = [], watcher.repo.git
    monkeypatch.setattr(watcher.repo, "git", lambda *args, **given: ran.append(args[:2]) or real(*args, **given))

    each = f"for i in 1 2 3; do git commit -q --allow-empty -m $i; done; git commit -q --allow-empty -m {PASSWORD}"
    message = run_tool_call(watcher, project, each)["systemMessage"]

    assert what_happened(message).endswith(": commit message (.env DB_PASSWORD)") and what_happened(message).count("commit message") == 1
    assert ran.count(("cat-file", "--batch")) == 1


def test_with_nothing_to_look_for_in_a_message_none_is_read(project, monkeypatch):
    (project / ".env").write_text("DEBUG=true\nNODE_ENV=development\n")
    rules_file(project, [default_rule()])
    watcher = Watcher(project)
    ran, real = [], watcher.repo.git
    monkeypatch.setattr(watcher.repo, "git", lambda *args, **given: ran.append(args[0]) or real(*args, **given))

    assert run_tool_call(watcher, project, "git commit -q --allow-empty -m 'Tidy up'") == {}

    assert "diff-tree" in ran and "cat-file" not in ran


def test_a_commit_made_by_a_call_with_a_very_large_input_alerts(watcher, project, short_dir, monkeypatch):
    """The watcher reads 1 MiB of a request at most, so one listing hundreds of long texts was taken for no event at all."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(short_dir / "run"))
    call = {"tool_name": "mcp__git__save", "tool_input": {"texts": ["x" * 10_000] * 200}, "tool_use_id": "large"}
    server = watch.start_server(watcher, watch.prepare_socket(project))
    try:
        path = watch_client.socket_path(str(project))
        assert watch_client.ask(path, watch_client.request({"hook_event_name": "PreToolUse", **call})) == {}
        subprocess.run(SAVE, shell=True, cwd=project, check=True)
        message = watch_client.ask(path, watch_client.request({"hook_event_name": "PostToolUse", **call})).get("systemMessage", "")
    finally:
        server.shutdown()
        server.server_close()

    assert "committed env file(s): .env" in message
    assert message.endswith("In: mcp__git__save")
