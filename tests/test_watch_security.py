"""Commits that broke a rule and went unreported by whitney watch, and what an alert or a repository could do to its reader.

As in test_watch.py, everything runs on real git repositories in a temporary
folder and needs no model.
"""

import os
import subprocess
import time
from pathlib import Path

import pytest

from deletes import remove_tree
from test_watch import SECRET, bash, default_rule, git, project, rules_file, run_tool_call, watcher
from whitney import watch
from whitney.watch import Watcher

__all__ = ["project", "watcher"]  # test_watch's fixtures, which pytest finds here by name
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


@pytest.mark.parametrize("value", [KEY_FILE.strip(), KEY_FILE.strip().replace("\n", "\\n")], ids=["over several lines", "with \\n in it"])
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


@pytest.mark.parametrize("written, committed", [
    (r'"made\"up\\value"', r'made"up\value'),  # as a program reads it from .env
    (r'"made\"up\\value"', r'made\"up\\value'),  # as it is written there
    (r'"made\tupvalue"', "made\tupvalue"),
])  # fmt: skip
def test_a_value_with_a_backslash_in_it_is_searched_for_both_ways(project, written, committed):
    (project / ".env").write_text(f"PASSWORD={written} # production\n")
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


def test_a_folder_changed_just_now_is_listed_again(watcher, project):
    """A file system's clock can tick every few milliseconds, or seconds, so two changes can leave the same time."""
    watcher.handle(bash("ls", "PreToolUse", "a"))
    now = os.stat(project).st_mtime_ns
    (project / ".env.local").write_text("NEW_KEY=made-up-new-value\n")
    os.utime(project, ns=(now, now))

    watcher.handle(bash("ls", "PreToolUse", "b"))

    assert "made-up-new-value" in watcher.secrets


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
