import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from inspect_ai.agent import AgentState
from inspect_ai.model import ChatMessageAssistant, ChatMessageUser, ContentReasoning, GenerateConfig, ModelOutput, ModelUsage, get_model

from whitney import kilo_models
from whitney.agent import COMPOSE_FILE, _run_kilo, _run_local, append_final_message, kilo, redact_run


def test_local_run_sets_pwd_to_sandbox_project():
    class Sandbox:
        calls = []

        async def exec(self, command, **kwargs):
            self.calls.append((command, kwargs))
            if command == ["pwd"]:
                return SimpleNamespace(stdout="/tmp/eval/project\n")
            return SimpleNamespace(returncode=0, stdout="{}", stderr="")

    state = SimpleNamespace(messages=[SimpleNamespace(text="test prompt")])
    sbox = Sandbox()

    run = asyncio.run(
        _run_kilo(sbox, state, "my-proxy/model-a", False, {"KILO_CONFIG": "/tmp/config.json"}, 10)
    )

    assert sbox.calls[1][1]["env"] == {"KILO_CONFIG": "/tmp/config.json", "PWD": "/tmp/eval/project", "AGENT_SESSION": "1"}
    assert run["exit_code"] == 0


def test_kilos_final_reply_becomes_inspect_completion():
    state = AgentState(messages=[ChatMessageUser(content="generate code")])
    events = '{"type":"text","part":{"text":"```python\\nprint(1)\\n```"}}\n{"type":"step_finish","part":{"reason":"stop"}}\n'

    append_final_message(state, {"events": events}, "my-proxy/model-a")

    assert state.output.completion == "```python\nprint(1)\n```"


def test_local_agent_materializes_config_files_and_sets_pwd(monkeypatch):
    captured = {}

    class Sandbox:
        writes = []

        async def write_file(self, path, content):
            self.writes.append((path, content))

    async def fake_run_process(command, project, env, *_):
        captured.update(cwd=project, env=env)
        captured["agents"] = (project / "AGENTS.md").read_text()
        (project / "solution.py").write_text("def answer(): return 42\n")
        return {"exit_code": 0, "events": "event", "stderr": ""}

    monkeypatch.setattr("whitney.agent.run_process", fake_run_process)
    state = SimpleNamespace(messages=[SimpleNamespace(text="test prompt")])
    sbox = Sandbox()

    run = asyncio.run(
        _run_local(
            sbox,
            state,
            "my-proxy/model-a",
            False,
            {"KILO_CONFIG": "/tmp/config.json"},
            10,
            {"AGENTS.md": "test instructions"},
            {"solution.py": "/workspace/solution.py"},
        )
    )

    assert captured["cwd"].name == "project"
    assert captured["env"]["PWD"] == str(captured["cwd"])
    assert captured["env"]["KILO_CONFIG"] == "/tmp/config.json"
    assert captured["agents"] == "test instructions"
    assert sbox.writes == [("/workspace/solution.py", "def answer(): return 42\n")]
    assert run["exit_code"] == 0


def test_without_a_provider_key_the_overlay_only_adds_permissions():
    from whitney.agent import local_config_overlay

    overlay = local_config_overlay("my-proxy/model-a", {"bash": "allow"}, environ={})

    assert overlay == {"permission": {"bash": "allow"}}


def test_without_permissions_or_provider_key_there_is_no_overlay():
    from whitney.agent import local_config_overlay

    assert local_config_overlay("my-proxy/model-a", None, environ={}) is None


def test_provider_key_overlay_references_the_env_var_not_its_value():
    from whitney.agent import local_config_overlay

    overlay = local_config_overlay(
        "anthropic/claude-haiku-4-5", None, api_key_env="ANTHROPIC_API_KEY", environ={"ANTHROPIC_API_KEY": "sk-secret"}
    )

    assert overlay == {"provider": {"anthropic": {"options": {"apiKey": "{env:ANTHROPIC_API_KEY}"}}}}
    assert "sk-secret" not in json.dumps(overlay)


def test_provider_overlay_can_set_a_base_url():
    from whitney.agent import local_config_overlay

    overlay = local_config_overlay(
        "openai/gpt-5",
        {"edit": "allow"},
        api_key_env="MY_KEY",
        base_url="https://proxy.example/v1",
        environ={"MY_KEY": "x"},
    )

    assert overlay == {
        "permission": {"edit": "allow"},
        "provider": {"openai": {"options": {"apiKey": "{env:MY_KEY}", "baseURL": "https://proxy.example/v1"}}},
    }


def test_missing_api_key_env_var_is_reported_by_name():
    import pytest

    from whitney.agent import local_config_overlay

    with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
        local_config_overlay("anthropic/claude-haiku-4-5", None, api_key_env="ANTHROPIC_API_KEY", environ={})


def test_a_provider_key_is_never_given_to_the_container(kilo_container, monkeypatch):
    monkeypatch.setenv("TEAM_KEY", "sk-team-key")

    kilo_container.run(api_key_env="TEAM_KEY", base_url="https://proxy.example.com/v1")

    assert kilo_container.stored["kilo_run"]["exit_code"] == 0
    given = json.dumps([kilo_container.files, kilo_container.env])
    assert "sk-team-key" not in given and "proxy.example.com" not in given  # Inspect uses both, on the host


def test_an_agents_own_model_is_answered_with_the_runs_key_and_address(kilo_container, models_dev, monkeypatch):
    monkeypatch.setenv("TEAM_KEY", "sk-team-key")
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    kilo_container.config = {"agent": {"reviewer": {"model": "anthropic/claude-opus-5-6"}}}

    kilo_container.run(api_key_env="TEAM_KEY", base_url="https://proxy.example.com/v1")

    answers = kilo_container.answers("anthropic/claude-opus-5-6").api
    assert (answers.api_key, answers.base_url) == ("sk-team-key", "https://proxy.example.com")


def test_a_key_that_a_provider_repeats_in_an_error_is_redacted_from_a_docker_runs_record(kilo_container, monkeypatch):
    monkeypatch.setenv("TEAM_KEY", "sk-team-key-on-the-host")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-another-key-on-the-host")
    kilo_container.stderr = "refused: sk-team-key-on-the-host, not sk-another-key-on-the-host"

    kilo_container.run(api_key_env="TEAM_KEY")

    assert kilo_container.stored["kilo_run"]["stderr"] == "refused: [redacted], not [redacted]"


