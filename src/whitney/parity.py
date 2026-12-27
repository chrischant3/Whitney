"""Check that two Kilo runtimes (e.g. the CLI and the VS Code extension's bundled runtime) resolve the template the same way.

    python -m whitney.parity --cli "$(which kilo)" --other /path/to/extension/kilo [--template template/kilo]

The evals run against the CLI. This is the automated half of the evidence
that their results carry over to the VS Code extension: same runtime version,
and the same permission and instructions resolved from the same template.
The other half is the manual check in docs/vscode-manual-check.md.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from whitney import targets
from whitney.agent import MODULE_SOURCES, check_no_inherited_instructions, module_source, version_env
from whitney.project_files import CONFIG_PATHS, _has_code_for_frontmatter
from whitney.static_checks import parse_jsonc
from whitney.version_managers import neutral_folder, program

COMPARED_KEYS = ("permission", "instructions")
# Stands in for each side's own project path in the compared values, so two sides that name a file by
# its absolute path (as Kilo lists its rules files) compare equal when they truly resolve the same file.
PROJECT_PLACEHOLDER = "<project>"
# check_no_inherited_instructions is shared with the eval runs, where its wording is right; parity has
# no eval and resolves a copy of the template, so main rewrites the phrase for what it is doing here.
INHERITED_ABOVE_PROJECT = "is above the project, where the harness would read it as instructions or config the eval never declared"
INHERITED_ABOVE_COPY = "is above the copy of the template, where the harness would read it as instructions or config this parity check never declared"
# Seconds before a runtime that hangs is stopped, so the check fails instead of waiting forever.
DEBUG_CONFIG_TIMEOUT = 120
VERSION_TIMEOUT = 60


def resolve_config(binary: str, template_dir: Path, scratch: Path) -> dict:
    """Run `<binary> debug config` in a copy of the template, with an empty HOME.

    The empty HOME keeps the caller's own global Kilo config out of the result,
    so only the template (plus Kilo's defaults) is resolved. `binary` is found
    before it is started there, so it's never one of the template's own files.
    `debug config` has no --dir, so it has to start in the copy. The copy leaves
    out what Kilo would run there: MODULE_SOURCES, and a file with code for its
    frontmatter. If the template's Kilo config names one of them, Kilo drops the
    whole config, so this stops rather than report parity on two empty configs.
    Each side's own project path is replaced in the compared values by
    PROJECT_PLACEHOLDER, so two sides that name a file by its absolute path
    (as Kilo lists its rules files) compare equal when they truly match.

    Raises:
        RuntimeError: Kilo fails; a folder above the copy holds something that
            Kilo would read as config or run; or Kilo resolved no permission and
            no instructions though the template's Kilo config set one of them.
    """
    command = program(binary)
    project = scratch / "project"
    home = scratch / "home"
    shutil.copytree(template_dir, project, ignore=lambda _, names: [name for name in names if name.casefold() in MODULE_SOURCES])
    for path in list(project.rglob("*.[mM][dD]")):
        if path.is_file() and _has_code_for_frontmatter(path.relative_to(project).as_posix(), path.read_bytes().decode(errors="replace")):
            path.unlink()
    check_no_inherited_instructions(project)
    if above := module_source(project):
        raise RuntimeError(
            f"{above} is above the copy of the template, where Kilo could run code from it. "
            "Remove it, or set TMPDIR to a folder with none above it."
        )
    home.mkdir()
    env = {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local/share"),
        "PATH": os.pathsep.join(
            [str(Path(command[-1]).absolute().parent), "/usr/local/bin", "/usr/bin", "/bin", "/opt/homebrew/bin"]
        ),
    }
    result = subprocess.run(
        [*command, "debug", "config", "--pure"], cwd=project, env=env, capture_output=True, text=True, timeout=DEBUG_CONFIG_TIMEOUT
    )
    if result.returncode != 0:
        raise RuntimeError(f"{binary} debug config failed: {result.stderr.strip()[-500:]}")
    resolved = json.loads(result.stdout[result.stdout.index("{") :])
    for key in COMPARED_KEYS:
        if resolved.get(key) is not None:
            # Kilo runs with cwd=project and lists files by absolute path; a process reads its own cwd as the
            # physical path (POSIX getcwd resolves symlinks), so the path to replace is always project.resolve().
            blob = json.dumps(resolved[key]).replace(str(project.resolve()), PROJECT_PLACEHOLDER)
            resolved[key] = json.loads(blob)
    if (declared := _config_setting_rules(template_dir)) and not any(resolved.get(key) for key in COMPARED_KEYS):
        raise RuntimeError(
            f"{binary} resolved no permission and no instructions, though {declared} sets one of them. "
            "Kilo dropped the whole config, most likely over a file it names that the copy leaves out. "
            "Parity would compare nothing."
        )
    return resolved


def _config_setting_rules(template_dir: Path) -> Path | None:
    """The template's Kilo config file if it sets `permission` or `instructions`, else None.

    Only the first config in CONFIG_PATHS order is read, as Kilo loads only that one.
    """
    for name in CONFIG_PATHS:
        path = template_dir / name
        if path.is_file():
            config = parse_jsonc(path.read_text(encoding="utf-8")) or {}
            return path if config.get("permission") or config.get("instructions") else None
    return None


def runtime_version(binary: str) -> str:
    """`<binary> --version`, stripped."""
    ask = [*program(binary), "--version"]
    return subprocess.run(ask, cwd=neutral_folder(), env=version_env(), capture_output=True, text=True, timeout=VERSION_TIMEOUT).stdout.strip()


def compare_resolved(cli: dict, other: dict, keys: tuple[str, ...] = COMPARED_KEYS) -> list[str]:
    """Differences between two resolved configs in the keys that decide permissions and instructions."""
    return [
        f"{key}: CLI={json.dumps(cli.get(key))} other={json.dumps(other.get(key))}"
        for key in keys
        if cli.get(key) != other.get(key)
    ]


def main(argv: list[str] | None = None) -> int:
    """Compare the two runtimes; print the differences; return 1 if there are any."""
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--cli", required=True, help="path to the Kilo CLI binary")
    p.add_argument("--other", required=True, help="path to the other runtime, e.g. the extension's bundled kilo")
    p.add_argument("--template", default=str(targets.template_dir("kilo")), help="the template to resolve (default: the shipped Kilo template)")
    args = p.parse_args(argv)

    problems = []
    versions = {name: runtime_version(path) for name, path in (("CLI", args.cli), ("other", args.other))}
    print(f"versions: CLI {versions['CLI']}, other {versions['other']}")
    if versions["CLI"] != versions["other"]:
        problems.append(f"runtime versions differ: {versions}")

    try:
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            cli_cfg = resolve_config(args.cli, Path(args.template), Path(a))
            other_cfg = resolve_config(args.other, Path(args.template), Path(b))
    except RuntimeError as error:
        print(str(error).replace(INHERITED_ABOVE_PROJECT, INHERITED_ABOVE_COPY), file=sys.stderr)
        return 1
    problems += compare_resolved(cli_cfg, other_cfg)

    for problem in problems:
        print(problem)
    print("parity OK" if not problems else f"{len(problems)} difference(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
