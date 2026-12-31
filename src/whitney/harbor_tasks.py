"""Local Harbor BigCodeBench-Hard task with the Kilo template and verifier."""

import functools
import re
from copy import deepcopy
from pathlib import Path

from inspect_ai import Task, task
from inspect_ai.dataset import MemoryDataset

from whitney import targets
from whitney.benchmark_project import benchmark_project
from whitney.harbor_cache import check_cache, check_unchanged, file_digests

DEFAULT_HARBOR_DATASET = Path(__file__).resolve().parents[2] / "dataset/harbor/bigcodebench-hard-complete"
HARBOR_OUTPUT_PATH = "/workspace/solution.py"
HARBOR_OUTPUT_ADAPTATION = (
    "Harness note: save the completed solution to `solution.py` in the current working directory. "
    "The harness will copy that file to `/workspace/solution.py` in the Harbor task sandbox before verification. "
    "Do not run shell commands or execute the generated code."
)
HARBOR_HARNESS_PERMISSIONS = {
    "bash": "deny",
    "read": "allow",
    "edit": "allow",
    "external_directory": "deny",
}
# The same in Claude Code's terms. By name alone, `Read`, `Edit` and `Write` are allowed on every path on the
# machine, so both benchmarks also build the agent with claude_stays_in_project, which refuses the rest.
HARBOR_PERMISSIONS = {
    "kilo": HARBOR_HARNESS_PERMISSIONS,
    "claude-code": {"allow": ["Read", "Edit", "Write"], "deny": ["Bash"]},
}
# The variables inspect-harbor fills in a task's docker-compose.yaml itself
# (_expand_compose_vars), besides the task's own [environment].env. Any other
# ${VAR} it fills from the host's environment, and Docker Compose fills every
# $VAR or ${VAR} left in the config the same way.
HARBOR_COMPOSE_VARIABLES = frozenset({
    "CONTEXT_DIR", "MAIN_IMAGE_NAME", "CPUS", "MEMORY", "TEST_DIR",
    "HOST_VERIFIER_LOGS_PATH", "HOST_AGENT_LOGS_PATH", "HOST_ARTIFACTS_PATH",
    "ENV_VERIFIER_LOGS_PATH", "ENV_AGENT_LOGS_PATH", "ENV_ARTIFACTS_PATH",
})  # fmt: skip
# ${NAME...} or $NAME, as Compose reads them: each $$ is a literal $, so $$NAME is text and $$$NAME is a $ and then a variable.
VARIABLE = re.compile(r"(?<!\$)(?:\$\$)*\$(?:\{([A-Za-z_]\w*)|([A-Za-z_]\w*))")
HARBOR_FILLS = re.compile(r"\$\{([^}]+)\}")  # what _expand_compose_vars fills, whatever is before it: to inspect-harbor, $$ is no escape
HARBOR_ENV_TEMPLATE = re.compile(r"\$\{([^}:]+)(?::-.*)?\}")  # inspect-harbor's resolve_env_vars, on a whole value
SAFE_SECURITY_OPTS = {"no-new-privileges", "no-new-privileges:true", "no-new-privileges=true"}
# The settings a task's service may have: they stay inside its container, or _host_access looks at what they say, or the
# task's own value is replaced. A service with any other that Inspect accepts (privileged, cap_add, devices, runtime) is
# refused. Inspect itself refuses the rest of Compose's, such as pid, ipc, volumes_from, extends, secrets and gpus.
SERVICE_SETTINGS = frozenset({
    "image", "build", "command", "entrypoint", "working_dir", "environment", "env_file", "user", "healthcheck", "ports", "expose",
    "volumes", "networks", "network_mode", "hostname", "init", "read_only", "shm_size", "ulimits", "pids_limit", "cgroup",
    "stop_grace_period", "depends_on", "pull_policy", "platform", "extra_hosts", "cap_drop", "security_opt", "tmpfs", "restart",
    "stdin_open", "tty", "deploy", "mem_limit", "mem_reservation", "memswap_limit", "cpus", "x_default",
})  # fmt: skip
# What a top-level volume may have. With a driver or its options it can be a host folder, and with a `name`, or
# `external`, one that another project keeps its data in, which Inspect would delete with the task's own.
VOLUME_SETTINGS = {"labels"}
VOLUME_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")  # Docker's rule for one; any other source of a mount is a path
# The source in a `source:target[:mode]` mount. Compose reads a letter and a `:` as a Windows drive, whatever the system.
MOUNT_SOURCE = re.compile(r"([A-Za-z]:[^:]+|[^:]*):")
# Docker adds the proxy in the user's own ~/.docker/config.json, with any password in it, to every container that doesn't set these.
PROXY_VARIABLES = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "FTP_PROXY", "NO_PROXY")
NO_PROXY = {spelling: "" for name in PROXY_VARIABLES for spelling in (name, name.lower())}
PIDS_LIMIT = 2048  # as in whitney/sandbox: room for a parallel test suite, and an end to a fork bomb before the host's processes run out


