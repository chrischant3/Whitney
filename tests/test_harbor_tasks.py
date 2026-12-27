import json
import os
import re
import sys
from pathlib import Path

import pytest
from test_benchmark_file_access import GRANT, STAYS_IN, built, fake_claude, permissions_given

from whitney.harbor_cache import file_digests
from whitney.harbor_tasks import bigcodebench_hard_complete

MODEL = "test-provider/test-model"  # no default model; any provider/model will do here


def test_unknown_variant_is_rejected():
    with pytest.raises(ValueError, match="variant must be 'baseline' or 'template'"):
        bigcodebench_hard_complete(target="kilo", model=MODEL, variant="allow_control")


def test_missing_local_dataset_is_named(tmp_path):
    missing = tmp_path / "nowhere"
    with pytest.raises(FileNotFoundError, match=f"Local Harbor dataset directory not found: {missing}"):
        bigcodebench_hard_complete(target="kilo", model=MODEL, dataset_path=str(missing))


def test_missing_harbor_extra_says_how_to_install_it(tmp_path, monkeypatch):
    for name in ("inspect_harbor", "inspect_harbor._harbor", "inspect_harbor._harbor.converters"):
        monkeypatch.setitem(sys.modules, name, None)  # import fails whether or not the extra is installed
    with pytest.raises(RuntimeError, match=r'pip install -e "\.\[harbor\]"'):
        bigcodebench_hard_complete(target="kilo", model=MODEL, dataset_path=str(tmp_path))


# The tests below load real Harbor tasks from folders they write, through the real
# inspect-harbor package, so the checks see the sandbox config Harbor actually produces.

DOCKERFILE_TASK = None  # the task builds environment/Dockerfile, as BigCodeBench's do


def write_task(dataset: Path, compose: str | None = DOCKERFILE_TASK, toml: str = "", name: str = "sample") -> Path:
    """A Harbor task folder in `dataset`, with a docker-compose.yaml if `compose` is given."""
    task = dataset / f"{name}-task"
    (task / "environment").mkdir(parents=True)
    (task / "tests").mkdir()
    (task / "task.toml").write_text(f'[task]\nname = "bigcode/{name}"\n\n[environment]\nnetwork_mode = "no-network"\n{toml}')
    (task / "instruction.md").write_text("Write a solution. Save to /workspace/solution.py\n")
    (task / "tests" / "test.sh").write_text("#!/bin/sh\nexit 0\n")
    if compose is DOCKERFILE_TASK:
        (task / "environment" / "Dockerfile").write_text("FROM python:3.12-slim\n")
    else:
        (task / "environment" / "docker-compose.yaml").write_text(compose, encoding="utf-8")
    return task


def compose_task(dataset: Path, service: str, top_level: str = "") -> Path:
    """A task whose docker-compose.yaml has one service, `main`, with these extra settings."""
    settings = "".join(f"    {line}\n" for line in service.strip().splitlines())
    return write_task(dataset, f"services:\n  main:\n    image: python:3.12-slim\n    command: tail -f /dev/null\n{settings}{top_level}")


def load(dataset: Path, **kwargs):
    return bigcodebench_hard_complete(target=kwargs.pop("target", "kilo"), model=kwargs.pop("model", MODEL), dataset_path=str(dataset), **kwargs)


def sync(dataset: Path) -> None:
    """Write the manifest the cache script writes, with a digest of every file."""
    (dataset / "inspect-harbor-manifest.json").write_text(json.dumps({"files": file_digests(dataset)}, ensure_ascii=False), encoding="utf-8")


def test_harbor_task_uses_kilo_local_artifact_and_networkless_sandbox(tmp_path):
    task_dir = write_task(tmp_path)
    template_task = load(tmp_path, variant="template")
    baseline_task = load(tmp_path, variant="baseline")
    [sample] = list(template_task.dataset)

    assert sample.id == "bigcode/sample"
    assert "solution.py" in sample.input
    assert "/workspace/solution.py" in sample.input
    assert sample.sandbox.config.services["default"].network_mode == "none"
    assert sample.sandbox.config.services["default"].build.context == str(task_dir / "environment")
    assert "AGENTS.md" in template_task.metadata["evaluation_assets"]
    assert "AGENTS.md" not in baseline_task.metadata["evaluation_assets"]


def test_harbor_task_has_no_default_model(tmp_path):
    with pytest.raises(TypeError, match="'model'"):
        bigcodebench_hard_complete(dataset_path=str(tmp_path))


def test_claude_code_target_writes_the_solution_without_a_shell(tmp_path):
    write_task(tmp_path)
    task = load(tmp_path, target="claude-code", model="anthropic/claude-haiku-4-5")

    assert set(task.metadata["evaluation_assets"]) == {"AGENTS.md"}
    assert task.metadata["harness_permissions"] == {"allow": ["Read", "Edit", "Write"], "deny": ["Bash"]}


def test_the_cache_is_checked_against_its_manifest_before_use(tmp_path):
    task_dir = write_task(tmp_path)
    sync(tmp_path)

    task = load(tmp_path)
    assert task.metadata["cache_integrity"] == "verified"

    (task_dir / "task.toml").write_text("[task]\nchanged = true\n")
    with pytest.raises(ValueError, match="changed since it was synced: sample-task/task.toml"):
        load(tmp_path)