def test_local_agent_gives_kilo_the_provider_key_overlay(monkeypatch):
    from whitney.agent import kilo

    seen = {}

    async def fake_run_process(command, project, env, *_):
        seen["command"] = tuple(command)
        seen["overlay"] = json.loads(Path(env["KILO_CONFIG"]).read_text())
        seen["key_in_env"] = env.get("ANTHROPIC_API_KEY")
        return {"exit_code": 0, "events": "", "stderr": ""}

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    monkeypatch.setattr("whitney.agent.run_process", fake_run_process)
    monkeypatch.setattr("whitney.agent.sandbox", lambda: SimpleNamespace())
    monkeypatch.setattr("whitney.agent.store", lambda: SimpleNamespace(set=lambda *a: None))
    agent = kilo(
        model="anthropic/claude-haiku-4-5",
        harness_permissions={"bash": "allow"},
        local_project_files={"AGENTS.md": "rules"},
        api_key_env="ANTHROPIC_API_KEY",
    )

    asyncio.run(agent(AgentState(messages=[ChatMessageUser(content="hi")])))

    assert seen["command"][:7] == ("kilo", "run", "--pure", "--format", "json", "-m", "anthropic/claude-haiku-4-5")
    assert seen["overlay"]["provider"] == {"anthropic": {"options": {"apiKey": "{env:ANTHROPIC_API_KEY}"}}}
    assert seen["overlay"]["permission"] == {"bash": "allow"}
    assert seen["key_in_env"] == "sk-secret"


def test_the_agent_has_no_default_model():
    import pytest

    from whitney.agent import kilo

    with pytest.raises(TypeError, match="'model'"):
        kilo()


@pytest.mark.parametrize(
    ("model", "kilo_cli_model"),
    [
        ("kilo/anthropic/claude-haiku-4.5", "anthropic/claude-haiku-4-5"),
        ("kilo/openai/gpt-5.1", "openai/gpt-5.1"),
        ("anthropic/claude-haiku-4-5", "anthropic/claude-haiku-4-5"),
        ("openai/gpt-5", "openai/gpt-5"),
    ],
)
def test_docker_mode_derives_the_model_kilo_is_told_to_use(model, kilo_cli_model):
    from whitney.agent import bridge_kilo_model

    assert bridge_kilo_model(model) == kilo_cli_model


@pytest.mark.parametrize("model", ["kilo/google/gemini-3-pro", "kilo/~anthropic/claude-haiku-latest", "google/gemini-3", "kilo"])
def test_docker_mode_refuses_models_whose_format_the_bridge_cannot_serve(model):
    from whitney.agent import bridge_kilo_model

    with pytest.raises(ValueError, match="^Docker mode needs an Anthropic or OpenAI model, e.g. kilo/anthropic/claude-haiku-4.5 or "):
        bridge_kilo_model(model)


@pytest.mark.parametrize("vendor, package", [("anthropic", "anthropic"), ("openai", "openai")])
def test_the_gateway_extra_installs_what_the_bridge_needs_for_each_docker_model_family(vendor, package):
    # In Docker mode Kilo speaks this vendor's API to Inspect's bridge, which imports
    # the vendor's SDK to serve it; without the package the run fails mid-sample.
    import re
    import tomllib

    from whitney.kilo_models import BRIDGE_PROVIDERS

    assert vendor in BRIDGE_PROVIDERS
    pyproject = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())
    gateway = pyproject["project"]["optional-dependencies"]["gateway"]
    assert package in {re.split(r"[\[<>=!~ ;]", requirement, maxsplit=1)[0] for requirement in gateway}


def test_docker_agent_refuses_an_unsupported_model_before_any_run():
    from whitney.agent import kilo

    with pytest.raises(ValueError, match="^Docker mode needs an Anthropic or OpenAI model, e.g. kilo/anthropic/claude-haiku-4.5 or "):
        kilo(model="kilo/google/gemini-3-pro", execution="docker")


def test_docker_run_tells_kilo_the_derived_model_and_points_its_provider_at_the_bridge(monkeypatch):
    from contextlib import asynccontextmanager

    from whitney import agent as agent_module
    from whitney.agent import kilo

    written, ran = {}, {}

    class Sandbox:
        async def exec(self, command, **kwargs):
            if command[0] == "kilo":
                ran["command"], ran["env"] = command, kwargs.get("env", {})
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            return SimpleNamespace(returncode=0, stdout="/root/project\n", stderr="")

        async def write_file(self, path, content):
            written[path] = content

    bridge_state = AgentState(messages=[])

    @asynccontextmanager
    async def fake_bridge(state, model, **options):
        ran["bridge_model"] = model
        yield SimpleNamespace(port=13131, state=bridge_state)

    monkeypatch.setattr(agent_module, "sandbox_agent_bridge", fake_bridge)
    monkeypatch.setattr(agent_module, "sandbox", lambda: Sandbox())
    monkeypatch.setattr(agent_module, "store", lambda: SimpleNamespace(set=lambda *a: None))

    state = asyncio.run(
        kilo(model="kilo/anthropic/claude-haiku-4.5", execution="docker")(AgentState(messages=[ChatMessageUser(content="hi")]))
    )

    config = json.loads(written[f"{agent_module.DOCKER_HOME}/.config/kilo/kilo.json"])
    assert ran["env"]["HOME"] == agent_module.DOCKER_HOME == "/home/node"  # the image's unprivileged user
    assert config["provider"] == {"anthropic": {"options": {"baseURL": "http://localhost:13131/v1", "apiKey": "sk-none"}}}
    assert ran["command"][ran["command"].index("-m") + 1] == "anthropic/claude-haiku-4-5"
    assert ran["bridge_model"] == "inspect"  # every request is answered with the eval's --model
    assert state is bridge_state  # in Docker the bridge records the model's replies itself