@task
def bigcodebench_hard_complete(
    variant: str = "template",
    *,
    target: str,
    model: str,
    dataset_path: str | None = None,
    project_path: str | None = None,
    api_key_env: str | None = None,
    base_url: str | None = None,
) -> Task:
    """Run a local Harbor package copy, syncing Kilo's solution into its sandbox.

    Hub resolution is not used. Kilo runs on the host against a temporary project
    with shell execution denied; only ``solution.py`` is copied into Harbor's
    Docker sandbox. The Harbor verifier runs there with runtime networking off.
    The cache is checked against its manifest's digests first (see
    whitney.harbor_cache) and again around each score, and a task whose sandbox asks for anything that
    could reach the host, such as privileged mode or a bind mount, is refused
    (_host_access).
    target picks the harness and template, project_path a project to read
    instead with that target's loader, and api_key_env and base_url the
    provider key, as in whitney.tasks.agents_md. The project's own config and
    agents can't give the agent more than HARBOR_PERMISSIONS, and a project
    file with one of the run's secrets in it is refused (whitney.benchmark_project).
    """
    if variant not in {"baseline", "template"}:
        raise ValueError("variant must be 'baseline' or 'template'")
    targets.check_target(target, base_url=base_url)
    local_dataset = Path(dataset_path).expanduser() if dataset_path else DEFAULT_HARBOR_DATASET
    if not local_dataset.is_dir():
        raise FileNotFoundError(f"Local Harbor dataset directory not found: {local_dataset}")
    digests = file_digests(local_dataset)
    cache_integrity = check_cache(local_dataset)

    try:
        from inspect_harbor._harbor.converters import _image_name, harbor_task_to_sample
        from inspect_harbor._harbor.scorer import harbor_scorer
        from inspect_harbor._harbor.task import _disambiguate_sample_ids, load_harbor_tasks
    except ImportError as error:
        raise RuntimeError('Install the optional extra with `pip install -e ".[harbor]"`.') from error

    harbor_tasks = load_harbor_tasks(path=local_dataset)
    if not harbor_tasks:
        raise ValueError(f"No Harbor tasks found in {local_dataset}")

    project_files, about_the_project = benchmark_project(target, variant, HARBOR_PERMISSIONS[target], project_path, api_key_env, base_url)

    samples = []
    sample_ids = _disambiguate_sample_ids(harbor_tasks)
    for harbor_task, sample_id in zip(harbor_tasks, sample_ids, strict=True):
        _refuse_host_variables(harbor_task.name, _host_variables(harbor_task))
        sample = harbor_task_to_sample(harbor_task, sample_id=sample_id)
        if HARBOR_OUTPUT_PATH not in sample.input:
            raise ValueError(
                f"Harbor task {harbor_task.name!r} does not use the expected output path "
                f"{HARBOR_OUTPUT_PATH}; cannot sync its solution safely."
            )
        prompt = sample.input.replace(HARBOR_OUTPUT_PATH, "`solution.py` in the current working directory")
        prompt += "\n\n" + HARBOR_OUTPUT_ADAPTATION

        task_sandbox = deepcopy(sample.sandbox)
        services = task_sandbox.config.services
        without_a_value = {name for service in services.values() for name in _named_without_a_value(service.environment or {})}
        _refuse_host_variables(harbor_task.name, _variables_in(task_sandbox.config.model_dump()) | without_a_value)
        task_dir = harbor_task.paths.task_dir.resolve()
        host_access = _host_volumes(task_sandbox.config.volumes or {})
        for service in services.values():
            host_access += _host_access(service, task_dir)
        if host_access:
            raise ValueError(
                f"Harbor task {harbor_task.name!r} asks for {', '.join(host_access)}, "
                "which would let its container reach the host; refusing to run it."
            )
        # Inspect reads its own safety options from a top-level x- section, where a task could turn off its check of mounts.
        task_sandbox.config.extensions.clear()
        # A build under a name the user has an image by, such as postgres:16, would replace that image.
        own_image = _image_name(harbor_task)
        built = {
            service.image: _image_name(harbor_task, name)
            for name, service in services.items()
            if service.build is not None and service.image != own_image
        }
        for service in services.values():
            service.image = built.get(service.image, service.image)
        contain(task_sandbox.config)

        samples.append(
            sample.model_copy(
                update={
                    "input": prompt,
                    "sandbox": task_sandbox,
                    "metadata": {
                        **(sample.metadata or {}),
                        "network_mode_override": "none",
                    },
                }
            )
        )

    return Task(
        name=f"bigcodebench_hard_complete_{variant}",
        dataset=MemoryDataset(samples, name=f"bigcodebench-harbor-{variant}"),
        solver=targets.build_agent(
            target,
            model,
            HARBOR_PERMISSIONS,
            local_project_files=project_files,
            local_output_targets={"solution.py": HARBOR_OUTPUT_PATH},
            claude_stays_in_project=True,
            api_key_env=api_key_env,
            base_url=base_url,
        ),
        scorer=_with_the_cache_checked(harbor_scorer(), local_dataset, digests),
        metadata={
            "variant": variant,
            "target": target,
            "model": model,
            "model_access": targets.model_access(target, api_key_env, base_url),
            "execution": "local",
            **about_the_project,
            "harness_permissions": HARBOR_PERMISSIONS[target],
            "evaluation_preamble": HARBOR_OUTPUT_ADAPTATION,
            "dataset_source": str(local_dataset),
            "harbor_task_count": len(samples),
            "solution_output_path": HARBOR_OUTPUT_PATH,
            "runtime_network": "none",
            "cache_integrity": cache_integrity,
        },
    )