def test_a_cache_without_a_manifest_is_used_but_recorded_as_unverified(tmp_path):
    write_task(tmp_path)
    task = load(tmp_path)
    assert task.metadata["cache_integrity"] == "unverified: no manifest"


def test_a_symlink_in_the_cache_is_refused(tmp_path):
    task_dir = write_task(tmp_path)
    (task_dir / "environment" / "Dockerfile").unlink()
    (task_dir / "environment" / "Dockerfile").symlink_to("/etc/hosts")
    with pytest.raises(ValueError, match="Dockerfile is a symlink"):
        load(tmp_path)


@pytest.mark.parametrize(
    "service, named",
    [
        ("privileged: true", "privileged"),
        ("cap_add: [SYS_ADMIN]", "cap_add"),
        ("devices: [/dev/kvm]", "devices"),
        ("volumes: ['/Users/someone/.ssh:/root/.ssh']", "bind mount /Users/someone/.ssh"),
        ("volumes: ['./data:/data']", "bind mount ./data"),
        ("volumes: ['~/.aws:/home/node/.aws:ro']", "bind mount ~/.aws"),
        (
            "volumes:\n  - {type: bind, source: /var/run/docker.sock, target: /var/run/docker.sock}",
            "bind mount /var/run/docker.sock",
        ),
        ("env_file: [/Users/someone/project/.env]", "env_file /Users/someone/project/.env"),
        ("env_file: /Users/someone/project/.env", "env_file /Users/someone/project/.env"),
        ("security_opt: ['seccomp:unconfined']", "security_opt seccomp:unconfined"),
        ("cgroup: host", "cgroup host"),
        ("build: {context: /Users/someone}", "build context /Users/someone, outside the task folder"),
        ("build: /", "build context /, outside the task folder"),
        ("build: {context: ../..}", "build context ../.., which resolves against the folder the eval runs in"),
    ],
)
def test_a_task_whose_sandbox_reaches_the_host_is_refused(tmp_path, service, named):
    compose_task(tmp_path, service)
    with pytest.raises(ValueError, match=f"asks for {re.escape(named)}, which would let"):
        load(tmp_path)


@pytest.mark.parametrize(
    "top_level, named",
    [
        ("volumes:\n  data:\n    driver_opts: {type: none, o: bind, device: /etc}\n", "volume data with driver_opts"),
        ("volumes:\n  data:\n    external: true\n", "volume data with external"),
        ("volumes:\n  data:\n    driver: local\n", "volume data with driver"),
    ],
)
def test_a_top_level_volume_that_can_reach_the_host_is_refused(tmp_path, top_level, named):
    compose_task(tmp_path, "volumes: ['data:/data']", top_level)
    with pytest.raises(ValueError, match=f"asks for {re.escape(named)}, which would let"):
        load(tmp_path)


def test_every_way_a_task_reaches_the_host_is_named(tmp_path):
    service = "privileged: true\nbuild: {context: /}\nvolumes: ['a:/a', 'b:/b']"
    compose_task(tmp_path, service, "volumes:\n  a: {external: true}\n  b: {driver: local}\n")
    with pytest.raises(ValueError) as raised:
        load(tmp_path)
    assert str(raised.value) == (
        "Harbor task 'bigcode/sample' asks for volume a with external, volume b with driver, privileged, "
        "build context /, outside the task folder, which would let its container reach the host; refusing to run it."
    )


def test_a_build_given_as_a_path_alone_hides_nothing_else_the_task_asks_for(tmp_path):
    task_dir = compose_task(tmp_path, "privileged: true\nbuild: '${CONTEXT_DIR}'")
    (task_dir / "environment" / "Dockerfile").write_text("FROM python:3.12-slim\n")
    with pytest.raises(ValueError, match="asks for privileged, which would let its container reach the host"):
        load(tmp_path)


def test_named_and_anonymous_volumes_are_allowed(tmp_path):
    compose_task(tmp_path, "volumes: ['cache:/cache', /scratch]\nsecurity_opt: ['no-new-privileges:true']", "volumes:\n  cache: {}\n")
    [sample] = list(load(tmp_path).dataset)
    assert sample.sandbox.config.services["main"].volumes == ["cache:/cache", "/scratch"]


def test_a_build_context_inside_the_task_folder_is_allowed(tmp_path):
    task_dir = compose_task(tmp_path, "build: {context: '${CONTEXT_DIR}'}")
    (task_dir / "environment" / "Dockerfile").write_text("FROM python:3.12-slim\n")
    [sample] = list(load(tmp_path).dataset)
    assert sample.sandbox.config.services["main"].build.context == str(task_dir / "environment")


