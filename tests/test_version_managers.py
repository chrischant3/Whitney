"""What a local run in a temporary HOME is told about the user's version managers, and which program Whitney starts through them."""

import os
from pathlib import Path

import pytest

from conftest import write_script
from whitney import version_managers
from whitney.version_managers import absolute_path, copy_global_versions, names_a_program, neutral_folder, program, version_manager_env


@pytest.mark.parametrize(
    "variable, folder",
    [
        ("ASDF_DATA_DIR", ".asdf"),
        ("MISE_DATA_DIR", ".local/share/mise"),
        ("RBENV_ROOT", ".rbenv"),
        ("PYENV_ROOT", ".pyenv"),
        ("NVM_DIR", ".nvm"),
    ],
)
def test_a_managers_folder_in_home_is_named_by_its_own_variable(tmp_path, variable, folder):
    (tmp_path / folder).mkdir(parents=True)

    assert version_manager_env({"HOME": str(tmp_path)}) == {variable: str(tmp_path / folder)}


def test_no_manager_folders_and_nothing_set_adds_nothing(tmp_path):
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".asdf").write_text("a file, not an install\n")

    assert version_manager_env({"HOME": str(tmp_path)}) == {}


def test_mise_follows_the_users_xdg_data_folder(tmp_path):
    (tmp_path / "data" / "mise").mkdir(parents=True)
    (tmp_path / ".local" / "share" / "mise").mkdir(parents=True)

    assert version_manager_env({"HOME": str(tmp_path), "XDG_DATA_HOME": str(tmp_path / "data")}) == {
        "MISE_DATA_DIR": str(tmp_path / "data" / "mise")
    }


def test_a_root_the_user_set_wins_over_the_folder_in_home(tmp_path):
    (tmp_path / ".pyenv").mkdir()

    assert version_manager_env({"HOME": str(tmp_path), "PYENV_ROOT": "/opt/pyenv"}) == {"PYENV_ROOT": "/opt/pyenv"}


def test_version_pins_the_user_set_are_kept_and_other_variables_are_not(tmp_path):
    environ = {
        "HOME": str(tmp_path),
        "ASDF_ELIXIR_VERSION": "1.17.3",
        "MISE_NODE_VERSION": "22",
        "RBENV_VERSION": "3.3.0",
        "PYENV_VERSION": "3.12.1",
        "ASDF_CONFIG_FILE": "/home/me/.asdfrc",
        "MISE_GLOBAL_CONFIG_FILE": "/home/me/mise.toml",
        "MISE_ENV": "production",
        "XASDF_ELIXIR_VERSION": "no",
        "ASDF_ELIXIR_VERSION_X": "no",
    }

    assert version_manager_env(environ) == {
        "ASDF_ELIXIR_VERSION": "1.17.3",
        "MISE_NODE_VERSION": "22",
        "RBENV_VERSION": "3.3.0",
        "PYENV_VERSION": "3.12.1",
    }


def test_the_global_version_list_is_copied_into_the_runs_home(tmp_path):
    user, run = tmp_path / "user", tmp_path / "run"
    user.mkdir()
    run.mkdir()
    (user / ".tool-versions").write_text("elixir 1.17.3\nerlang 27.1\n")

    copy_global_versions(run, {"HOME": str(user)})

    assert [path.name for path in run.iterdir()] == [".tool-versions"]
    assert (run / ".tool-versions").read_text() == "elixir 1.17.3\nerlang 27.1\n"


def test_a_folder_named_tool_versions_is_not_copied_into_the_runs_home(tmp_path):
    user, run = tmp_path / "user", tmp_path / "run"
    (user / ".tool-versions").mkdir(parents=True)
    run.mkdir()

    copy_global_versions(run, {"HOME": str(user)})

    assert list(run.iterdir()) == []


