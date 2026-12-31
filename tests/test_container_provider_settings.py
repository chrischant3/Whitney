"""The provider settings a Docker run's Kilo is told: none that says it is a login, and none in Inspect's log."""

import contextlib
import json
import uuid
from types import SimpleNamespace

import pytest
from inspect_ai import Task, eval
from inspect_ai.dataset import MemoryDataset, Sample

from test_own_kilo_provider import MODEL_A, company, kilo_config, no_keys_of_the_developers  # the last two are fixtures
from whitney import agent, container, kilo_models

BRIDGE = {"baseURL": "http://localhost:13131/v1"}
VALUE = "made-up-key-0123456789"
LOGINS = [
    "apiKeyPrimary", "APIKeyPrimary", "apikeyprimary", "keys_by_team", "keyring", "privateKeyPem", "private", "pem", "clientSecretValue", "secretsFile",
    "tokenValue", "tokensByTeam", "auth_header", "authorizationValue", "bearerValue", "credentialFile", "cred", "creds", "jwt", "pat",
    "passwordHint", "passphraseText", "passcode", "passwd", "dbpasswd", "pwd", "userPwd", "pass", "smtpPass", "smtppass",
    "cert", "certificate", "signature", "dsn", "connectionString", "connection_string", "sessionId", "cookieJar", "login", "licence", "license",
    "clientKeyText",
]  # fmt: skip


@pytest.mark.parametrize("name", LOGINS)
def test_a_setting_whose_name_says_login_anywhere_in_it_never_reaches_the_container(kilo_config, name):
    plain = {name: VALUE, "serviceTier": "flex"}
    given = plain | {"extraBody": {"metadata": plain, "list": [plain]}}
    kilo_config(company=company(options=given, models={"model-a": MODEL_A | {"options": given}, name: MODEL_A}))

    told = kilo_models.container_provider("company/model-a", BRIDGE)["company"]

    kept = {"serviceTier": "flex", "extraBody": {"metadata": {"serviceTier": "flex"}, "list": [{"serviceTier": "flex"}]}}
    assert told["options"] == kept | BRIDGE
    assert told["models"] == {"model-a": MODEL_A | {"options": kept}, name: MODEL_A}  # a model may have any name


def test_a_setting_with_a_name_only_close_to_a_login_reaches_the_container(kilo_config):
    close = {
        "tokenizer": "cl100k", "monkeyMode": "a", "keyboard": "a", "author": "a", "patch": "a", "passThrough": "a", "certainty": "high",
        "useAuth": True, "keyRotationDays": 30, "privateMode": False,
    }  # fmt: skip
    kilo_config(company=company(options=close))

    assert kilo_models.container_provider("company/model-a", BRIDGE)["company"]["options"] == close | BRIDGE


@pytest.mark.parametrize("agents", [{}, {"reviewer": {"model": "company/model-b"}}], ids=["no agent names a model", "an agent names a model"])
def test_inspects_log_of_a_docker_run_holds_no_provider_setting_the_container_is_told(kilo_config, tmp_path, monkeypatch, agents):
    """A list of names can miss a key, so what the container is told of a provider stays out of the log.

    The log is Inspect's own, of the real agent in Inspect's local sandbox. The
    bridge and Kilo are stand-ins: this Kilo prints its config when asked, as
    `kilo debug config` does, and otherwise notes what it was told.
    """
    options = {"baseURL": "https://llm-proxy.example.com/v1", "apiKey": "{env:COMPANY_LLM_KEY}", "workspace": VALUE}
    kilo_config(company=company(options=options, models={"model-a": MODEL_A, "model-b": MODEL_A}))
    shown, told, kilo = tmp_path / "shown.json", tmp_path / "told", tmp_path / "bin/kilo"
    shown.write_text(json.dumps({"agent": agents, "provider": {"company": {"options": options}}}))
    told.mkdir()
    kilo.parent.mkdir()
    kilo.write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = debug ]; then cat "{shown}"; fi\n'
        f'if [ "$1" = run ]; then cp "$HOME/.config/kilo/kilo.json" "{told}/config"; printf %s "$KILO_CONFIG_CONTENT" > "{told}/agents"; fi\n'
    )
    kilo.chmod(0o755)
    monkeypatch.setenv("PATH", f"{kilo.parent}:/usr/bin:/bin")

    @contextlib.asynccontextmanager
    async def bridge(state, **_):
        yield SimpleNamespace(port=13131, state=state)

    monkeypatch.setattr(agent, "sandbox_agent_bridge", bridge)
    monkeypatch.setattr(agent, "DOCKER_HOME", str(tmp_path / "home-in-the-container"))
    # A run ends by stopping every process with its mark. Here that is on this machine, so the mark is this test's own.
    monkeypatch.setattr(container, "MARK", f"AGENT_SESSION_{uuid.uuid4().hex}")
    monkeypatch.setattr(kilo_models, "public_list", lambda: None)
    dataset = MemoryDataset([Sample(input="hello", files={"project/README.md": "x"})])
    task = Task(dataset=dataset, solver=agent.kilo(model="company/model-a", execution="docker"), sandbox="local")

    [log] = eval(task, model="mockllm/model", log_dir=str(tmp_path / "logs"), display="none")

    assert log.status == "success"
    assert VALUE in (told / "config").read_text() and (VALUE in (told / "agents").read_text()) == bool(agents)
    logged = log.model_dump_json()
    assert VALUE not in logged
    assert "kilo --version" in logged  # the log still has the run's other commands
    assert ("kilo run" in logged) == (not agents)