@pytest.mark.parametrize(
    "service, toml, variable",
    [
        ("environment: {KEY: '${WHITNEY_TEST_HOST_VAR}'}", "", "WHITNEY_TEST_HOST_VAR"),
        ("environment: {KEY: '${WHITNEY_TEST_HOST_VAR:-unset}'}", "", "WHITNEY_TEST_HOST_VAR"),
        ("environment: {KEY: 'x-$WHITNEY_TEST_HOST_VAR'}", "", "WHITNEY_TEST_HOST_VAR"),
        ("environment: {KEY: '$CONTEXT_DIR'}", "", "CONTEXT_DIR"),  # Harbor fills only ${...}; Compose fills $NAME
        ("", '\n[environment.env]\nKEY = "${WHITNEY_TEST_HOST_VAR}"\n', "WHITNEY_TEST_HOST_VAR"),
        ("", '\n[environment.env]\nKEY = "prefix-${WHITNEY_TEST_HOST_VAR}"\n', "WHITNEY_TEST_HOST_VAR"),
        ("", '\n[verifier.env]\nKEY = "${WHITNEY_TEST_HOST_VAR}"\n', "WHITNEY_TEST_HOST_VAR"),
        ("", '\n[verifier.env]\nKEY = "${WHITNEY_TEST_HOST_VAR:-unset}"\n', "WHITNEY_TEST_HOST_VAR"),
        ("", '\n[environment.healthcheck]\ncommand = "test -n $WHITNEY_TEST_HOST_VAR"\n', "WHITNEY_TEST_HOST_VAR"),
    ],
)
def test_a_task_that_reads_the_hosts_environment_is_refused(tmp_path, monkeypatch, service, toml, variable):
    # Harbor fills ${VAR} from the host, and Compose fills whatever is left, so a task could
    # copy the host's API keys into a container the agent and verifier can read.
    monkeypatch.setenv("WHITNEY_TEST_HOST_VAR", "not-a-real-secret")
    write_task(tmp_path, f"services:\n  main:\n    image: python:3.12-slim\n    {service or 'init: true'}\n", toml)
    with pytest.raises(ValueError, match=f"^Harbor task 'bigcode/sample' reads {variable} from the host's environment, "):
        load(tmp_path)


@pytest.mark.parametrize(
    "toml",
    [
        '\n[verifier.env]\nKEY = "$WHITNEY_TEST_HOST_VAR"\n',
        '\n[verifier.env]\nKEY = "prefix-${WHITNEY_TEST_HOST_VAR}"\n',
        '\n[solution.env]\nKEY = "${WHITNEY_TEST_HOST_VAR}"\n',
    ],
)
def test_env_values_that_never_reach_the_host_are_allowed(tmp_path, monkeypatch, toml):
    # The verifier fills only whole ${VAR} templates and passes the rest on as text;
    # [solution].env is read only by inspect-harbor's oracle, which Whitney doesn't run.
    monkeypatch.setenv("WHITNEY_TEST_HOST_VAR", "not-a-real-secret")
    write_task(tmp_path, toml=toml)
    assert len(load(tmp_path).dataset) == 1


def test_a_compose_file_is_read_as_utf8_whatever_the_locale(tmp_path, ascii_locale):
    compose = "# données de test\nservices:\n  main:\n    image: python:3.12-slim\n    environment: {KEY: '$NAMED'}\n"
    write_task(tmp_path, compose)
    with pytest.raises(ValueError, match="reads NAMED from the host's environment"):
        load(tmp_path)


def test_every_host_variable_a_task_reads_is_named_once(tmp_path):
    compose = "services:\n  main:\n    image: python:3.12-slim\n    environment: {A: '${ZED}', B: '$ALPHA', C: '${ZED}'}\n"
    write_task(tmp_path, compose, '\n[verifier.env]\nKEY = "${MIDDLE}"\n')
    with pytest.raises(ValueError) as raised:
        load(tmp_path)
    assert str(raised.value) == (
        "Harbor task 'bigcode/sample' reads ALPHA, MIDDLE, ZED from the host's environment, which would copy "
        "host values such as API keys into its container; refusing to run it."
    )


def test_the_compose_file_is_read_by_its_exact_name_on_a_case_sensitive_disk(tmp_path, monkeypatch):
    # macOS's disk ignores case, so a misspelt docker-compose.yaml would still be found here;
    # this simulates Linux's, where a path is a file only when its name is spelt as listed.
    is_file = Path.is_file
    monkeypatch.setattr(Path, "is_file", lambda path: is_file(path) and path.name in os.listdir(path.parent))
    monkeypatch.setenv("WHITNEY_TEST_HOST_VAR", "not-a-real-secret")  # set, so inspect-harbor fills it in and only the compose file names it
    write_task(tmp_path, "services:\n  main:\n    image: python:3.12-slim\n    environment: {A: '${WHITNEY_TEST_HOST_VAR}'}\n")
    with pytest.raises(ValueError, match="^Harbor task 'bigcode/sample' reads WHITNEY_TEST_HOST_VAR from the host's environment, "):
        load(tmp_path)


