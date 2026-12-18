"""What a local run in a temporary HOME is told about the user's version managers."""

from pathlib import Path

import pytest

from whitney.version_managers import copy_global_versions, version_manager_env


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


def test_without_a_global_version_list_the_runs_home_stays_empty(tmp_path):
    user, run = tmp_path / "user", tmp_path / "run"
    (user / ".tool-versions").mkdir(parents=True)  # a folder by that name is not a version list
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
