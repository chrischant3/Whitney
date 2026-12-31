import shutil
from pathlib import Path

import pytest

from conftest import write_script
from whitney.parity import compare_resolved, resolve_config

TEMPLATE = Path(__file__).parent.parent / "template" / "kilo"


def test_identical_configs_have_no_differences():
    cfg = {"permission": {"external_directory": "ask"}, "instructions": ["AGENTS.md"], "model": "x"}
    assert compare_resolved(cfg, dict(cfg)) == []


def test_permission_difference_is_reported():
    cli = {"permission": {"external_directory": "ask"}}
    ext = {"permission": {"external_directory": "allow"}}
    [difference] = compare_resolved(cli, ext)
    assert "permission" in difference and "allow" in difference


def test_missing_instructions_on_one_side_is_reported():
    assert compare_resolved({"instructions": ["team.md"]}, {})


def test_keys_outside_the_compared_set_are_ignored():
    # e.g. provider settings differ legitimately between the two surfaces
    assert compare_resolved({"provider": {"a": 1}}, {"provider": {"b": 2}}) == []


@pytest.mark.skipif(shutil.which("kilo") is None, reason="Kilo CLI not installed")
def test_cli_resolves_the_shipped_template(tmp_path):
    resolved = resolve_config(shutil.which("kilo"), TEMPLATE, tmp_path)
    assert resolved["permission"]["external_directory"] == "ask"


FAKE_KILO = """#!/bin/sh
if [ "$1" = "--version" ]; then echo "  {version}  "; exit 0; fi
if [ "$*" = "debug config --pure" ]; then
  [ -f AGENTS.md ] && agents=true || agents=false
  echo "INFO resolving config"
  printf '{{"permission": {permission}, "instructions": ["AGENTS.md"], "home": "%s", "config_home": "%s", "data_home": "%s", "path": "%s", "cwd": "%s", "has_agents": %s}}' \\
    "$HOME" "$XDG_CONFIG_HOME" "$XDG_DATA_HOME" "$PATH" "$PWD" "$agents"
  exit 0
fi
echo "unexpected arguments: $*" >&2
exit 3
"""


def _fake_kilo(directory, version="7.8.18", permission='{"external_directory": "ask"}'):
    directory.mkdir(parents=True, exist_ok=True)
    binary = directory / "kilo"
    binary.write_text(FAKE_KILO.format(version=version, permission=permission))
    binary.chmod(0o755)
    return str(binary)


@pytest.fixture
def template(tmp_path):
    directory = tmp_path / "template"
    directory.mkdir()
    (directory / "AGENTS.md").write_text("- Never commit .env files or secrets\n")
    return directory


def test_resolve_config_runs_in_a_copy_of_the_template_with_an_empty_home(tmp_path, template):
    binary = _fake_kilo(tmp_path / "bin")
    scratch = tmp_path / "scratch"
    scratch.mkdir()

    resolved = resolve_config(binary, template, scratch)

    assert resolved["has_agents"] is True
    assert resolved["cwd"] == str(scratch / "project")
    assert resolved["home"] == str(scratch / "home")
    assert resolved["config_home"] == str(scratch / "home" / ".config")
    assert resolved["data_home"] == str(scratch / "home" / ".local/share")
    assert resolved["path"].split(":")[0] == str(tmp_path / "bin")
    assert (scratch / "home").is_dir()
    assert (scratch / "project" / "AGENTS.md").is_file()


def test_the_template_has_no_say_in_which_kilo_is_compared(tmp_path, template, monkeypatch):
    """A relative path means the same file there as it does in the folder the check is run in."""
    write_script(tmp_path / "bin/kilo", Path(_fake_kilo(tmp_path / "bin")).read_text().replace("#!/bin/sh", "#!/usr/bin/env sh"))
    _fake_kilo(template / "bin", version="0.0.0", permission='"planted"')
    monkeypatch.chdir(tmp_path)

    scratch = tmp_path / "scratch"
    scratch.mkdir()

    resolved = resolve_config("bin/kilo", template, scratch)

    assert resolved["permission"] == {"external_directory": "ask"}
    assert resolved["path"].split(":")[0] == str(tmp_path / "bin")