def test_without_home_the_users_home_folder_is_read(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    (tmp_path / ".rbenv").mkdir()
    (tmp_path / ".tool-versions").write_text("ruby 3.3.0\n")
    run = tmp_path / "run"
    run.mkdir()

    copy_global_versions(run, {})

    assert version_manager_env({}) == {"RBENV_ROOT": str(tmp_path / ".rbenv")}
    assert (run / ".tool-versions").read_text() == "ruby 3.3.0\n"


# Which program a name stands for


@pytest.fixture
def user(tmp_path):
    """The environment of a user whose HOME has a manager's shims first on PATH."""
    home = tmp_path / "home"
    (home / "shims").mkdir(parents=True)
    return {"HOME": str(home), "PATH": f"{home}/shims:{home}/manager:/usr/bin:/bin"}


def _manager(user: dict[str, str], name: str, answer: str) -> Path:
    """A version manager's program, which answers `which claude` with `answer`, a line of shell, when asked in the user's home."""
    home = user["HOME"]
    return write_script(Path(home) / "manager" / name, f'[ "$*" = "which claude" ] && [ "$PWD" = "{home}" ] || exit 9\n{answer}\n')


# As the real ones write them: asdf 0.14.1 and 0.18.0, nodenv 1.3.0, pyenv 2.3.0 and rbenv (checked 2026-12-25).
SHIMS = {
    "asdf by its path": ("asdf", '# asdf-plugin: nodejs 22.0.0\nexec {manager} exec "claude" "$@" # asdf_allow: \' asdf \'\n'),
    "asdf by its name": ("asdf", '# asdf-plugin: nodejs 22.0.0\nexec asdf exec "claude" "$@"'),
    **{name: (name, 'set -e\nprogram="${{0##*/}}"\nexport ROOT="/x"\nexec "{manager}" exec "$program" "$@"\n') for name in ("nodenv", "pyenv", "rbenv")},
}


@pytest.mark.parametrize("name, shim", SHIMS.values(), ids=SHIMS)
def test_a_shims_name_stands_for_the_program_its_manager_starts_in_the_users_home(user, name, shim):
    real = write_script(Path(user["HOME"]) / "installs/22.0.0/bin/claude", "exit\n")
    manager = _manager(user, name, f"echo {real}")
    write_script(Path(user["HOME"]) / "shims/claude", "#!/usr/bin/env bash\n" + shim.format(manager=manager))

    assert program("claude", user) == [str(real)]


@pytest.mark.parametrize("link, name", [("mise", "mise"), ("volta-shim", "volta")])
def test_a_shim_that_is_a_link_to_its_manager_is_followed_too(user, link, name):
    """As mise 2026.12.18 and Volta 2.0.2 make them."""
    home = Path(user["HOME"])
    real = write_script(home / "installs/claude", "exit\n")
    manager = _manager(user, name, f"echo {real}")
    if link != name:
        write_script(home / "manager" / link, "exit 9\n")
    (home / "shims/claude").symlink_to(home / "manager" / link)

    assert program("claude", user) == [str(real)]
    assert program(name, user) == [str(manager)]  # the manager itself is no shim


@pytest.mark.parametrize("names", [["mise", "mise-v2026.12.18-linux-x64"], ["mise-v2026.12.18-linux-x64"], ["mise.bin"]])
def test_mise_is_known_by_the_other_names_it_answers_to(user, names):
    """A release's file kept under its own name, with or without a link called `mise`. mise's shims lead to the name it's started by."""
    home = Path(user["HOME"])
    real = write_script(home / "installs/claude", "exit\n")
    _manager(user, names[-1], f"echo {real}")
    if len(names) > 1:
        (home / "manager" / names[0]).symlink_to(names[-1])
    (home / "mise-shims").mkdir()
    (home / "mise-shims/claude").symlink_to(home / "manager" / names[0])
    (home / "shims/claude").symlink_to("../mise-shims/claude")  # one of the user's own, to the shim

    assert program("claude", user) == [str(real)]
    assert program(names[0], user) == [str(home / "manager" / names[0])]


def test_a_program_that_is_no_shim_stands_for_itself(user):
    """Only a shim's last line hands over to a manager; a script that mentions one doesn't."""
    file = write_script(Path(user["HOME"]) / "shims/claude", "# exec asdf exec claude\nasdf exec claude\n")

    assert program("claude", user) == [str(file)]


def test_a_program_the_user_may_start_but_not_read_stands_for_itself(user):
    """As a shared machine's admin may install one. It can't be a script, whose interpreter has to read it."""
    file = write_script(Path(user["HOME"]) / "shims/claude", "exit\n")
    file.chmod(0o111)

    assert program("claude", user) == [str(file)]


def test_only_the_start_of_a_program_is_searched_for_a_manager(user):
    """A harness can be hundreds of megabytes, and hold any text."""
    file = write_script(Path(user["HOME"]) / "shims/claude", "#\n" * 200_000 + 'exec asdf exec "claude" "$@"\n')

    assert program("claude", user) == [str(file)]


def test_a_manager_that_asks_a_question_gets_no_answer(user, stdin_is_a_pipe):
    """mise asks whether to trust a config when it can."""
    real = write_script(Path(user["HOME"]) / "installs/claude", "exit\n")
    _manager(user, "asdf", f"[ /dev/stdin -ef /dev/null ] && echo {real}")
    write_script(Path(user["HOME"]) / "shims/claude", 'exec asdf exec "claude" "$@"\n')

    assert program("claude", user) == [str(real)]


def test_a_program_given_by_its_path_is_found_from_whitneys_own_folder(user, tmp_path, monkeypatch):
    """It may be started in another folder, where a relative path would name another file."""
    write_script(tmp_path / "bin/kilo", "exit\n")
    monkeypatch.chdir(tmp_path)

    assert program("./bin/kilo", user) == [str(tmp_path / "bin/kilo")]
    assert program("./kilo", user) == [str(tmp_path / "kilo")]  # there is none, and starting it says so


def test_a_name_that_isnt_on_path_is_left_as_it_is(user):
    assert program("claude", user) == ["claude"]


@pytest.mark.parametrize("answer, said", [
    ("echo No version is set for command claude >&2; exit 1", "No version is set for command claude"),
    ("echo tools/bin/claude", "tools/bin/claude"),  # a path in whatever folder it's started in
    ("echo /nowhere/claude", "/nowhere/claude"), ("echo $HOME/shims/claude", "HOME/shims/claude"), ("", "it said nothing"),
])
def test_a_manager_that_names_no_program_is_an_error_that_says_what_it_said(user, tmp_path, monkeypatch, answer, said):
    write_script(tmp_path / "tools/bin/claude", "exit\n")
    monkeypatch.chdir(tmp_path)
    manager = _manager(user, "asdf", answer)
    shim = write_script(Path(user["HOME"]) / "shims/claude", f'exec {manager} exec "claude" "$@"\n')

    with pytest.raises(OSError) as raised:
        program("claude", user)

    assert str(raised.value) == (
        f"{shim} is a version manager's shim, and `{manager} which claude` named no program in {user['HOME']}: "
        f"{said.replace('HOME', user['HOME'])}. Set a version there: a project's own version file doesn't decide which one Whitney starts. "
        "To set it, run `asdf set -u nodejs <version>` (`asdf global nodejs <version>` before asdf 0.16), giving the one that has `claude`"
    )


@pytest.mark.parametrize("name, how", [("nodenv", "`nodenv global <version>`"), ("pyenv", "`pyenv global <version>`"), ("rbenv", "`rbenv global <version>`")])
def test_the_error_says_how_to_set_a_version_with_the_manager_that_has_none(user, name, how):
    write_script(Path(user["HOME"]) / "shims/kilo", f'exec {_manager(user, name, "exit 1")} exec "kilo" "$@"\n')

    with pytest.raises(OSError, match=rf"\. To set it, run {how}, giving the one that has `kilo`$"):
        program("kilo", user)


@pytest.mark.parametrize("file, manager, how", [
    ("mise", "mise", "`mise use --global node@<version>`"), ("mise-v2026.12.18-linux-x64", "mise", "`mise use --global node@<version>`"),
    ("volta-shim", "volta", "`volta install <package>`"),
])
def test_the_error_says_it_for_a_manager_whose_shims_are_links_too(user, file, manager, how):
    bin_dir = Path(user["HOME"]) / "manager"
    for name in {file, manager}:
        write_script(bin_dir / name, "exit 1\n")
    (Path(user["HOME"]) / "shims").mkdir(exist_ok=True)
    (Path(user["HOME"]) / "shims/kilo").symlink_to(bin_dir / file)

    with pytest.raises(OSError, match=rf"\. To set it, run {how}, giving the one that has `kilo`$"):
        program("kilo", user)


def test_a_shim_whose_manager_is_gone_is_an_error_that_names_it(user):
    write_script(Path(user["HOME"]) / "shims/claude", 'exec /nowhere/asdf exec "claude" "$@"\n')

    with pytest.raises(OSError, match=r"named no program in .*: .*No such file or directory: '/nowhere/asdf'\. Set a version there"):
        program("claude", user)


def test_a_manager_that_hangs_is_an_error(user, monkeypatch):
    monkeypatch.setattr(version_managers, "WHICH_TIMEOUT", 0.2)
    manager = _manager(user, "asdf", "exec sleep 5")
    write_script(Path(user["HOME"]) / "shims/claude", f'exec {manager} exec "claude" "$@"\n')

    with pytest.raises(OSError, match=r"named no program in .* timed out after 0\.2 seconds\. Set a version there"):
        program("claude", user)


def test_neither_a_name_nor_its_manager_is_looked_for_in_the_current_folder(user, tmp_path, monkeypatch):
    write_script(tmp_path / "bin/claude", "exit\n")
    monkeypatch.chdir(tmp_path)
    real = write_script(Path(user["HOME"]) / "installs/claude", "exit\n")
    _manager(user, "asdf", f'[ "$PATH" = "{user["PATH"]}" ] && echo {real}')
    write_script(Path(user["HOME"]) / "shims/claude", 'exec asdf exec "claude" "$@"\n')

    assert program("claude", {**user, "PATH": f"./bin:{user['PATH']}:"}) == [str(real)]


@pytest.mark.parametrize("shebang, options", [
    ("#!/usr/bin/env node", []), ("#! /usr/bin/env -S node --no-warnings --stack-size=2000", ["--no-warnings", "--stack-size=2000"]),
    ("#!/usr/bin/env -Snode", []),
])
def test_a_script_comes_after_the_interpreter_it_would_look_for_on_path(user, shebang, options):
    """That may be a shim as well, and `env` would start it in the project."""
    home = Path(user["HOME"])
    file = write_script(home / "manager/kilo", f"{shebang}\n")
    node = write_script(home / "installs/node", "exit\n")
    write_script(home / "manager/asdf", f'[ "$*" = "which node" ] && echo {node}\n')
    write_script(home / "shims/node", 'exec asdf exec "node" "$@"\n')

    assert program("kilo", user) == [str(node), *options, str(file)]


def test_a_script_behind_a_shim_gets_the_interpreter_beside_it(user):
    """The version it was installed in, as its manager gives it, and not another one that's on PATH."""
    home = Path(user["HOME"])
    write_script(home / "manager/node", "exit\n")
    real = write_script(home / "installs/22.0.0/bin/claude", "#!/usr/bin/env node\n")
    node = write_script(home / "installs/22.0.0/bin/node", "exit\n")
    _manager(user, "asdf", f"echo {real}")
    write_script(home / "shims/claude", 'exec asdf exec "claude" "$@"\n')

    assert program("claude", user) == [str(node), str(real)]


@pytest.mark.parametrize("shebang", ["#!/usr/bin/env no-such-interpreter", "#!/usr/bin/env -S sh=1 node", "#!/usr/bin/env -i sh", "#!/bin/sh -e"])
def test_a_script_whose_interpreter_isnt_found_on_path_is_started_as_it_is(user, shebang):
    file = write_script(Path(user["HOME"]) / "shims/kilo", f"{shebang}\n")

    assert program("kilo", user) == [str(file)]


@pytest.mark.parametrize("path, kept", [
    ("/usr/bin:/bin", "/usr/bin:/bin"), (":/usr/bin::./x:x/y:.:/bin:", "/usr/bin:/bin"),
    ("", os.defpath), ("./x", os.defpath),  # an empty PATH means the current folder
])
def test_only_absolute_path_entries_are_kept(path, kept):
    assert absolute_path({"PATH": path}) == kept


def test_without_a_path_the_systems_own_is_used():
    assert absolute_path({}) == os.defpath


def test_a_user_without_a_home_folder_has_the_root_for_neutral_ground(tmp_path):
    assert neutral_folder({"HOME": str(tmp_path)}) == tmp_path
    assert neutral_folder({"HOME": str(tmp_path / "none")}) == Path("/")


# Which version files name a program


@pytest.mark.parametrize("name", [".tool-versions", ".Tool-Versions", "a/b/.node-version", ".nvmrc", ".python-version", ".ruby-version"])
@pytest.mark.parametrize("version", [
    "nodejs path:./tools", "nodejs PATH:/x", "nodejs 22.0.0 path:x", "../../x", "3.12/../../x", "nodejs ref:../x", "..",
    "node {{ x }}", "{% x %}", "# node path:x",
])
def test_a_version_file_that_names_a_program_is_told_from_one_that_names_versions(name, version):
    assert names_a_program(name, f"python 3.12.1\n{version}\n")


@pytest.mark.parametrize("version", ["nodejs 22.0.0", "v22", "lts/hydrogen", "nodejs ref:feature/x", "3.12.1/envs/app", "system", "erlang 27.. # a..b", "{x}"])
def test_an_ordinary_version_file_names_no_program(version):
    assert not names_a_program(".tool-versions", f"python 3.12.1\n{version}\n")


def test_other_files_are_not_version_files():
    assert not names_a_program("docs/tool-versions", "path:../x") and not names_a_program(".node-version.md", "path:../x")


@pytest.mark.parametrize("name, named", [
    (".volta/hooks.json", True), ("a/.Volta/Hooks.json", True), ("x.volta/hooks.json", False), (".volta/hooks.json/x", False),
])
def test_voltas_hooks_are_commands_whatever_they_say(name, named):
    assert names_a_program(name, "{}") is named