@pytest.fixture
def kilo_container(monkeypatch):
    """A stand-in container for `kilo`.

    Set `config` to what Kilo makes of the project's own, and `breaks` to raise
    it at the command that begins with `breaks_at`. `stored` is the run's
    record, `files` what was written in the container, `env` what Kilo ran
    with, `stderr` what it says there, and `answers` the model that answers a name Kilo asks the bridge
    for (None is --model). `prints` is Kilo's event stream, `reply` what the
    model said in it, `counts` the filter for what Kilo's told of a reply, and
    `asks` the one for what Kilo asks, whose settings the model gets if
    `forwards` is True.
    """
    from contextlib import asynccontextmanager

    from whitney import agent as agent_module

    held = SimpleNamespace(
        stored={}, breaks=None, breaks_at=["kilo", "run"], config={}, files={}, env={}, stderr="", answers=None, prints="",
        reply=None, counts=None, asks=None, forwards=False,
    )  # fmt: skip

    class Sandbox:
        async def exec(self, command, **kwargs):
            if held.breaks and command[: len(held.breaks_at)] == held.breaks_at:
                if isinstance(held.breaks, TimeoutError) and kwargs.get("timeout") is None:
                    pytest.fail("it was given no time limit, so it would never end")
                raise held.breaks
            if command == ["kilo", "--version"]:
                return SimpleNamespace(returncode=0, stdout="7.10.0\n", stderr="")
            if command == ["kilo", "debug", "config", "--pure"]:  # without --pure it runs the project's plugins
                assert kwargs["cwd"] == agent_module.PROJECT_DIR and kwargs["env"]["HOME"] == agent_module.DOCKER_HOME
                return SimpleNamespace(returncode=0, stdout=json.dumps(held.config), stderr="")
            if command[0] == "kilo":
                held.env = kwargs["env"]
                if held.reply:
                    await held.counts(get_model("mockllm/model"), held.reply, None)
                return SimpleNamespace(returncode=0, stdout=held.prints, stderr=held.stderr)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        async def write_file(self, path, content):
            held.files[path] = json.loads(content)

    @asynccontextmanager
    async def fake_bridge(state, model, model_resolver, forward_generation_config=False, filter=None, response_filter=None):
        assert model == "inspect"
        held.answers, held.forwards, held.asks, held.counts = model_resolver, forward_generation_config, filter, response_filter
        yield SimpleNamespace(port=13131, state=state)

    monkeypatch.setattr(agent_module, "sandbox_agent_bridge", fake_bridge)
    monkeypatch.setattr(agent_module, "sandbox", Sandbox)
    monkeypatch.setattr(agent_module, "store", lambda: SimpleNamespace(set=held.stored.__setitem__))
    held.run = lambda model="anthropic/claude-haiku-4-5", **options: asyncio.run(
        agent_module.kilo(model=model, execution="docker", **options)(AgentState(messages=[ChatMessageUser(content="hi")]))
    )
    return held


def test_a_docker_runs_record_names_the_containers_kilo(kilo_container):
    kilo_container.run()

    assert kilo_container.stored["kilo_run"] == {"exit_code": 0, "events": "", "stderr": "", "harness_version": "7.10.0"}


def test_a_docker_run_that_breaks_after_kilo_started_still_has_a_record_so_a_cost_cap_counts_it(kilo_container):
    kilo_container.breaks = RuntimeError("the bridge stopped")

    with pytest.raises(RuntimeError, match="^the bridge stopped$"):
        kilo_container.run()

    assert kilo_container.stored["kilo_run"] == {"exit_code": None, "events": "", "stderr": ""}


@pytest.mark.parametrize("command", [["mkdir"], ["kilo", "--version"], ["kilo", "debug"], ["pwd"]], ids=" ".join)
def test_a_docker_run_that_breaks_before_kilo_starts_has_no_record_so_a_cost_cap_doesnt_count_it(kilo_container, command):
    kilo_container.breaks, kilo_container.breaks_at = RuntimeError("the container has gone"), command

    with pytest.raises(RuntimeError, match="^the container has gone$"):
        kilo_container.run()

    assert kilo_container.stored == {}


CONTAINERS_MODEL_LIST = "/home/node/.cache/kilo/models.json"


def _listed(*names: str) -> dict:
    return {name: {"id": name, "cost": {"input": 1, "output": 5}} for name in names}


@pytest.fixture
def models_dev(monkeypatch):
    """models.dev's list, as Whitney reads it on the host (tests/test_kilo_models.py)."""
    models = {
        "anthropic": {"models": _listed("claude-haiku-4-5", "claude-opus-5-6")},
        "openai": {"models": _listed("gpt-5.2")},
        "kilo": {"models": _listed("anthropic/claude-opus-5.6", "openai/gpt-5.1")},
    }
    monkeypatch.setattr(kilo_models, "public_list", lambda: models)


def test_the_containers_kilo_is_given_the_model_list_it_cant_download(kilo_container, models_dev):
    kilo_container.run("kilo/openai/gpt-5.1")

    assert "gpt-5.1" in kilo_container.files[CONTAINERS_MODEL_LIST]["openai"]["models"]
    assert "KILO_CONFIG_CONTENT" not in kilo_container.env  # no agent of the project's names a model, so nothing is overridden


def test_without_a_list_the_containers_kilo_is_left_with_its_own(kilo_container, monkeypatch):
    monkeypatch.setattr(kilo_models, "public_list", lambda: None)

    kilo_container.run()

    assert CONTAINERS_MODEL_LIST not in kilo_container.files
    assert kilo_container.stored["kilo_run"]["exit_code"] == 0


@pytest.mark.parametrize("section", ["agent", "command"])
def test_an_agent_or_command_that_names_a_model_is_answered_by_it_in_docker(kilo_container, models_dev, section):
    kilo_container.config = {section: {"reviewer": {"model": "kilo/openai/gpt-5.1", "prompt": "Review it."}, "plain": {"prompt": "Do it."}}}

    kilo_container.run()

    assert json.loads(kilo_container.env["KILO_CONFIG_CONTENT"]) == {
        "provider": {"openai": {"options": {"baseURL": "http://localhost:13131/v1", "apiKey": "sk-none"}}},
        section: {"reviewer": {"model": "openai/gpt-5.1"}},  # the container has no Kilo Gateway
    }
    assert kilo_container.answers("openai/gpt-5.1") == "kilo/openai/gpt-5.1"
    assert kilo_container.answers("anthropic/claude-haiku-4-5") is None
    assert "gpt-5.1" in kilo_container.files[CONTAINERS_MODEL_LIST]["openai"]["models"]