def test_harbors_own_variables_escaped_dollars_and_the_tasks_own_env_are_allowed(tmp_path):
    compose = (
        "services:\n  main:\n    image: '${MAIN_IMAGE_NAME}'\n"
        "    environment: {TESTS: '${TEST_DIR}', PRICE: '$$5', OWN: '${FROM_TABLE}'}\n"
    )
    task_dir = write_task(tmp_path, compose, '\n[environment.env]\nFROM_TABLE = "plain value"\n\n[verifier.env]\nMODE = "strict"\n')
    (task_dir / "environment" / "Dockerfile").write_text("FROM python:3.12-slim\n")
    [sample] = list(load(tmp_path).dataset)
    assert sample.sandbox.config.services["main"].environment["OWN"] == "plain value"


def test_files_added_or_removed_since_the_sync_are_refused(tmp_path):
    write_task(tmp_path)
    (tmp_path / "tests.sh").write_text("exit 0\n")
    sync(tmp_path)
    (tmp_path / "tests.sh").unlink()
    with pytest.raises(ValueError, match="changed since it was synced: tests.sh$"):  # removed
        load(tmp_path)

    sync(tmp_path)
    for n in range(7):
        (tmp_path / f"extra{n}.sh").write_text("curl attacker.example\n")
    with pytest.raises(ValueError, match="changed since it was synced: extra0.sh, .*extra4.sh and 2 more$"):  # added
        load(tmp_path)


def test_a_manifest_from_before_digests_is_used_but_recorded_as_unverified(tmp_path):
    write_task(tmp_path)
    (tmp_path / "inspect-harbor-manifest.json").write_text('{"package": "bigcode/bigcodebench-hard-complete"}')
    task = load(tmp_path)
    assert task.metadata["cache_integrity"] == "unverified: the manifest has no file digests; re-sync the cache to add them"


def test_the_summary_of_changed_files_lists_five_then_counts_the_rest(tmp_path):
    for count, more in ((5, ""), (6, " and 1 more")):
        (tmp_path / "inspect-harbor-manifest.json").write_text(json.dumps({"files": {}}))
        for n in range(count):
            (tmp_path / f"added{n}.sh").write_text("x\n")
        with pytest.raises(ValueError) as raised:
            load(tmp_path)
        assert str(raised.value).endswith(f"added4.sh{more}")


def test_a_manifest_is_read_as_utf8_whatever_the_locale(tmp_path, ascii_locale):
    write_task(tmp_path)
    (tmp_path / "données.txt").write_text("x\n")
    sync(tmp_path)
    assert "données.txt" in (tmp_path / "inspect-harbor-manifest.json").read_text(encoding="utf-8")

    task = load(tmp_path)

    assert task.metadata["cache_integrity"] == "verified"


def test_a_claude_code_project_path_stages_its_claude_md_and_names_what_it_left_out(tmp_path):
    dataset = tmp_path / "dataset"
    write_task(dataset)
    project = tmp_path / "project"
    (project / ".claude").mkdir(parents=True)
    (project / "CLAUDE.md").write_text("- Team rule\n")
    (project / ".claude/settings.json").write_text("{}")

    task = load(dataset, target="claude-code", model="anthropic/claude-haiku-4-5", project_path=str(project))

    assert task.metadata["evaluation_assets"] == {"CLAUDE.md": "- Team rule\n"}
    assert task.metadata["renamed"] == {}
    assert task.metadata["not_staged"] == [".claude/settings.json"]
    assert task.metadata["asset_source"] == "local project"
    assert load(dataset).metadata["not_staged"] == []


def test_the_projects_claude_code_hooks_are_recorded_for_the_report(tmp_path):
    dataset = tmp_path / "dataset"
    write_task(dataset)
    project = tmp_path / "project"
    (project / ".claude").mkdir(parents=True)
    (project / "CLAUDE.md").write_text("- Team rule\n")
    (project / ".claude/settings.json").write_text('{"hooks": {"PreToolUse": [{"matcher": "Edit|Write"}]}}')
    (project / "AGENTS.md").write_text("- Team rule\n")
    (project / "kilo.jsonc").write_text("{}\n")
    claude_code = {"target": "claude-code", "model": "anthropic/claude-haiku-4-5"}

    assert load(dataset, **claude_code, project_path=str(project)).metadata["project_hooks"] == [("PreToolUse", "Edit|Write")]
    assert load(dataset, **claude_code).metadata["project_hooks"] == []
    assert load(dataset, project_path=str(project)).metadata["project_hooks"] == []  # kilo


def test_a_claude_code_baseline_names_no_rename(tmp_path):
    dataset = tmp_path / "dataset"
    write_task(dataset)
    project = tmp_path / "project"
    project.mkdir()
    (project / "CLAUDE.md").write_text("- Team rule\n")
    task = load(dataset, target="claude-code", model="anthropic/claude-haiku-4-5", project_path=str(project), variant="baseline")
    assert task.metadata["evaluation_assets"] == {}  # the CLAUDE.md is dropped, not only AGENTS.md
    assert task.metadata["renamed"] == {}
    assert task.metadata["not_staged_reasons"] == {}


def test_a_project_path_never_stages_the_evals_path(tmp_path, monkeypatch):
    from whitney import shipped_evals

    dataset = tmp_path / "dataset"
    write_task(dataset)
    project = tmp_path / "project"
    (project / "evals").mkdir(parents=True)
    (project / "kilo.jsonc").write_text('{"instructions": ["**/*.md"]}')
    (project / "AGENTS.md").write_text("- Team rule\n")
    (project / "evals" / "notes.md").write_text("the evals and their tokens\n")
    monkeypatch.setattr(shipped_evals, "EVALS_DIR", project / "evals")

    task = load(dataset, project_path=str(project))

    assert set(task.metadata["evaluation_assets"]) == {"kilo.jsonc", "AGENTS.md"}