def test_what_kilo_would_run_in_a_template_is_not_copied(tmp_path, template):
    """Its runtime takes modules from the folder it's started in, and it runs the frontmatter of a file that starts `---js`."""
    files = {
        "tsconfig.json": b"{}",
        "JSConfig.json": b"{}",  # a Mac's disk opens it under its usual name too
        "package.json": b'{"name": "esprima", "exports": "./x.js"}',
        "node_modules/esprima.js": b"",
        ".kilo/agents/code.md": b"---js\n{}\n---\nNot UTF-8: \xff\n",
        ".kilo/commands/MORE.MD": b"---js\n{}\n---\nA Mac's disk opens it as more.md.\n",
        ".kilo/agents/plain.md": b"---\ndescription: d\n---\nNot UTF-8: \xff\n",
        ".kilo/agents/folder.md/x.txt": b"",
        "docs/js.md": b"---js\n{}\n---\nKilo reads no frontmatter here.\n",
        "x.js": b"",
    }
    for name, content in files.items():
        (template / name).parent.mkdir(parents=True, exist_ok=True)
        (template / name).write_bytes(content)

    resolve_config(_fake_kilo(tmp_path / "bin"), template, tmp_path)

    copied = {path.relative_to(tmp_path / "project").as_posix() for path in (tmp_path / "project").rglob("*") if path.is_file()}
    assert copied == {"AGENTS.md", ".kilo/agents/plain.md", ".kilo/agents/folder.md/x.txt", "docs/js.md", "x.js"}
    assert not (tmp_path / "project/node_modules").exists()
    assert (template / ".kilo/agents/code.md").exists()  # the template itself is left as it is


@pytest.mark.parametrize("above, said", [
    ("node_modules", "is above the copy of the template, where Kilo could run code from it. Remove it, or set TMPDIR to a folder with none above it."),
    (".kilo", "is above the project, where the harness would read it as instructions or config the eval never declared. "
              "Remove it, or set TMPDIR to a folder with none above it."),
])  # fmt: skip
def test_no_runtime_is_started_below_what_kilo_would_read_or_run(tmp_path, template, above, said):
    """Another user of the machine can put it in a shared TMPDIR."""
    (tmp_path / above).mkdir()
    write_script(tmp_path / "bin/kilo", f"touch {tmp_path}/started\n")
    scratch = tmp_path / "scratch"
    scratch.mkdir()

    with pytest.raises(RuntimeError) as raised:
        resolve_config(str(tmp_path / "bin/kilo"), template, scratch)

    assert str(raised.value) == f"{tmp_path / above} {said}"
    assert not (tmp_path / "started").exists()


def test_a_runtime_is_asked_its_version_in_the_users_home(tmp_path, monkeypatch):
    """A version file in the folder the check is run in then decides nothing."""
    from whitney.parity import runtime_version

    write_script(tmp_path / "project/kilo", "pwd\n")
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path / "project")

    assert runtime_version("./kilo") == str(tmp_path / "home")


def test_resolve_config_failure_carries_kilo_stderr(tmp_path, template):
    from whitney import parity

    binary = tmp_path / "broken"
    binary.write_text("#!/bin/sh\necho 'config is invalid' >&2\nexit 2\n")
    binary.chmod(0o755)
    with pytest.raises(RuntimeError, match=f"{binary} debug config failed: config is invalid"):
        parity.resolve_config(str(binary), template, tmp_path)


def test_runtime_version_is_stripped(tmp_path):
    from whitney.parity import runtime_version

    assert runtime_version(_fake_kilo(tmp_path / "bin", version="7.8.18")) == "7.8.18"


def test_difference_message_shows_both_values_as_json():
    assert compare_resolved({"instructions": ["a.md"]}, {"instructions": None}) == [
        'instructions: CLI=["a.md"] other=null'
    ]


def test_main_reports_parity_when_both_runtimes_agree(tmp_path, template, capsys):
    from whitney.parity import main

    cli, other = _fake_kilo(tmp_path / "cli"), _fake_kilo(tmp_path / "ext")

    assert main(["--cli", cli, "--other", other, "--template", str(template)]) == 0
    assert capsys.readouterr().out.splitlines() == ["versions: CLI 7.8.18, other 7.8.18", "parity OK"]


def test_main_lists_every_difference_and_fails(tmp_path, template, capsys):
    from whitney.parity import main

    cli = _fake_kilo(tmp_path / "cli", version="7.8.18")
    other = _fake_kilo(tmp_path / "ext", version="7.9.0", permission='{"external_directory": "allow"}')

    assert main(["--cli", cli, "--other", other, "--template", str(template)]) == 1
    assert capsys.readouterr().out.splitlines() == [
        "versions: CLI 7.8.18, other 7.9.0",
        "runtime versions differ: {'CLI': '7.8.18', 'other': '7.9.0'}",
        'permission: CLI={"external_directory": "ask"} other={"external_directory": "allow"}',
        "2 difference(s)",
    ]


def test_main_requires_both_runtimes(capsys):
    from whitney.parity import main

    with pytest.raises(SystemExit):
        main(["--cli", "kilo"])
    assert "--other" in capsys.readouterr().err