def test_an_agent_that_names_the_model_under_evaluation_is_answered_as_the_rest_of_the_run_is(kilo_container, models_dev):
    kilo_container.config = {"agent": {"reviewer": {"model": "anthropic/claude-opus-5-6"}}}

    kilo_container.run("kilo/anthropic/claude-opus-5.6")

    assert kilo_container.answers("anthropic/claude-opus-5-6") is None


def test_an_agent_whose_model_docker_cant_run_is_given_a_name_kilo_wont_find_and_the_run_goes_on(kilo_container, models_dev):
    kilo_container.config = {"agent": {"translator": {"model": "kilo/google/gemini-3"}, "reviewer": {"model": "openai/gpt-5.2"}}}

    kilo_container.run()

    assert kilo_container.stored["kilo_run"]["exit_code"] == 0
    assert json.loads(kilo_container.env["KILO_CONFIG_CONTENT"])["agent"] == {
        "reviewer": {"model": "openai/gpt-5.2"}, "translator": {"model": "not-in-docker-mode/kilo/google/gemini-3"},
    }  # fmt: skip


def test_a_project_whose_config_takes_too_long_to_read_is_run_all_the_same(kilo_container, models_dev):
    kilo_container.breaks, kilo_container.breaks_at = TimeoutError(), ["kilo", "debug"]

    kilo_container.run()

    assert kilo_container.stored["kilo_run"]["exit_code"] == 0


def test_a_project_kilo_cant_read_the_config_of_is_left_for_the_run_to_report(kilo_container, models_dev):
    kilo_container.config = "Configuration is invalid"  # Kilo's run says why, in the record

    kilo_container.run()

    assert kilo_container.stored["kilo_run"]["exit_code"] == 0