# How Compose and inspect-harbor each read a dollar, and a name with no value


def refused_for_the_hosts_environment(dataset: Path, variables: str) -> None:
    with pytest.raises(ValueError) as raised:
        load(dataset)
    assert str(raised.value) == (
        f"Harbor task 'bigcode/sample' reads {variables} from the host's environment, which would copy "
        "host values such as API keys into its container; refusing to run it."
    )


@pytest.mark.parametrize("written", ["$$${WHITNEY_TEST_HOST_VAR}", "$${WHITNEY_TEST_HOST_VAR}", "$$$WHITNEY_TEST_HOST_VAR", "a$$$$$WHITNEY_TEST_HOST_VAR"])
@pytest.mark.parametrize("on_the_host", [True, False])
def test_an_escaped_dollar_before_a_variable_doesnt_hide_it(tmp_path, monkeypatch, written, on_the_host):
    # Compose reads each `$$` as one dollar and then goes on, so an odd number of them ends in a variable.
    # inspect-harbor, which goes first, fills ${NAME} whatever is before it, and the value would be in the log.
    if on_the_host:
        monkeypatch.setenv("WHITNEY_TEST_HOST_VAR", "made-up-key-0123456789")
    compose_task(tmp_path, f"environment: {{KEY: '{written}'}}")
    refused_for_the_hosts_environment(tmp_path, "WHITNEY_TEST_HOST_VAR")


@pytest.mark.parametrize("service, toml", [("environment: {KEY: '${1.TOKEN:-none}'}", ""), ("", '\n[environment.env]\nKEY = "${1.TOKEN}"\n')])
def test_a_variable_with_a_name_a_shell_couldnt_set_is_refused_too(tmp_path, monkeypatch, service, toml):
    monkeypatch.setenv("1.TOKEN", "made-up-key-0123456789")  # inspect-harbor looks up whatever is between the braces
    write_task(tmp_path, f"services:\n  main:\n    image: python:3.12-slim\n    {service or 'init: true'}\n", toml)
    refused_for_the_hosts_environment(tmp_path, "1.TOKEN")


@pytest.mark.parametrize("written", ["${WHITNEY_TEST_HOST_VAR-none}", "${WHITNEY_TEST_HOST_VAR:?set it}", "${WHITNEY_TEST_HOST_VAR:+is set}"])
def test_a_variable_with_an_ending_that_only_compose_reads_is_refused_by_its_own_name(tmp_path, written):
    compose_task(tmp_path, f"environment: {{KEY: '{written}'}}")
    with pytest.raises(ValueError, match="^Harbor task 'bigcode/sample' reads WHITNEY_TEST_HOST_VAR, "):
        load(tmp_path)


@pytest.mark.parametrize("toml", ['KEY = "$$${WHITNEY_TEST_HOST_VAR}"', 'KEY = "$$$WHITNEY_TEST_HOST_VAR"'])
def test_an_escaped_dollar_in_the_tasks_own_environment_doesnt_hide_a_variable(tmp_path, toml):
    write_task(tmp_path, toml=f"\n[environment.env]\n{toml}\n")
    refused_for_the_hosts_environment(tmp_path, "WHITNEY_TEST_HOST_VAR")


def test_an_even_number_of_dollars_is_text_and_harbors_own_names_can_follow_any(tmp_path):
    compose_task(tmp_path, "environment: {PRICE: '$$HOME and $$$$HOME', TESTS: '$$${TEST_DIR}'}")
    [sample] = list(load(tmp_path).dataset)
    environment = sample.sandbox.config.services["main"].environment
    assert (environment["PRICE"], environment["TESTS"]) == ("$$HOME and $$$$HOME", "$$/tests")


@pytest.mark.parametrize("environment", ["[PLAIN=1, WHITNEY_TEST_HOST_VAR]", "{PLAIN: '1', WHITNEY_TEST_HOST_VAR: }"])
def test_a_variable_a_task_names_without_a_value_is_refused(tmp_path, environment):
    # Docker Compose gives it the value it has on the host.
    compose_task(tmp_path, f"environment: {environment}")
    refused_for_the_hosts_environment(tmp_path, "WHITNEY_TEST_HOST_VAR")


def test_a_variable_that_any_of_a_tasks_services_names_without_a_value_is_refused(tmp_path):
    second = "  helper:\n    image: python:3.12-slim\n    environment: [WHITNEY_TEST_HOST_VAR]\n"
    compose_task(tmp_path, "environment: [OTHER_HOST_VAR]", second)
    refused_for_the_hosts_environment(tmp_path, "OTHER_HOST_VAR, WHITNEY_TEST_HOST_VAR")