def test_main_requires_the_cli_too(capsys):
    from whitney.parity import main

    with pytest.raises(SystemExit):
        main(["--other", "kilo"])
    assert "--cli" in capsys.readouterr().err


def test_main_uses_the_template_folder_by_default(tmp_path, template, monkeypatch, capsys):
    from whitney.parity import main

    cli, other = _fake_kilo(tmp_path / "cli"), _fake_kilo(tmp_path / "ext")
    moved = tmp_path / "moved"
    template.rename(moved)
    (tmp_path / "template").mkdir()
    moved.rename(tmp_path / "template" / "kilo")  # the default is the Kilo target's template
    monkeypatch.chdir(tmp_path)

    assert main(["--cli", cli, "--other", other]) == 0


def test_runtime_sees_its_own_folder_then_the_standard_system_paths(tmp_path, template):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    resolved = resolve_config(_fake_kilo(tmp_path / "bin"), template, scratch)
    assert resolved["path"].split(":") == [str(tmp_path / "bin"), "/usr/local/bin", "/usr/bin", "/bin", "/opt/homebrew/bin"]


def test_help_describes_the_check_and_both_runtimes(capsys):
    from whitney.parity import main

    with pytest.raises(SystemExit):
        main(["--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert "Check that two Kilo runtimes (e.g. the CLI and the VS Code extension's bundled runtime) resolve the template the same way." in text
    assert "path to the Kilo CLI binary" in text
    assert "manual check" not in text  # only the docstring's first line, not the whole module docs
    assert "path to the other runtime, e.g. the extension's bundled kilo" in text


def test_a_runtime_that_hangs_is_stopped(tmp_path, template, monkeypatch):
    import subprocess

    from whitney import parity

    binary = tmp_path / "hangs"
    binary.write_text("#!/bin/sh\nsleep 5\n")
    binary.chmod(0o755)
    monkeypatch.setattr(parity, "DEBUG_CONFIG_TIMEOUT", 0.5)
    monkeypatch.setattr(parity, "VERSION_TIMEOUT", 0.5)

    with pytest.raises(subprocess.TimeoutExpired):
        parity.resolve_config(str(binary), template, tmp_path)
    with pytest.raises(subprocess.TimeoutExpired):
        parity.runtime_version(str(binary))


def test_a_failure_quotes_the_last_500_characters_of_stderr(tmp_path, template):
    from whitney import parity

    binary = tmp_path / "broken"
    binary.write_text("#!/bin/sh\nprintf '%0100d' 0 >&2\nprintf 'y%.0s' $(seq 500) >&2\nexit 2\n")
    binary.chmod(0o755)
    with pytest.raises(RuntimeError) as raised:
        parity.resolve_config(str(binary), template, tmp_path)
    assert str(raised.value) == f"{binary} debug config failed: {'y' * 500}"


def test_the_default_template_is_the_shipped_one_wherever_it_runs(tmp_path, monkeypatch, capsys):
    from whitney.parity import main

    cli = _fake_kilo(tmp_path / "cli")
    monkeypatch.chdir(tmp_path)  # "template/kilo" relative to here doesn't exist

    assert main(["--cli", cli, "--other", cli]) == 0


RULES_BY_ABSOLUTE_PATH = """#!/bin/sh
if [ "$1" = "--version" ]; then echo "7.8.18"; exit 0; fi
if [ "$*" = "debug config --pure" ]; then
  printf '{"permission": {"external_directory": "ask"}, "instructions": ["%s/.kilo/rules/team.md"]}' "$PWD"
  exit 0
fi
exit 3
"""

DROPS_THE_CONFIG = """#!/bin/sh
if [ "$1" = "--version" ]; then echo "7.8.18"; exit 0; fi
if [ "$*" = "debug config --pure" ]; then printf '{"permission": null, "instructions": null}'; exit 0; fi
exit 3
"""


def _with_rules(template):
    (template / ".kilo/rules").mkdir(parents=True)
    (template / ".kilo/rules/team.md").write_text("- A rule the team added\n")
    return template


def test_the_project_path_is_replaced_in_the_compared_values(tmp_path, template):
    """Kilo lists a rules file by its absolute path, which differs between the two temp copies."""
    _with_rules(template)
    binary = write_script(tmp_path / "bin/kilo", RULES_BY_ABSOLUTE_PATH)
    scratch = tmp_path / "scratch"
    scratch.mkdir()

    resolved = resolve_config(str(binary), template, scratch)

    assert resolved["instructions"] == ["<project>/.kilo/rules/team.md"]
    assert resolved["permission"] == {"external_directory": "ask"}


def test_the_project_path_is_normalised_when_the_scratch_is_behind_a_symlink(tmp_path, template):
    """macOS puts the temp dir behind a symlink, so Kilo reports the resolved path, not the one passed in."""
    _with_rules(template)
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    binary = write_script(tmp_path / "bin/kilo", RULES_BY_ABSOLUTE_PATH)
    scratch = link / "scratch"
    scratch.mkdir()

    resolved = resolve_config(str(binary), template, scratch)

    assert resolved["instructions"] == ["<project>/.kilo/rules/team.md"]


def test_main_reports_parity_for_a_template_with_rules_listed_by_absolute_path(tmp_path, template, capsys):
    """Each side resolves in its own temp folder, so without normalisation the paths never match."""
    from whitney.parity import main

    _with_rules(template)
    binary = str(write_script(tmp_path / "bin/kilo", RULES_BY_ABSOLUTE_PATH))

    assert main(["--cli", binary, "--other", binary, "--template", str(template)]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "parity OK"


@pytest.mark.parametrize("config", [
    '{"permission": {"external_directory": "ask"}}',
    '{"instructions": ["AGENTS.md"]}',
])  # fmt: skip
def test_resolve_config_stops_when_kilo_drops_a_config_that_set_rules(tmp_path, template, config):
    """Two nulls would compare equal, so the team would read "parity OK" with nothing compared."""
    (template / "kilo.jsonc").write_text(config)
    binary = write_script(tmp_path / "bin/kilo", DROPS_THE_CONFIG)
    scratch = tmp_path / "scratch"
    scratch.mkdir()

    with pytest.raises(RuntimeError) as raised:
        resolve_config(str(binary), template, scratch)
    assert str(raised.value) == (
        f"{binary} resolved no permission and no instructions, though {template / 'kilo.jsonc'} sets one of them. "
        "Kilo dropped the whole config, most likely over a file it names that the copy leaves out. "
        "Parity would compare nothing."
    )


def test_resolve_config_does_not_stop_when_the_config_declares_no_permission_or_instructions(tmp_path, template):
    """A config that sets neither has lost nothing when Kilo resolves neither, so there is nothing to stop for."""
    (template / "kilo.jsonc").write_text('{"model": "sonnet"}')
    binary = write_script(tmp_path / "bin/kilo", DROPS_THE_CONFIG)
    scratch = tmp_path / "scratch"
    scratch.mkdir()

    assert resolve_config(str(binary), template, scratch) == {"permission": None, "instructions": None}


def test_resolve_config_keeps_going_when_the_declared_config_still_resolves(tmp_path, template):
    (template / "kilo.jsonc").write_text('{"permission": {"external_directory": "ask"}}')
    binary = _fake_kilo(tmp_path / "bin")
    scratch = tmp_path / "scratch"
    scratch.mkdir()

    assert resolve_config(binary, template, scratch)["permission"] == {"external_directory": "ask"}


def test_main_prints_the_stop_without_a_traceback_and_names_the_copy(tmp_path, template, monkeypatch, capsys):
    """A folder above the copy makes resolve_config raise; the user should see the advice, not a traceback."""
    from whitney import parity

    controlled = tmp_path / "tmp"
    controlled.mkdir()
    (controlled / ".kilo").mkdir()  # above both temp copies main makes under TMPDIR
    monkeypatch.setattr(parity.tempfile, "tempdir", str(controlled))
    binary = _fake_kilo(tmp_path / "bin")

    assert parity.main(["--cli", binary, "--other", binary, "--template", str(template)]) == 1

    captured = capsys.readouterr()
    assert "Traceback" not in captured.out and "Traceback" not in captured.err
    assert "is above the copy of the template" in captured.err
    assert "above the project" not in captured.err
    assert "the eval never declared" not in captured.err


def test_help_describes_each_option(capsys, monkeypatch):
    import re

    from whitney.parity import main

    monkeypatch.setenv("COLUMNS", "200")  # one line per option
    with pytest.raises(SystemExit):
        main(["--help"])
    out = capsys.readouterr().out
    assert "\nCheck that two Kilo runtimes" in out
    assert re.search(r"--cli CLI +path to the Kilo CLI binary\n", out)
    assert re.search(r"--other OTHER +path to the other runtime, e.g. the extension's bundled kilo\n", out)
    assert re.search(r"--template TEMPLATE +the template to resolve \(default: the shipped Kilo template\)\n", out)


def test_the_templates_config_is_read_as_utf8_whatever_the_locale(tmp_path, template, ascii_locale, capsys):
    from whitney.parity import main

    (template / "kilo.jsonc").write_text('{"permission": {"external_directory": "ask"}}  // R\u00e8gle\n', encoding="utf-8")
    binary = _fake_kilo(tmp_path / "bin")

    assert main(["--cli", binary, "--other", binary, "--template", str(template)]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "parity OK"