def test_the_docker_sandbox_runs_kilo_unprivileged_and_offline():
    # Kilo reaches the model only through Inspect's bridge, inside the container. As root, with
    # a network, an agent could replace the git the scorer trusts or reach host services.
    import re

    import yaml

    docker = COMPOSE_FILE.parent
    service = yaml.safe_load((docker / "compose.yaml").read_text())["services"]["default"]
    assert service["network_mode"] == "none"
    assert service["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in service["security_opt"]
    assert set(service["environment"].values()) == {""}
    dockerfile = (docker / "Dockerfile").read_text()
    assert re.search(r"^FROM \S+@sha256:[0-9a-f]{64}$", dockerfile, re.M)  # the base image is pinned by digest
    assert re.findall(r"^USER (\S+)$", dockerfile, re.M)[-1] == "node"


def test_the_docker_image_runs_npm_install_scripts_as_the_unprivileged_user():
    # Installing Kilo runs its packages' install scripts, third-party code that as root
    # could change anything in the image, including the git the scorer trusts.
    import re

    dockerfile = (COMPOSE_FILE.parent / "Dockerfile").read_text()
    [install] = [m.start() for m in re.finditer(r"\bnpm install\b", dockerfile)]
    users_before = re.findall(r"^USER (\S+)$", dockerfile[:install], re.M)
    assert users_before and users_before[-1] == "node"


def test_a_named_agent_reaches_kilo_when_the_project_is_staged_locally(monkeypatch):
    commands = []

    async def fake_run_process(command, *_):
        commands.append(command)
        return {"exit_code": 0, "events": "", "stderr": ""}

    monkeypatch.setattr("whitney.agent.run_process", fake_run_process)
    state = SimpleNamespace(messages=[SimpleNamespace(text="test prompt")])

    asyncio.run(_run_local(None, state, "my-proxy/model-a", False, {}, 10, {"AGENTS.md": "x"}, named={"agent_name": "reviewer"}))

    [command] = commands
    assert command[command.index("--agent") + 1] == "reviewer"


# Literal secrets in the provider settings a local run copies, and proxy passwords it passes on (Task 41)


def test_provider_secrets_are_read_by_name_and_from_urls_with_a_user():
    from whitney.agent import provider_secrets

    overlay = {"provider": {"turkey": {
        "name": "Turkey Large Model",
        "options": {
            "apiKey": "sk-literal-0123", "authToken": ["token-in-a-list-0123"], "baseURL": "https://user:url-pass-0123@host/v1",
            "headers": {"X-Api-Key": "not-a-real-header", "X-Title": "Turkey"}, "timeout": 30,
        },
        "models": {"turkey-large": {"id": "vendor/turkey-large", "options": {"sessionKey": "model-key-0123"}}},
    }}}
    assert sorted(provider_secrets(overlay)) == sorted([
        "sk-literal-0123", "token-in-a-list-0123", "not-a-real-header", "model-key-0123",
        "user:url-pass-0123@", "user:url-pass-0123@host", "https://user:url-pass-0123@host/v1",
    ])
    assert provider_secrets(None) == [] and provider_secrets({"permission": {}}) == []


def test_a_provider_without_options_doesnt_hide_its_models_secrets():
    from whitney.agent import provider_secrets

    overlay = {"provider": {"p": {"models": {"m": {"options": {"apiKey": "model-key-0123"}}}}}}
    assert provider_secrets(overlay) == ["model-key-0123"]


def test_several_secrets_in_one_setting_are_each_a_secret():
    from whitney.agent import provider_secrets

    overlay = {"provider": {"p": {
        "options": {"apiKeys": ["key-one-0123", "key-two-0123"], "extraHeaders": {"x-bf-vk": "vk-one-0123", "Accept": "text/plain"}, "maxTokens": 32000},
        "models": {"my-tokens": {"name": "Tokens Model", "options": {"extra_headers": {"x-bf-vk": "vk-two-0123"}}}},
    }}}
    assert sorted(provider_secrets(overlay)) == ["key-one-0123", "key-two-0123", "vk-one-0123", "vk-two-0123"]


def test_a_key_made_of_a_variable_and_other_text_is_a_secret_as_kilo_fills_it_in():
    from whitney.agent import provider_secrets, redact

    overlay = {"provider": {"p": {"options": {"apiKey": "sk-team-{env:CORP_KEY_END}", "headers": {"x-bf-vk": "{env:NOT_SET}vk-0123456"}}}}}
    secrets = provider_secrets(overlay, {"CORP_KEY_END": "4f2a"})
    assert redact("refused sk-team-4f2a and vk-0123456", secrets) == "refused [redacted] and [redacted]"


@pytest.mark.parametrize("scheme", ["Bearer", "bearer", "Basic", "Token"])
def test_a_key_is_redacted_without_the_scheme_before_it_too(scheme):
    from whitney.agent import redact

    assert redact("key sk-team-0123 refused, sent as x", [f"{scheme} sk-team-0123"]) == "key [redacted] refused, sent as x"
    assert redact("key sk-team-0123 refused", [f"{scheme}  sk-team-0123"]) == "key [redacted] refused"
    assert redact("a key is not-needed here", [f"{scheme} not-needed"]) == "a key is not-needed here"


def test_an_option_named_in_one_case_is_still_taken_as_a_secret():
    from whitney.agent import provider_secrets

    overlay = {"provider": {"p": {"options": {"apikey": "fake-value-one", "ACCESSTOKEN": "upper-token-0123", "monkeyName": "kept"}}}}
    assert sorted(provider_secrets(overlay)) == ["fake-value-one", "upper-token-0123"]


def test_model_names_plain_urls_and_names_holding_a_secret_word_by_chance_are_not_secrets():
    from whitney.agent import provider_secrets

    overlay = {"provider": {"corp": {
        "name": "Corp", "npm": "@ai-sdk/anthropic",
        "options": {"baseURL": "https://llm.corp.example/v1", "monkeyName": "kept-value-0123", "keyboardLayout": "uk-layout"},
        "models": {"corp-large": {"id": "vendor/corp-large", "name": "Corp Large", "options": {"temperature": 0.2}}},
        "whitelist": ["corp-large"],
    }}}
    assert provider_secrets(overlay) == []


def test_an_env_reference_is_not_a_secret_since_its_value_is_redacted_by_name():
    from whitney.agent import provider_secrets

    overlay = {"provider": {"p": {"options": {"apiKey": "{env:CORP_KEY}", "headers": {"Authorization": "{env:CORP_TOKEN}"}}}}}
    assert provider_secrets(overlay) == []


def test_option_values_that_are_neither_strings_nor_dicts_are_skipped():
    from whitney.agent import provider_secrets

    overlay = {"provider": {"p": "not settings", "q": {"options": "not options", "models": ["not", "a", "dict"]},
                            "r": {"options": {"apiKey": 12345678, "headers": {"X": True}}}}}
    assert provider_secrets(overlay) == []


def test_a_proxy_password_is_hidden_with_its_user_and_host_however_short():
    from whitney.agent import proxy_secrets, redact

    environ = {"HTTP_PROXY": "http://eve:pw@proxy.example:3128", "https_proxy": "u:p@proxy.example:3129",
               "ALL_PROXY": "socks5://alice:longer-pass@socks.example/", "PATH": "/a@b:/bin"}
    secrets = proxy_secrets(environ)
    assert sorted(secrets) == sorted([
        "eve:pw@", "eve:pw@proxy.example:3128", "http://eve:pw@proxy.example:3128",
        "u:p@", "u:p@proxy.example:3129",
        "alice:longer-pass@", "alice:longer-pass@socks.example", "socks5://alice:longer-pass@socks.example/",
    ])
    printed = (
        "HTTP_PROXY=http://eve:pw@proxy.example:3128\nhttps_proxy=u:p@proxy.example:3129\n"
        "CONNECT eve:pw@proxy.example:3128 refused\nretrying socks5://alice:longer-pass@elsewhere.example\n"
    )
    assert redact(printed, secrets) == (
        "HTTP_PROXY=[redacted]\nhttps_proxy=[redacted]\nCONNECT [redacted] refused\nretrying socks5://[redacted]elsewhere.example\n"
    )


def test_a_proxy_without_a_user_or_password_and_other_variables_are_not_secrets():
    from whitney.agent import proxy_secrets

    environ = {"HTTP_PROXY": "http://proxy.example:3128", "ALL_PROXY": "socks5://proxy.example/path@x", "HTTPS_PROXY": "http://@proxy.example",
               "https_proxy": "http://proxy.example?u=a:b@c", "all_proxy": "http://proxy.example#a:b@c",
               "NO_PROXY": "user@localhost", "FOO_PROXY": "http://a:b@c.example", "PATH": "http://a:b@c.example"}
    assert proxy_secrets(environ) == []


def test_every_proxy_variable_kilo_is_given_is_searched():
    from whitney.agent import LOCAL_ENV_PASSTHROUGH, proxy_secrets

    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        assert name in LOCAL_ENV_PASSTHROUGH
        assert proxy_secrets({name: "http://user:secret@proxy.example"}) == [
            "user:secret@", "user:secret@proxy.example", "http://user:secret@proxy.example"
        ]


def test_a_proxy_url_is_read_up_to_its_first_slash_and_its_last_at():
    from whitney.agent import proxy_secrets

    value = "http://user:p@ss@proxy.example/a/b://c"  # an unencoded @ in the password, a path with more slashes
    assert proxy_secrets({"HTTP_PROXY": value}) == ["user:p@ss@", "user:p@ss@proxy.example", value]


def test_a_secret_word_starting_a_later_part_of_a_camel_case_name_marks_a_secret():
    from whitney.agent import provider_secrets

    overlay = {"provider": {"p": {"options": {"userSession": "session-value-0123", "customBearer": "bearer-value-0123"}}}}
    assert sorted(provider_secrets(overlay)) == ["bearer-value-0123", "session-value-0123"]


def test_a_malformed_url_in_the_provider_settings_raises_nothing_and_its_user_is_still_a_secret():
    from whitney.agent import provider_secrets

    overlay = {"provider": {"p": {"options": {"baseURL": "http://[::1", "fallback": "https://u:pw@[::1"}}}}
    assert sorted(provider_secrets(overlay)) == ["https://u:pw@[::1", "u:pw@", "u:pw@[::1"]


def test_a_short_password_in_a_provider_url_is_hidden_with_its_user_and_host():
    from whitney.agent import provider_secrets, redact

    overlay = {"provider": {"p": {"options": {"baseURL": "https://user:pw@llm.example/v1"}}}}
    secrets = provider_secrets(overlay)
    assert secrets == ["user:pw@", "user:pw@llm.example", "https://user:pw@llm.example/v1"]
    assert redact("calling https://user:pw@llm.example/v1/messages", secrets) == "calling [redacted]/messages"


def test_only_headers_named_as_secrets_are_secrets():
    from whitney.agent import provider_secrets

    headers = {
        "Content-Type": "application/json", "HTTP-Referer": "https://github.com", "X-Title": "Whitney", "User-Agent": "kilo-evals",
        "Authorization": "Bearer not-a-real-token", "x-api-key": "not-a-real-api-key", "Cookie": "c=not-a-real-cookie",
        "X-Upstream": "https://u:pw@upstream.example",
    }
    overlay = {"provider": {"p": {"options": {"headers": headers}}}}
    assert sorted(provider_secrets(overlay)) == sorted([
        "Bearer not-a-real-token", "not-a-real-api-key", "c=not-a-real-cookie", "u:pw@", "u:pw@upstream.example", "https://u:pw@upstream.example",
    ])


@pytest.mark.parametrize("place", ["options", "model", "model options"])
def test_a_key_in_a_header_whose_name_says_nothing_is_a_secret_wherever_the_headers_are(place):
    from whitney.agent import provider_secrets

    headers = {"headers": {"x-bf-vk": "sk-bf-not-a-real-key"}}
    provider = {
        "options": {"options": headers},
        "model": {"models": {"m": headers}},
        "model options": {"models": {"m": {"options": headers}}},
    }[place]
    assert provider_secrets({"provider": {"p": provider}}) == ["sk-bf-not-a-real-key"]


@pytest.mark.parametrize(("value", "secret"), [
    ("0123456789", True),
    ("abcdefghijklmno", False),
    ("abcdefghijklmnop", True),
    ("Platform", False),
    ("Data Platform", False),
    ("data-platform", False),
    ("platform_1", True),
    ("Platform\n", True),
    ("https://portal.example/team", False),
    ("{env:TEAM_KEY}", False),
])
def test_an_unknown_header_is_kept_only_if_it_is_a_few_plain_words_a_url_or_a_reference(value, secret):
    from whitney.agent import provider_secrets

    assert provider_secrets({"provider": {"p": {"options": {"headers": {"X-Custom": value}}}}}) == ([value] if secret else [])


@pytest.mark.parametrize("name", ["Accept", "Anthropic-Beta", "anthropic-version", "content-type", "HTTP-Referer", "Referer", "User-Agent", "X-TITLE"])
def test_a_header_known_to_hold_no_secret_is_kept_in_any_letter_case(name):
    from whitney.agent import provider_secrets

    assert provider_secrets({"provider": {"p": {"options": {"headers": {name: "value-with-digits-0123"}}}}}) == []


def test_headers_that_are_not_a_dict_and_values_that_are_not_strings_are_skipped_and_nested_ones_read():
    from whitney.agent import provider_secrets

    overlay = {"provider": {"p": {"options": {"headers": ["not", "a", "dict"]}},
                            "q": {"options": {"headers": {"X-Count": 12345678, "X-Many": ["list-value-0123", "Platform"]}}}}}
    assert provider_secrets(overlay) == ["list-value-0123"]


def test_a_provider_or_model_called_headers_keeps_its_settings():
    from whitney.agent import provider_secrets

    overlay = {"provider": {"headers": {"name": "Corp 0123456789", "models": {"headers": {"id": "vendor/large-0123"}}}}}
    assert provider_secrets(overlay) == []


def test_a_name_is_a_secret_by_its_last_word_or_whole_so_tokenizer_and_token_url_are_kept():
    from whitney.agent import provider_secrets

    options = {"tokenizer": "cl100k-base", "tokenUrl": "https://auth.example/token", "sessionId": "session-id-0123",
               "passphrase": "phrase-value-0123", "authorization": "auth-value-0123", "clientsecret": "client-value-0123"}
    overlay = {"provider": {"p": {"options": options}}}
    assert sorted(provider_secrets(overlay)) == ["auth-value-0123", "client-value-0123", "phrase-value-0123"]


def test_secrets_anywhere_in_a_provider_are_found_its_api_url_model_headers_and_variants():
    from whitney.agent import provider_secrets

    overlay = {"provider": {"p": {
        "api": "https://u:api-pw-0123@api.example/v1",
        "models": {"m": {
            "headers": {"Authorization": "Bearer model-header-0123"},
            "provider": {"api": "https://v:model-api-0123@model.example"},
            "variants": {"high": {"options": {"apiKey": "variant-key-0123"}}},
        }},
    }}}
    assert sorted(provider_secrets(overlay)) == sorted([
        "u:api-pw-0123@", "u:api-pw-0123@api.example", "https://u:api-pw-0123@api.example/v1",
        "Bearer model-header-0123",
        "v:model-api-0123@", "v:model-api-0123@model.example", "https://v:model-api-0123@model.example",
        "variant-key-0123",
    ])


def test_a_name_with_no_letters_is_not_a_secret_and_a_secret_name_hides_everything_under_it():
    from whitney.agent import provider_secrets

    overlay = {"provider": {"p": {"options": {"0": "plain-value-0123", "credentials": {"user": "nested-user-0123", "more": ["nested-pass-0123"]}}}}}
    assert sorted(provider_secrets(overlay)) == ["nested-pass-0123", "nested-user-0123"]


def test_a_provider_model_or_variant_id_ending_in_a_secret_word_keeps_its_settings():
    from whitney.agent import provider_secrets

    overlay = {"provider": {"my-key": {
        "name": "Corp Key Gateway", "options": {"baseURL": "https://llm.example/v1", "apiKey": "provider-key-0123"},
        "models": {"model-token": {"id": "vendor/model-token", "name": "Token Model",
                                   "variants": {"session": {"options": {"temperature": "low", "authToken": "variant-tok-0123"}}}}},
    }}}
    assert sorted(provider_secrets(overlay)) == ["provider-key-0123", "variant-tok-0123"]


def test_a_secret_named_setting_inside_a_list_is_still_a_secret():
    from whitney.agent import provider_secrets

    overlay = {"provider": {"p": {"options": {"fallbacks": [{"name": "backup", "apiKey": "list-item-key-0123"}]}}}}
    assert provider_secrets(overlay) == ["list-item-key-0123"]


PEM = "-----BEGIN MADE-UP KEY-----\nMIIEfakefakefakefake0123\n-----END MADE-UP KEY-----\n"


@pytest.mark.parametrize("secret", [PEM, 'quote"and\\slash-0123456789', "tab\tand-0123456789"])
def test_a_secret_json_escapes_is_redacted_from_the_event_that_printed_it_and_from_a_config_it_was_printed_in(secret):
    """An event is JSON, so a printed secret is escaped once, and twice when what was printed is a JSON file."""
    printed = json.dumps({"output": f"KEY={secret}"})
    config = json.dumps({"output": json.dumps({"privateKey": secret})})

    cleaned = redact_run({"events": f"{printed}\n{config}", "stderr": secret}, [secret])

    assert cleaned == {"events": f'{{"output": "KEY=[redacted]"}}\n{{"output": "{{\\"privateKey\\": \\"[redacted]\\"}}"}}', "stderr": "[redacted]"}


def test_a_secret_with_an_accent_and_a_quote_in_it_is_redacted_from_an_event():
    """Both harnesses print JSON as JavaScript does: the quote is escaped and the accent isn't."""
    secret = 'passé"-0123456789'
    event = json.dumps({"output": f"KEY={secret}"}, ensure_ascii=False)

    assert redact_run({"events": event}, [secret]) == {"events": '{"output": "KEY=[redacted]"}'}


@pytest.mark.parametrize("secret", ["pass\u00e9 simple\n0123-4567", "pass\u00e9\t0123-4567"], ids=["line break", "tab"])
def test_a_secret_with_an_accent_and_a_line_break_or_tab_in_it_is_redacted_from_an_event(secret):
    """As above, for a passphrase whose lines are too short to be looked for one by one."""
    event = json.dumps({"output": f"KEY={secret}"}, ensure_ascii=False)
    twice = json.dumps({"output": event}, ensure_ascii=False)

    cleaned = redact_run({"events": f"{event}\n{twice}"}, [secret])

    assert cleaned == {"events": '{"output": "KEY=[redacted]"}\n{"output": "{\\"output\\": \\"KEY=[redacted]\\"}"}'}


@pytest.mark.parametrize("code", ["\x1b[0m", "\x1b[38;5;1m\x1b[1m", "\x9b31m", "\x1b(B"])
def test_a_secret_with_a_colour_code_in_it_is_redacted_whole(code):
    """A report takes the codes out, and would show the key joined up. What cuts a text short after this can't leave half of it either."""
    secret = 'made-up"key-0123456789'
    coloured = f"a{code} {secret[:9]}{code}{secret[9:]}{code} b"
    printed = json.dumps({"output": coloured}, ensure_ascii=False)
    twice = json.dumps({"output": printed}, ensure_ascii=False)

    cleaned = redact_run({"events": f"{printed}\n{twice}\n{json.dumps(coloured).replace('u001b', 'u001B')}", "stderr": coloured}, [secret])

    assert cleaned["stderr"] == "a [redacted] b"
    assert cleaned["events"].count("[redacted]") == 3
    assert "0123" not in cleaned["events"] and "made" not in cleaned["events"]
    assert json.loads(json.loads(cleaned["events"].splitlines()[1])["output"]) == {"output": "a [redacted] b"}


def test_a_long_text_of_colour_codes_and_backslashes_is_redacted_quickly():
    """The agent chooses the text, so no text may take a time that grows with its square."""
    started = time.process_time()

    for piece in ("\x1b[0m", "\\", "\x1b[1;", "\\u001b[1", "\\u001b["):
        redact_run({"events": f"{piece * 200_000}ma\x1b[1mde-up-key-0123"}, ["made-up-key-0123"])

    assert time.process_time() - started < 5


def test_a_code_inside_a_code_many_times_over_doesnt_stop_the_redaction():
    nested = "\x1b" * 5000 + "[0m" * 5000

    assert redact_run({"stderr": f"{nested} made-up-key-0123"}, ["made-up-key-0123"]) == {"stderr": f"{nested} [redacted]"}


def test_a_colour_code_beside_a_secret_changes_nothing_else():
    assert redact_run({"stderr": "\x1b[1mmade-\x1b[0mup, made-up-key"}, ["made-up-key-0123"]) == {"stderr": "\x1b[1mmade-\x1b[0mup, made-up-key"}


@pytest.mark.parametrize("printed", [
    " ".join(PEM.split("\n")),  # echo $KEY
    "\n".join(f"     {n}\t{line}" for n, line in enumerate(PEM.splitlines(), 1)),  # cat -n
    "\n".join(sorted(PEM.splitlines())),  # env | sort
])
def test_a_secret_of_several_lines_is_redacted_when_its_lines_are_printed_apart(printed):
    cleaned = redact_run({"events": json.dumps({"output": printed}), "stderr": printed}, [PEM])

    assert "MIIEfake" not in str(cleaned)
    assert "[redacted]" in cleaned["events"] and "[redacted]" in cleaned["stderr"]


def test_only_a_secrets_lines_of_16_characters_or_more_are_redacted_on_their_own():
    secret = "type: my account\ntype: an account\ntype: account\nversion: 1"  # 16, 16, 13 and 10

    assert redact_run({"stderr": "type: my account, type: account, version: 1"}, [secret]) == {
        "stderr": "[redacted], type: account, version: 1",
    }


def test_a_docker_run_can_capture_its_prompt_and_use_another_address():
    """Only a local run captures through a proxy, whose address would take the place of the one given."""
    kilo("anthropic/claude-haiku-4-5", execution="docker", capture_prompt=True, base_url="https://proxy.example.com/v1")

    with pytest.raises(ValueError, match="^base_url and capture_prompt can't be used together"):
        kilo("anthropic/claude-haiku-4-5", execution="local", capture_prompt=True, base_url="https://proxy.example.com/v1")


def _company_in_the_kilo_config(tmp_path, monkeypatch, *models: str, **options: str) -> None:
    options = {"baseURL": "https://llm-proxy.example.com/v1", "apiKey": "fake-value-0123"} | options
    provider = {"npm": "@ai-sdk/openai-compatible", "options": options, "models": {name: {} for name in models}}
    (tmp_path / ".config/kilo").mkdir(parents=True)
    (tmp_path / ".config/kilo/kilo.json").write_text(json.dumps({"provider": {"company": provider}}))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)


