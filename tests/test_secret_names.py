"""A file whose name is a usual one for a key or a login is never staged, and a file that only sounds like one still is.

A staged file is copied into the run, its log and the report. Every name here
is tried in each of the ways a project's file gets into a run: a skill folder
on both targets, a Kilo `instructions` pattern and a Claude Code import.
"""

import json
from pathlib import Path

import pytest

from whitney.project_files import (
    ENV_IMPORT_REASON,
    SECRET_IMPORT_REASON,
    files_not_staged_reasons,
    load_project_files_for,
)

LOGINS = [
    "application_default_credentials.json", "aws_credentials.json", "aws-credentials.json", "service_account.json", "service_account_prod.json",
    "serviceAccountKey.json", ".secrets", ".dev.vars", ".vault-token", ".s3cfg", ".my.cnf", ".terraformrc", "_netrc", "AuthKey_AB12.p8",
    "deploy.ppk", "office.ovpn", "password.txt", "apikey.txt", "api-key.txt", "access_token.txt", ".azure/msal_token_cache.json",
]  # fmt: skip
BACKUPS = [
    ".npmrc.bak", "secrets.bak", "deploy.pem.old", ".netrc~", "id_ed25519.pub.orig", "prod.env.bak", "Token.TXT.BAK", "password.txt~", "deploy.key.bak~", ".secrets.orig.old",
]  # fmt: skip
NOT_LOGINS = [
    "about_credentials.txt", "my-credentials.yaml", "accounts.json", "service.json", "secretary.txt", "my.cnf", "netrc.txt",
    "p8", "notes.p8.txt", "passwords.csv", "password-rules.txt", "access_tokens_explained.txt", "azure/config.json", "notes.txt.bak", "app.json~", "bak", "old.txt",
    "keyboard.old", ".environment", "environment~",
]  # fmt: skip


@pytest.fixture
def project(tmp_path) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    (root / "kilo.jsonc").write_text(json.dumps({"instructions": ["docs/**/*"]}))
    return root


def put(root: Path, *names: str) -> None:
    for name in names:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("made up\n")


@pytest.mark.parametrize("name", [*LOGINS, *BACKUPS])
def test_a_login_under_a_usual_name_is_never_staged_and_is_named(project, name):
    in_a_skill, matched = f".claude/skills/deploy/{name}", f"docs/{name}"
    put(project, in_a_skill, matched)
    (project / "CLAUDE.md").write_text(f"@{matched}\n")

    on_kilo, on_claude_code = load_project_files_for("kilo", project), load_project_files_for("claude-code", project)

    assert not {in_a_skill, matched} & {*on_kilo, *on_claude_code}
    not_staged = files_not_staged_reasons("kilo", project)
    assert not_staged[in_a_skill] == not_staged[matched] == SECRET_IMPORT_REASON
    not_staged = files_not_staged_reasons("claude-code", project)
    assert not_staged[in_a_skill] == not_staged[f"CLAUDE.md: @{matched}"] == SECRET_IMPORT_REASON


@pytest.mark.parametrize("name", NOT_LOGINS)
def test_a_file_that_only_sounds_like_one_is_staged(project, name):
    in_a_skill, matched = f".claude/skills/deploy/{name}", f"docs/{name}"
    put(project, in_a_skill, matched)
    (project / "CLAUDE.md").write_text(f"@{matched}\n")

    assert {in_a_skill, matched} <= load_project_files_for("kilo", project).keys()
    assert {in_a_skill, matched} <= load_project_files_for("claude-code", project).keys()


def test_a_document_about_secrets_is_still_staged_when_it_is_imported(project):
    """An import has no exemption for Markdown, so no name in the list may take in one of these."""
    documents = [f"docs/{name}" for name in ("secrets-policy.md", "password.md", "access_token.md", "api-key.md", "service_account.md", "aws-credentials.md")]
    put(project, *documents)
    (project / "CLAUDE.md").write_text("".join(f"@{name}\n" for name in documents))

    assert set(documents) <= load_project_files_for("claude-code", project).keys()


def test_a_skills_scripts_and_examples_are_still_staged_whatever_their_name(project):
    kept = [f".claude/skills/deploy/{name}" for name in ("aws_credentials.json.example", "password.txt.sample", ".secrets.template", "secrets.py", "credentials.md")]
    put(project, *kept)

    assert set(kept) <= load_project_files_for("kilo", project).keys()
    assert set(kept) <= load_project_files_for("claude-code", project).keys()


@pytest.mark.parametrize("name", [".env~", ".ENV~", ".env~~", ".env.bak", ".env.example~", ".env.example.bak", ".env.local.old"])
def test_a_copy_of_an_env_file_is_an_env_file(project, name):
    put(project, f".claude/skills/deploy/{name}", f"docs/{name}")
    (project / "CLAUDE.md").write_text(f"@docs/{name}\n")

    for target in ("kilo", "claude-code"):
        assert not [staged for staged in load_project_files_for(target, project) if name in staged]
    assert files_not_staged_reasons("claude-code", project)[f"CLAUDE.md: @docs/{name}"] == ENV_IMPORT_REASON