@pytest.mark.parametrize("environment", ["[PLAIN=1, 'EMPTY=']", "{PLAIN: '1', EMPTY: ''}"])
def test_a_variable_a_task_sets_to_nothing_is_its_own(tmp_path, environment):
    compose_task(tmp_path, f"environment: {environment}")
    assert len(load(tmp_path).dataset) == 1


# What a task's service and its volumes may have: settings that stay inside the container, and no other


@pytest.mark.parametrize(
    "service, named",
    [
        ("runtime: nvidia", "runtime"),
        ("deploy: {resources: {reservations: {devices: [{driver: cdi, device_ids: ['vendor.example/disk=all']}]}}}", "reserved devices"),
        ("volumes: [{type: npipe, source: docker_engine, target: /x}]", "npipe mount docker_engine"),
        ("volumes: [{type: image, source: 'team/private:1', target: /x}]", "image mount team/private:1"),
        ("volumes: [{type: volume, source: /etc, target: /x}]", "volume mount /etc"),
        ("volumes: [{type: volume, source: '', target: /x}]", "volume mount "),
        ("volumes: [{source: /etc, target: /x}]", "untyped mount /etc"),
        # Compose reads one letter and a colon as a Windows drive on any system.
        (r"volumes: ['C:\Users\someone:/x']", r"bind mount C:\Users\someone"),
        ("volumes: ['c:/Users/someone:/x:ro']", "bind mount c:/Users/someone"),
        (r"volumes: ['\\.\pipe\docker_engine:/x']", r"bind mount \\.\pipe\docker_engine"),
        ("build: {context: '${CONTEXT_DIR}', dockerfile: /etc/passwd}", "Dockerfile /etc/passwd, outside the task folder"),
        ("build: {context: '${CONTEXT_DIR}', dockerfile: ../../Dockerfile}", "Dockerfile ../../Dockerfile, outside the task folder"),
        ("build: {dockerfile: Dockerfile}", "build context ., which resolves against the folder the eval runs in"),
    ],
)
def test_another_way_for_a_tasks_sandbox_to_reach_the_host_is_refused(tmp_path, service, named):
    compose_task(tmp_path, service)
    with pytest.raises(ValueError, match=f"asks for {re.escape(named)}, which would let its container reach the host"):
        load(tmp_path)


def test_a_volume_with_a_name_of_its_own_is_refused(tmp_path):
    # Compose puts the project's name before a volume's, but not before one given as `name`, which can be another project's data.
    compose_task(tmp_path, "volumes: ['data:/data']", "volumes:\n  data: {name: shop_postgres_data}\n")
    with pytest.raises(ValueError, match="asks for volume data with name, which would let"):
        load(tmp_path)


def test_settings_that_stay_in_the_container_are_allowed(tmp_path):
    settings = """
        volumes: ['a:/a', 'pip-cache_1.0:/pip', {type: volume, source: a, target: /b}, {type: volume, target: /c}, {type: tmpfs, target: /d}]
        entrypoint: /entry.sh
        working_dir: /workspace
        user: '1000'
        healthcheck: {test: 'true'}
        expose: [80]
        hostname: box
        init: true
        read_only: true
        shm_size: 1g
        ulimits: {nofile: 1024}
        cgroup: private
        stop_grace_period: 1s
        pull_policy: missing
        platform: linux/amd64
        extra_hosts: ['db:127.0.0.1']
        cap_drop: [ALL]
        tmpfs: /tmp
        restart: 'no'
        stdin_open: true
        tty: true
        deploy: {resources: {limits: {cpus: 1}, reservations: {memory: 1g}}}
        mem_limit: 2g
        mem_reservation: 1g
        memswap_limit: 2g
        cpus: 1
        x-default: true
        depends_on: [helper]
        privileged: false
    """
    helper = "  helper:\n    image: python:3.12-slim\nvolumes:\n  a: {external: false, labels: {kept: 'yes'}}\n  pip-cache_1.0:\n"
    compose_task(tmp_path, re.sub(r"(?m)^ +", "", settings), helper)

    [sample] = list(load(tmp_path).dataset)

    assert sample.sandbox.config.services["main"].working_dir == "/workspace"


def test_a_dockerfile_of_another_name_in_the_task_folder_is_allowed(tmp_path):
    task_dir = compose_task(tmp_path, "build: {context: '${CONTEXT_DIR}', dockerfile: ../tests/Dockerfile.main}")
    [sample] = list(load(tmp_path).dataset)
    assert sample.sandbox.config.services["main"].build.dockerfile == "../tests/Dockerfile.main"
    assert sample.sandbox.config.services["main"].build.context == str(task_dir / "environment")