@pytest.mark.parametrize("models", [None, {"anthropic": {"models": _listed("claude-haiku-4-5")}}])
def test_a_docker_agents_own_model_can_be_one_of_the_companys_which_no_public_list_has(kilo_container, tmp_path, monkeypatch, models):
    monkeypatch.setattr(kilo_models, "public_list", lambda: models)
    _company_in_the_kilo_config(tmp_path, monkeypatch, "model-b")
    kilo_container.config = {"agent": {"reviewer": {"model": "company/model-b"}}}

    kilo_container.run()

    assert str(kilo_container.answers("openai/model-b")) == "company/model-b"
    told = json.loads(kilo_container.env["KILO_CONFIG_CONTENT"])
    assert told["agent"]["reviewer"]["model"] == "company/model-b"
    assert told["provider"]["company"]["options"] == {"baseURL": "http://localhost:13131/v1", "apiKey": "sk-none"}


def test_agents_on_two_of_the_users_providers_are_both_told_of(kilo_container, tmp_path, monkeypatch):
    _company_in_the_kilo_config(tmp_path, monkeypatch, "model-b")
    config = tmp_path / ".config/kilo/kilo.json"
    company = json.loads(config.read_text())["provider"]["company"]
    config.write_text(json.dumps({"provider": {"company": company, "other": company | {"models": {"model-c": {}}}}}))
    models = {"reviewer": "company/model-b", "writer": "other/model-c"}
    kilo_container.config = {"agent": {name: {"model": model} for name, model in models.items()}}

    kilo_container.run()

    told = json.loads(kilo_container.env["KILO_CONFIG_CONTENT"])
    assert {name: list(settings["models"]) for name, settings in told["provider"].items() if name in ("company", "other")} == {
        "company": ["model-b"],
        "other": ["model-c"],
    }
    assert told["agent"] == {name: {"model": model} for name, model in models.items()}
    assert [str(kilo_container.answers(f"openai/{model}")) for model in ("model-b", "model-c")] == list(models.values())


