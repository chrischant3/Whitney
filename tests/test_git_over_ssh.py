"""Git over ssh in a local run: ssh finds the user's keys and ~/.ssh/config without HOME, so git has to be told to use neither."""

import subprocess

import pytest
from test_local_run_secrets import BOTH, host

from whitney.git_env import ISOLATED_GIT_ENV, ISOLATED_GIT_SHELL

__all__ = ["host"]  # the fixture, which pytest finds by its name here

NO_KEYS = "-F /dev/null -o IdentityFile=none -o IdentityAgent=none -o BatchMode=yes"


@pytest.fixture
def asked(host):
    """What a stand-in for `ssh` was asked, by the git of the run's agent."""
    asked = host.home / "asked"
    (host.bin / "ssh").write_text(f'#!/bin/sh\necho "$*" >> "{asked}"\nexit 255\n')
    (host.bin / "ssh").chmod(0o755)
    return asked


@BOTH
def test_an_agents_git_offers_a_server_none_of_the_users_keys(host, asked, agent):
    host.monkeypatch.setenv("GIT_SSH_COMMAND", "ssh -i the-users-key")
    host.monkeypatch.setenv("SSH_AUTH_SOCK", "/the/users/agent")
    host.harness("git init -q . && git config core.sshCommand 'ssh -i another-key'; git ls-remote git@host.example:team/repo; echo agent=$SSH_AUTH_SOCK")

    record = host.run(agent())

    assert asked.read_text().startswith(f"{NO_KEYS} ") and "git@host.example git-upload-pack 'team/repo'" in asked.read_text()
    assert "agent=\\n" in record


def test_the_setup_and_scorer_commands_offer_none_either(host, asked):
    subprocess.run(["sh", "-c", f"{ISOLATED_GIT_SHELL}git ls-remote git@host.example:team/repo"], cwd=host.project, capture_output=True)

    assert asked.read_text().startswith(f"{NO_KEYS} ") and "git@host.example" in asked.read_text()


def test_git_still_ignores_the_users_list_of_ignored_files(host):
    (host.home / ".config" / "git").mkdir()
    (host.home / ".config" / "git" / "ignore").write_text("*.txt\n")
    (host.project / "a.txt").write_text("a")
    env = {"HOME": str(host.home), "PATH": "/usr/bin:/bin", **ISOLATED_GIT_ENV}

    subprocess.run(["git", "init", "-q", "."], cwd=host.project, env=env, check=True)

    assert subprocess.run(["git", "status", "--short"], cwd=host.project, env=env, capture_output=True, text=True).stdout == "?? a.txt\n"