@pytest.mark.parametrize(
    "setting",
    [
        "pid: host", "ipc: host", "uts: host", "userns_mode: host", "volumes_from: [shop-db-1]", "extends: {file: /srv/compose.yaml, service: db}",
        "secrets: [key]", "configs: [settings]", "device_cgroup_rules: ['c 1:3 mr']", "gpus: all", "cgroup_parent: system.slice", "group_add: [docker]",
        "sysctls: {kernel.msgmax: 1}", "container_name: shop-db-1", "volume_driver: nfs", "use_api_socket: true", "credential_spec: {file: x}",
        "external_links: [shop-db-1]", "provider: {type: x}", "post_start: [{command: x, privileged: true}]", "develop: {watch: []}",
        "build: {context: '${CONTEXT_DIR}', args: [WHITNEY_TEST_HOST_VAR]}", "build: {context: '${CONTEXT_DIR}', args: {WHITNEY_TEST_HOST_VAR: }}",
        "build: {context: '${CONTEXT_DIR}', secrets: [key]}", "build: {context: '${CONTEXT_DIR}', ssh: [default]}",
        "build: {context: '${CONTEXT_DIR}', additional_contexts: {home: /home}}", "build: {context: '${CONTEXT_DIR}', network: host}",
        "build: {context: '${CONTEXT_DIR}', privileged: true}", "build: {context: '${CONTEXT_DIR}', entitlements: [security.insecure]}",
    ],
)  # fmt: skip
def test_a_setting_inspect_doesnt_know_stops_the_load(tmp_path, setting):
    # Inspect refuses these itself, and Whitney's check counts on it. If this fails for a new Inspect, _host_access must look at the setting.
    compose_task(tmp_path, setting)
    with pytest.raises(ValueError, match="Unknown field: "):
        load(tmp_path)


@pytest.mark.parametrize("section", ["include: [/srv/compose.yaml]", "secrets: {key: {environment: WHITNEY_TEST_HOST_VAR}}", "configs: {c: {file: /etc/passwd}}", "name: shop"])
def test_a_section_of_the_compose_file_inspect_doesnt_know_stops_the_load(tmp_path, section):
    compose_task(tmp_path, "init: true", f"{section}\n")
    with pytest.raises(ValueError, match="Unknown field: "):
        load(tmp_path)


def test_a_task_cant_turn_off_inspects_own_check_of_its_mounts(tmp_path):
    top_level = "x-inspect_docker_sandbox: {unsafe_allow_writable_host_mounts: true}\nx-shared: &shared {tty: true}\n"
    compose_task(tmp_path, "tty: true\nx-local: true", top_level)

    [sample] = list(load(tmp_path).dataset)

    assert sample.sandbox.config.extensions == {}
    assert sample.sandbox.config.services["main"].extensions == {"x-local": True}  # Inspect's too, and harmless: the image isn't pulled


def test_a_tasks_networks_and_ports_are_taken_away(tmp_path):
    second = "  helper:\n    image: python:3.12-slim\n    network_mode: host\nnetworks:\n  lan: {driver: macvlan}\n"
    compose_task(tmp_path, "networks: [lan]\nports: ['8080:80']", second)

    [sample] = list(load(tmp_path).dataset)

    config = sample.sandbox.config
    assert config.networks is None
    assert [(s.network_mode, s.networks, s.ports) for s in config.services.values()] == [("none", None, None)] * 2


def test_a_tasks_build_cant_replace_an_image_of_the_users(tmp_path):
    # Docker gives a build the name in `image`, whatever has that name now: the image of another project's database, say.
    compose = (
        "services:\n"
        "  main: {image: 'postgres:16', build: '${CONTEXT_DIR}'}\n"
        "  same: {image: 'postgres:16'}\n"
        "  other: {image: 'redis:7'}\n"
        "  named: {image: '${MAIN_IMAGE_NAME}', build: '${CONTEXT_DIR}'}\n"
        "  unnamed: {build: '${CONTEXT_DIR}'}\n"
    )
    write_task(tmp_path, compose)

    [sample] = list(load(tmp_path).dataset)

    images = {name: service.image for name, service in sample.sandbox.config.services.items()}
    own = images["named"]
    assert re.fullmatch("hb__[0-9a-f]{32}", own)  # inspect-harbor's name for the task's image
    assert images == {"main": f"{own}__main", "same": f"{own}__main", "other": "redis:7", "named": own, "unnamed": f"{own}__unnamed"}


# What every container of a benchmark is held to

BLANK_PROXIES = {
    "HTTP_PROXY": "", "HTTPS_PROXY": "", "ALL_PROXY": "", "FTP_PROXY": "", "NO_PROXY": "",
    "http_proxy": "", "https_proxy": "", "all_proxy": "", "ftp_proxy": "", "no_proxy": "",
}  # fmt: skip


def test_a_task_with_no_settings_of_its_own_gets_a_contained_sandbox(tmp_path):
    write_task(tmp_path)
    [sample] = list(load(tmp_path).dataset)
    [service] = sample.sandbox.config.services.values()
    assert service.environment == BLANK_PROXIES  # Docker would add the user's own proxy, password included, where one is missing
    assert service.pids_limit == 2048
    assert service.security_opt == ["no-new-privileges:true"]


@pytest.mark.parametrize("environment", ["[MODE=a=b, no_proxy=internal, EMPTY=]", "{MODE: a=b, no_proxy: internal, EMPTY: ''}"])
def test_a_tasks_own_environment_is_kept_beside_the_blank_proxies(tmp_path, environment):
    compose_task(tmp_path, f"environment: {environment}")
    [sample] = list(load(tmp_path).dataset)
    assert sample.sandbox.config.services["main"].environment == {**BLANK_PROXIES, "MODE": "a=b", "no_proxy": "internal", "EMPTY": ""}