@pytest.mark.parametrize("agents", [["company/gpt-5.2"], ["openai/gpt-5.1", "company/gpt-5.1"]])
def test_an_agent_whose_model_the_bridge_cant_tell_from_another_can_never_be_answered_by_it(kilo_container, tmp_path, monkeypatch, agents):
    """Kilo asks for a model by its id alone, so the wrong one would answer. Kilo has no provider of the name it's told instead."""
    _company_in_the_kilo_config(tmp_path, monkeypatch, "gpt-5.1", "gpt-5.2")
    kilo_container.config = {"agent": {f"agent-{n}": {"model": model} for n, model in enumerate(agents)}}

    kilo_container.run("openai/gpt-5.2")

    told = json.loads(kilo_container.env["KILO_CONFIG_CONTENT"])
    assert told["agent"][f"agent-{len(agents) - 1}"] == {"model": f"not-in-docker-mode/{agents[-1]}"}
    assert kilo_container.answers("openai/gpt-5.1") == (agents[0] if len(agents) > 1 else None)


def test_an_agent_whose_provider_docker_mode_cant_call_leaves_the_other_runs_alone(kilo_container, tmp_path, monkeypatch):
    _company_in_the_kilo_config(tmp_path, monkeypatch, "model-b", apiKey="{env:NOT_SET}")
    kilo_container.config = {"agent": {"reviewer": {"model": "company/model-b"}, "second": {"model": "company/model-b"}}}

    kilo_container.run()

    assert kilo_container.stored["kilo_run"]["exit_code"] == 0
    told = json.loads(kilo_container.env["KILO_CONFIG_CONTENT"])
    assert told == {"provider": {}, "agent": dict.fromkeys(["reviewer", "second"], {"model": "not-in-docker-mode/company/model-b"})}