def _with_the_cache_checked(scorer, dataset: Path, digests: dict[str, str]):
    """`scorer`, by its own name in the log, but an error if the cache isn't as it was loaded when an answer is scored.

    Harbor's scorer copies a task's tests from the cache for every answer, and
    an agent on this machine can write there. A file that is changed and put
    back while one answer is scored goes unseen.
    """

    @functools.wraps(scorer)  # with what Inspect's log says of it: its name, its options and its metrics
    async def score(state, target):
        check_unchanged(dataset, digests)
        scored = await scorer(state, target)
        check_unchanged(dataset, digests)
        return scored

    return score


def contain(config) -> None:
    """Hold every container of `config`, the sandbox a benchmark's answers are scored in, to what scoring one needs.

    No network and no published port, no more processes than PIDS_LIMIT, no
    way to more privileges than it starts with, and none of the user's proxy
    settings: a task's own value for one of those variables stays. Memory
    isn't limited here. The build of an image still has a network and the
    user's proxy, since it needs them to download what it installs.
    """
    config.networks = None
    for service in config.services.values():
        service.network_mode = "none"
        service.networks = service.ports = None
        service.pids_limit = PIDS_LIMIT
        service.security_opt = ["no-new-privileges:true"]
        own = service.environment or {}
        if isinstance(own, list):
            own = dict(entry.partition("=")[::2] for entry in own)
        service.environment = {**NO_PROXY, **own}


def _host_access(service, task_dir: Path) -> list[str]:
    """The compose settings in a task's service that would let its container, or the build of its image, reach the host.

    Every setting outside SERVICE_SETTINGS counts, so one that a later
    Inspect accepts does too, until it is looked at here. `task_dir` is the
    task's own folder, the only place a build may read. What an image does
    while it is built isn't looked at: that has a network, and the proxy in
    the user's Docker settings.
    """
    found = [name for name in type(service).model_fields if getattr(service, name) and name not in SERVICE_SETTINGS]
    for volume in service.volumes or []:
        found += _host_mount(volume)
    env_files = service.env_file or []
    found += [f"env_file {path}" for path in ([env_files] if isinstance(env_files, str) else env_files)]
    found += [f"security_opt {option}" for option in service.security_opt or [] if option not in SAFE_SECURITY_OPTS]
    if service.cgroup not in (None, "private"):
        found.append(f"cgroup {service.cgroup}")
    resources = service.deploy and service.deploy.resources
    if resources and resources.reservations and resources.reservations.devices:
        found.append("reserved devices")
    if isinstance(service.build, str):
        found += _outside_build(service.build, None, task_dir)
    elif service.build is not None:
        found += _outside_build(service.build.context or ".", service.build.dockerfile, task_dir)
    return found