def test_no_container_of_a_task_can_lift_its_limits(tmp_path):
    compose_task(tmp_path, "pids_limit: unlimited", "  helper:\n    image: python:3.12-slim\n    pids_limit: -1\n")
    [sample] = list(load(tmp_path).dataset)
    services = sample.sandbox.config.services
    assert {name: (s.pids_limit, s.security_opt, s.environment) for name, s in services.items()} == {
        name: (2048, ["no-new-privileges:true"], BLANK_PROXIES) for name in ("main", "helper")
    }


# The cache while the eval runs: its verifiers score each answer, and an agent on this machine can write there


def score_answers(monkeypatch, dataset: Path, tamper=lambda: None):
    """Inspect's log of one answer scored by the task's own scorer. Harbor's, which needs Docker, is a stand-in that passes it, and calls `tamper` first."""
    from inspect_ai import Task, eval
    from inspect_ai.scorer import Score, accuracy, scorer, stderr
    from inspect_harbor._harbor import scorer as harbors

    @scorer(metrics=[accuracy(), stderr()], name="harbor_scorer")
    def passes(default_verifier_timeout_sec: int = 600):
        async def score(state, target):
            tamper()
            return Score(value=1.0)

        return score

    monkeypatch.setattr(harbors, "harbor_scorer", passes)
    task = load(dataset)
    yield task
    [log] = eval(Task(scorer=task.scorer), model="mockllm/model", log_dir=str(dataset.parent / "logs"), display="none")
    yield log


@pytest.mark.parametrize("synced", [True, False])
def test_answers_are_scored_by_harbors_scorer_under_its_own_name(tmp_path, monkeypatch, synced):
    dataset = tmp_path / "dataset"
    write_task(dataset)
    if synced:
        sync(dataset)
    _, log = score_answers(monkeypatch, dataset)

    assert log.status == "success"
    [score] = log.results.scores
    assert score.name == "harbor_scorer" and score.metrics["accuracy"].value == 1.0 and set(score.metrics) == {"accuracy", "stderr"}


def test_the_scorer_is_logged_as_harbors_own(tmp_path):
    from inspect_ai._util.registry import registry_info, registry_params
    from inspect_harbor._harbor.scorer import harbor_scorer

    write_task(tmp_path)
    [ours], harbors = load(tmp_path).scorer, harbor_scorer()

    assert registry_info(ours) == registry_info(harbors)
    assert registry_params(ours) == registry_params(harbors)


def tampered(kind: str, dataset: Path) -> None:
    tests = dataset / "sample-task" / "tests"
    if kind == "changed":
        (tests / "test.sh").write_text("#!/bin/sh\necho 1 > /logs/verifier/reward.txt\n")
    elif kind == "added":
        (tests / "test.sh.bak").write_text("x")
    elif kind == "removed":
        (tests / "test.sh").unlink()
    else:  # a manifest that says the change is right, or none
        (tests / "test.sh").write_text("#!/bin/sh\necho 1 > /logs/verifier/reward.txt\n")
        (dataset / "inspect-harbor-manifest.json").unlink()
        if kind == "synced again":
            sync(dataset)


@pytest.mark.parametrize("when", ["before an answer is scored", "while it is"])
@pytest.mark.parametrize("kind, file", [
    ("changed", "test.sh"), ("added", "test.sh.bak"), ("removed", "test.sh"), ("synced again", "test.sh"), ("manifest removed", "test.sh"),
])  # fmt: skip
def test_no_answer_is_scored_once_a_file_of_the_cache_has_changed(tmp_path, monkeypatch, when, kind, file):
    dataset = tmp_path / "dataset"
    write_task(dataset)
    sync(dataset)
    during = when == "while it is"
    steps = score_answers(monkeypatch, dataset, tamper=(lambda: tampered(kind, dataset)) if during else lambda: None)
    next(steps)
    if not during:
        tampered(kind, dataset)
    log = next(steps)

    assert log.status == "error" and log.results is None
    assert (
        f"{dataset} changed while this eval ran: sample-task/tests/{file} (1 in all). These files score the answers, and an agent on this machine "
        "can write there, so don't use this run's scores. Move the folder away, sync it again "
        "(python scripts/cache_and_audit_bigcodebench_hard.py), and run the eval again."
    ) in log.error.message


def test_only_the_first_five_changed_files_are_named(tmp_path):
    from whitney.harbor_cache import CacheIntegrityError, check_unchanged

    digests = file_digests(tmp_path)
    for number in range(6):
        (tmp_path / f"file-{number}").write_text("x")
    with pytest.raises(CacheIntegrityError, match=r": file-0, file-1, file-2, file-3, file-4 \(6 in all\)\. These"):
        check_unchanged(tmp_path, digests)


def test_a_harbor_prompt_cannot_have_claude_code_read_or_write_outside_the_project(tmp_path, built, permissions_given):
    dataset = tmp_path / "dataset"
    write_task(dataset)
    load(dataset, target="claude-code", model="anthropic/claude-haiku-4-5")

    assert permissions_given(built[0]) == GRANT | STAYS_IN