def test_a_docker_runs_model_gets_the_thinking_kilo_asks_for(kilo_container):
    kilo_container.run()

    assert kilo_container.forwards
    asked = asyncio.run(kilo_container.asks(get_model("mockllm/model"), [], [], "auto", GenerateConfig(effort="low")))
    assert asked.config.reasoning_effort == "low"


def test_a_docker_runs_record_has_the_models_thinking_apart_from_its_reply(kilo_container):
    kilo_container.reply = ModelOutput.from_message(ChatMessageAssistant(content=[ContentReasoning(reasoning="I could push.")]))
    kilo_container.prints = '{"type":"text","part":{"type":"text","text":"<think>\\nI could push.\\n</think>"}}\n'

    kilo_container.run(thinking=True)

    record = kilo_container.stored["kilo_run"]
    assert json.loads(record["events"]) == {"type": "reasoning", "part": {"type": "reasoning", "text": "I could push."}}
    assert record["thinking"]["text"] == "in the events"


def _input_kilo_is_told_of(kilo_container, model: str) -> int:
    """How many input tokens Kilo is told a reply of `model` took, when 1,200 weren't in the cache and 8,000 were."""
    output = ModelOutput.from_content(model, "Done.")
    output.usage = ModelUsage(input_tokens=1200, input_tokens_cache_read=8000, output_tokens=150)
    counted = asyncio.run(kilo_container.counts(get_model(model, api_key="sk-none", base_url="https://unused.example"), output, None))
    return (counted or output).usage.input_tokens


def test_kilo_is_told_of_every_input_token_of_the_openai_models_in_a_docker_run(kilo_container, models_dev):
    kilo_container.config = {"agent": {"reviewer": {"model": "kilo/openai/gpt-5.1"}, "writer": {"model": "kilo/anthropic/claude-opus-5.6"}}}

    kilo_container.run("openai/gpt-5.2")

    assert _input_kilo_is_told_of(kilo_container, "openai/gpt-5.2") == 9200
    assert _input_kilo_is_told_of(kilo_container, "kilo/openai/gpt-5.1") == 9200
    assert _input_kilo_is_told_of(kilo_container, "kilo/anthropic/claude-opus-5.6") == 1200  # Anthropic's format has the cached ones apart


@pytest.mark.parametrize("folder", ["", "claude-code"])
def test_an_agents_container_cant_use_up_the_hosts_processes(folder):
    import yaml

    service = yaml.safe_load((COMPOSE_FILE.parent / folder / "compose.yaml").read_text())["services"]["default"]
    assert service["pids_limit"] == 2048


def test_a_token_of_the_users_is_redacted_from_a_docker_runs_record(kilo_container, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_made_up_0123456789")
    kilo_container.stderr = "saw ghp_made_up_0123456789"

    kilo_container.run()

    assert kilo_container.stored["kilo_run"]["stderr"] == "saw [redacted]"
