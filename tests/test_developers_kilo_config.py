"""The tests ignore the Kilo config of whoever runs them (no_developer_kilo_config in tests/conftest.py, #221)."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
KEY = "made-up-key-0123456789"
RUNS_KILO = "test_agent.py::test_local_agent_gives_kilo_the_provider_key_overlay"  # it compares all the provider settings a run is given


@pytest.mark.parametrize("config_home", [None, "xdg"], ids=["in-home", "in-xdg-config-home"])
def test_a_developers_kilo_config_doesnt_fail_a_test_or_show_its_key(tmp_path, config_home):
    """A test that runs Whitney's kilo agent, in a pytest of its own started by a developer whose config holds a key."""
    folder = tmp_path / (config_home or ".config") / "kilo"
    folder.mkdir(parents=True)
    (folder / "kilo.json").write_text(json.dumps({"provider": {"corp": {"options": {"apiKey": KEY}}}}))
    env = {name: value for name, value in os.environ.items() if name != "XDG_CONFIG_HOME"} | {"HOME": str(tmp_path)}
    if config_home:
        env["XDG_CONFIG_HOME"] = str(tmp_path / config_home)

    ran = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--basetemp={tmp_path / 'tmp'}", str(TESTS / RUNS_KILO)],
        cwd=TESTS.parent, env=env, capture_output=True, text=True, timeout=60,
    )

    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert KEY not in ran.stdout + ran.stderr