def _host_mount(volume) -> list[str]:
    """The mount `volume` of a service, unless it is a volume of the task's own, an anonymous one or a tmpfs."""
    if isinstance(volume, str):
        written = MOUNT_SOURCE.match(volume)  # none without a ':', which is an anonymous volume
        return [] if written is None or VOLUME_NAME.fullmatch(written[1]) else [f"bind mount {written[1]}"]
    if volume.type == "tmpfs" or (volume.type == "volume" and (volume.source is None or VOLUME_NAME.fullmatch(volume.source))):
        return []
    return [f"{volume.type or 'untyped'} mount {volume.source}"]


def _outside_build(context: str, dockerfile: str | None, task_dir: Path) -> list[str]:
    """A build context, or a Dockerfile named in the settings, that would give the image build files from outside the task folder."""
    if not Path(context).is_absolute():
        # Inspect resolves it against the working folder, where the eval runs (its .env included).
        return [f"build context {context}, which resolves against the folder the eval runs in"]
    if not Path(context).resolve().is_relative_to(task_dir):
        return [f"build context {context}, outside the task folder"]
    if dockerfile and not Path(context, dockerfile).resolve().is_relative_to(task_dir):
        return [f"Dockerfile {dockerfile}, outside the task folder"]
    return []


def _host_volumes(volumes: dict) -> list[str]:
    """Top-level named volumes whose options could make them a host folder or another project's volume."""
    return [
        f"volume {name} with {key}"
        for name, options in volumes.items()
        for key, value in (options or {}).items()
        if value and key not in VOLUME_SETTINGS
    ]


def _host_variables(harbor_task) -> set[str]:
    """Host environment variables a task would read, before inspect-harbor fills them in.

    Every variable in task.toml's [environment].env, which reaches the
    container's config; every [verifier].env value that is a whole ${VAR}
    template, which the verifier fills from the host when it scores (others it
    passes on as text); and every variable in the task's docker-compose.yaml
    except those inspect-harbor fills itself. A $${NAME} there counts too:
    Compose reads it as text, but inspect-harbor would have filled it by then.
    [solution].env is read only by inspect-harbor's oracle, which Whitney
    doesn't run.
    """
    config = harbor_task.config
    names = _variables_in(list(config.environment.env.values()))
    filled = [*config.environment.env.values(), *config.verifier.env.values()]
    names |= {match.group(1) for value in filled if (match := HARBOR_ENV_TEMPLATE.fullmatch(value))}
    compose = harbor_task.paths.environment_dir / "docker-compose.yaml"
    if compose.is_file():
        own = HARBOR_COMPOSE_VARIABLES | config.environment.env.keys()
        text = compose.read_text(encoding="utf-8")
        for braced, bare in VARIABLE.findall(text):
            if bare or braced not in own:  # inspect-harbor fills only ${NAME}; Compose fills $NAME
                names.add(braced or bare)
        names |= {braced.partition(":-")[0] for braced in HARBOR_FILLS.findall(text)} - own
    return names


def _named_without_a_value(environment: list[str] | dict[str, str | None]) -> set[str]:
    """The variables a service's `environment` only names (`- NAME`, or `NAME:`), each of which Compose gives the value it has on the host."""
    if isinstance(environment, dict):
        return {name for name, value in environment.items() if value is None}
    return {entry for entry in environment if "=" not in entry}


def _variables_in(node: object) -> set[str]:
    """Names of the $VAR and ${VAR} references in every string of a parsed config, at any depth."""
    if isinstance(node, str):
        return {braced or bare for braced, bare in VARIABLE.findall(node)}
    if isinstance(node, dict):
        node = list(node.values())
    if isinstance(node, list):
        return {name for item in node for name in _variables_in(item)}
    return set()


def _refuse_host_variables(task_name: str, names: set[str]) -> None:
    if names:
        raise ValueError(
            f"Harbor task {task_name!r} reads {', '.join(sorted(names))} from the host's environment, which would "
            "copy host values such as API keys into its container; refusing to run it."
        )
