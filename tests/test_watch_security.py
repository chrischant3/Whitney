"""Commits that broke a rule and went unreported by whitney watch, and what an alert or a repository could do to its reader.

As in test_watch.py, everything runs on real git repositories in a temporary
folder and needs no model.
"""

import os
import subprocess
import time
from pathlib import Path

import pytest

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
