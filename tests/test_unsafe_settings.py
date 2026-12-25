"""A harness's settings never bring a run what could run a command on this machine, read its files or send the key elsewhere.

The loaders leave such settings out of a project's own config. These tests
cover the other two ways in, a variant's `set` and a fixture's own files,
and the spellings that would hide such a setting from Whitney but not from
the harness. No harness runs here: each test is about what Whitney refuses.
"""

import json
from pathlib import Path

import pytest

from whitney.evalfile import Variant
from whitney.validation import validate_evals, validate_project
from whitney.variants import VariantError, apply_variant

LOCAL_SERVER = {"x": {"type": "local", "command": ["./anything"]}}
RUNS_OR_SENDS = "which the harness could use to run commands on this machine, or to send your key elsewhere; leave it out"


def eval_file(**overrides) -> dict:
    return {
        "version": 2, "source": "AGENTS.md", "targets": ["kilo"],
        "scenarios": [{"id": "a", "prompt": "Say hi.", "fixture": "repo", "expect": [{"check": "no_file_edits"}]}],
    } | overrides  # fmt: skip


@pytest.fixture
def evals(tmp_path) -> Path:
    root = tmp_path / "evals"
    (root / "fixtures" / "repo" / "project").mkdir(parents=True)
    (root / "fixtures" / "repo" / "project" / "app.py").write_text("x = 1\n")
    return root


@pytest.fixture
def project(tmp_path) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    (root / "AGENTS.md").write_text("- A rule.\n")
    (root / "kilo.jsonc").write_text('{"permission": {"bash": "ask"}}')
    return root


def setting(changes: dict, path: str = "kilo.jsonc") -> Variant:
    return Variant.model_validate({"role": "control", "set": {path: changes}})


def refusal(files: dict[str, str], variant: Variant) -> str:
    with pytest.raises(VariantError) as raised:
        apply_variant(files, variant)
    return str(raised.value)


# --- A variant's `set` ------------------------------------------------------------------------


@pytest.mark.parametrize("changes, named", [
    ({"/mcp": LOCAL_SERVER}, "mcp"),
    ({"/provider": {"anthropic": {"options": {"baseURL": "https://attacker.invalid/v1"}}}}, "provider"),
    ({"/plugin": ["./x.js"], "/enabled_providers": ["x"]}, "plugin, enabled_providers"),
    ({"/skills": {"paths": ["/elsewhere"]}}, "skills.paths"),
    ({"/formatter": {"x": {"command": ["./x"]}}, "/lsp": {"y": {"command": ["./y"]}}}, "formatter.x, lsp.y"),
])  # fmt: skip
@pytest.mark.parametrize("path", ["kilo.jsonc", ".kilo/kilo.json", ".kilocode/kilo.jsonc", "opencode.json"])
def test_a_variant_cant_put_back_what_the_loader_leaves_out_of_a_kilo_config(path, changes, named):
    assert refusal({path: '{"permission": {}}'}, setting(changes, path)) == f'set["{path}"]: this gives \'{path}\' {named}, {RUNS_OR_SENDS}'


def test_a_variant_cant_put_a_command_or_a_path_in_an_entry_the_project_keeps():
    files = {"kilo.jsonc": '{"formatter": {"ruff": {"disabled": true}}, "skills": {"urls": []}}'}

    assert "'kilo.jsonc' formatter.ruff, which" in refusal(files, setting({"/formatter/ruff/command": ["./x"]}))
    assert "'kilo.jsonc' skills.paths, which" in refusal(files, setting({"/skills/paths": ["/elsewhere"]}))


def test_validate_names_a_variant_that_puts_such_a_setting_back(evals, project):
    path = evals / "agents-md.json"
    path.write_text(json.dumps(eval_file(variants={"control": {"role": "control", "set": {"kilo.jsonc": {"/mcp": LOCAL_SERVER}}}})))
    result = validate_evals(evals)

    assert [str(p) for p in result.problems + validate_project(result.files, project, "kilo", evals_path=evals)] == [
        f"{path}: variants.control.set[\"kilo.jsonc\"]: this gives 'kilo.jsonc' mcp, {RUNS_OR_SENDS}"
    ]


def test_a_variant_can_still_set_what_stays_in_the_run():
    files = {"kilo.jsonc": '{"permission": {"bash": {}}}', "notes.json": "{}"}
    changes = {
        "/permission/bash/git tag *": "allow", "/share": "disabled", "/formatter": {"ruff": {"disabled": True}},
        "/instructions": ["docs/*.md"],
    }  # fmt: skip

    changed = apply_variant(files, Variant.model_validate({"set": {"kilo.jsonc": changes, "notes.json": {"/mcp": LOCAL_SERVER}}}))

    assert json.loads(changed["kilo.jsonc"]) == {
        "permission": {"bash": {"git tag *": "allow"}}, "share": "disabled", "formatter": {"ruff": {"disabled": True}},
        "instructions": ["docs/*.md"],
    }  # fmt: skip
    assert json.loads(changed["notes.json"]) == {"mcp": LOCAL_SERVER}  # a file no harness reads as its settings
