"""What the IFEvalCode and Harbor evals stage of a project: nothing that gives the agent a shell, and none of the run's secrets.

Both evals run an agent on the host with prompts from a downloaded dataset.
Each test loads the real tasks, on data the test writes, and reads the files
they stage and what their logs say about them. What inspect-harbor reads isn't
looked at here, so a stand-in takes its place: the package needs Python 3.12,
and these tests run on 3.11 too. tests/test_harbor_tasks.py uses the real one.
"""

import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from inspect_ai.dataset import Sample
from inspect_ai.scorer import includes
from inspect_ai.util import ComposeConfig, ComposeService, SandboxEnvironmentSpec

from whitney import project_files, shipped_evals, targets
from whitney.harbor_tasks import bigcodebench_hard_complete
from whitney.interference import ifevalcode

KILO = {"target": "kilo", "model": "test-provider/test-model"}
CLAUDE_CODE = {"target": "claude-code", "model": "anthropic/claude-haiku-4-5"}
CONFIG_REASON = "left out of the staged config: this eval's agent gets no more than the eval's own permissions"
AGENT_REASON = "it sets permissions for an agent, which would come before this eval's own"
KEY = "made-up-key-0123456789"


@pytest.fixture(params=["ifevalcode", "bigcodebench_hard_complete"])
def load(request, tmp_path, monkeypatch):
    """Load one of the two tasks, by its keyword arguments, for a user with no Kilo login or config."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "KILO_CONFIG", "KILO_CONFIG_CONTENT"):
        monkeypatch.delenv(name, raising=False)
    if request.param == "ifevalcode":
        rows = tmp_path / "rows.jsonl"
        rows.write_text(json.dumps({"id": 1, "english_question": "Write a function.", "programming_language": "python"}) + "\n")
        return lambda **kwargs: ifevalcode(dataset_path=str(rows), **kwargs)
    task = tmp_path / "dataset" / "sample-task"
    task.mkdir(parents=True)
    for name, holds in _stand_in_for_inspect_harbor(task).items():
        module = ModuleType(name)
        vars(module).update(holds)
        monkeypatch.setitem(sys.modules, name, module)
    return lambda **kwargs: bigcodebench_hard_complete(dataset_path=str(tmp_path / "dataset"), **kwargs)


def _stand_in_for_inspect_harbor(folder: Path) -> dict[str, dict]:
    """The modules that load Harbor tasks, and what the eval takes from each, for a dataset of one task in `folder`."""
    task = SimpleNamespace(
        name="bigcode/sample",
        config=SimpleNamespace(environment=SimpleNamespace(env={}), verifier=SimpleNamespace(env={})),
        paths=SimpleNamespace(task_dir=folder, environment_dir=folder / "environment"),
    )

    def sample(task, sample_id):
        config = ComposeConfig(services={"default": ComposeService(image="python:3.12-slim")})
        return Sample(input="Save to /workspace/solution.py", id=sample_id, sandbox=SandboxEnvironmentSpec("docker", config))

    return {
        "inspect_harbor": {},
        "inspect_harbor._harbor": {},
        "inspect_harbor._harbor.converters": {"_image_name": lambda *names: "sample", "harbor_task_to_sample": sample},
        "inspect_harbor._harbor.scorer": {"harbor_scorer": includes},
        "inspect_harbor._harbor.task": {
            "_disambiguate_sample_ids": lambda tasks: [task.name for task in tasks],
            "load_harbor_tasks": lambda path: [task],
        },
    }


def project(tmp_path: Path, files: dict[str, str]) -> str:
    folder = tmp_path / "project"
    for relative, text in files.items():
        (folder / relative).parent.mkdir(parents=True, exist_ok=True)
        (folder / relative).write_text(text, encoding="utf-8")
    return str(folder)


def staged(task) -> dict[str, str]:
    return task.metadata["evaluation_assets"]


def staged_config(load, tmp_path, config: dict) -> tuple[dict, list[str]]:
    """The config that is staged for a project with this kilo.jsonc, and the names of what was left out of it."""
    task = load(**KILO, project_path=project(tmp_path, {"kilo.jsonc": json.dumps(config)}))
    names = task.metadata["not_staged"]
    assert task.metadata["not_staged_reasons"] == dict.fromkeys(names, CONFIG_REASON)
    return json.loads(staged(task)["kilo.jsonc"]), [name.removeprefix("kilo.jsonc: ") for name in names]


@pytest.mark.parametrize(
    "permission, kept, left_out",
    [
        ({"bash": "allow", "external_directory": "allow"}, {}, ["permission.bash", "permission.external_directory"]),
        ({"bash": {"*": "allow", "git push *": "deny"}}, {}, ["permission.bash"]),
        # A set of patterns takes the place of the eval's `deny`, and Kilo's own rules allow some of the commands it doesn't name.
        ({"bash": {"rm *": "deny"}}, {}, ["permission.bash"]),
        ({"external_directory": {"/srv/*": "ask"}}, {}, ["permission.external_directory"]),
        # A rule for every tool, or for some by pattern, comes after the eval's own and the last one wins.
        ({"*": "allow"}, {}, ["permission.*"]),
        ({"ba*": {"*": "allow", "rm *": "deny", "mv *": "ask"}}, {"ba*": {"rm *": "deny", "mv *": "ask"}}, ["permission.ba*"]),
        ({"webfetch": "allow", "bash": "deny"}, {"bash": "deny"}, ["permission.webfetch"]),
        # An `ask` takes its place too, and Kilo's own agents allow some commands on top of it.
        ({"bash": "ask", "external_directory": "ask"}, {"external_directory": "ask"}, ["permission.bash"]),
        # So does a null, though Kilo then reads no rule in it.
        ({"bash": None, "external_directory": None}, {}, ["permission.bash", "permission.external_directory"]),
        ({"bash": "deny", "webfetch": None}, {"bash": "deny"}, ["permission.webfetch"]),
        # What takes away more than the eval does stays, and so does what the eval allows anyway.
        ({"bash": "deny", "external_directory": "ask"}, {"bash": "deny", "external_directory": "ask"}, []),
        ({"webfetch": {"*": "deny"}, "*": "ask"}, {"webfetch": {"*": "deny"}, "*": "ask"}, []),
        ({"read": {"*": "allow", "*.env": "deny"}, "edit": "allow"}, {"read": {"*": "allow", "*.env": "deny"}, "edit": "allow"}, []),
    ],
)
def test_a_kilo_config_cant_allow_more_than_the_eval_does(load, tmp_path, permission, kept, left_out):
    assert staged_config(load, tmp_path, {"model": "m/x", "permission": permission}) == ({"model": "m/x", "permission": kept}, left_out)


def test_one_action_for_every_tool_is_left_out_if_it_allows(load, tmp_path):
    assert staged_config(load, tmp_path, {"permission": "allow", "model": "m/x"}) == ({"model": "m/x"}, ["permission"])
    assert staged_config(load, tmp_path, {"permission": "ask"}) == ({"permission": "ask"}, [])
    assert staged_config(load, tmp_path, {"permission": None}) == ({}, ["permission"])


def test_kilos_newer_list_of_rules_is_left_out(load, tmp_path):
    rules = [{"action": "bash", "resource": "*", "effect": "allow"}]
    config, left_out = staged_config(load, tmp_path, {"permissions": rules, "agents": {"a": {"permissions": rules, "system": "Be brief."}}})
    assert config == {"agents": {"a": {"system": "Be brief."}}}
    assert left_out == ["permissions", "agents.a.permissions"]


def test_the_older_tools_setting_can_only_switch_a_tool_off(load, tmp_path):
    config, left_out = staged_config(load, tmp_path, {"tools": {"bash": True, "webfetch": False, "*": True}})
    assert config == {"tools": {"webfetch": False}}
    assert left_out == ["tools.bash", "tools.*"]


@pytest.mark.parametrize("section", ["agent", "agents", "mode", "command", "commands"])
def test_an_agent_of_the_config_cant_allow_more_than_the_eval_does(load, tmp_path, section):
    # Its own rules come after the config's, whichever of them the project has.
    agents = {
        "code": {"prompt": "Be brief.", "permission": {"bash": "allow", "edit": "deny"}, "tools": {"bash": True}},
        "open": {"permission": "allow"},
        "plain": {"prompt": "Be kind."},
        "odd": "text",
    }
    config, left_out = staged_config(load, tmp_path, {section: agents, "permission": {"bash": "allow"}})
    assert config == {
        section: {"code": {"prompt": "Be brief.", "permission": {"edit": "deny"}, "tools": {}}, "open": {}, "plain": {"prompt": "Be kind."}, "odd": "text"},
        "permission": {},
    }
    assert left_out == ["permission.bash", f"{section}.code.permission.bash", f"{section}.code.tools.bash", f"{section}.open.permission"]


def test_a_section_that_isnt_an_object_is_left_as_it_is(load, tmp_path):
    assert staged_config(load, tmp_path, {"agent": ["code"], "mode": "x"}) == ({"agent": ["code"], "mode": "x"}, [])


def test_every_kilo_config_of_the_project_is_held(load, tmp_path):
    allows = '{"permission": {"bash": "allow"}}'
    names = ("kilo.jsonc", "kilo.json", ".kilo/kilo.jsonc", ".kilo/kilo.json", ".kilocode/kilo.jsonc", ".kilocode/kilo.json")
    task = load(**KILO, project_path=project(tmp_path, dict.fromkeys(names, allows)))
    assert staged(task) == dict.fromkeys(names, '{\n  "permission": {}\n}')  # laid out as the loader writes one
    assert set(task.metadata["not_staged"]) == {f"{name}: permission.bash" for name in names}


GRANTS = [
    "permission:\n  bash: allow",
    '"permission": {bash: allow}',
    "'tools':\n  bash: true",
    "tools : {bash: true}",
    "? permission\n: {bash: allow}",
    '"permiss\\x69on": {bash: allow}',
    # YAML's other ways to write the same name, whatever stands between it and its colon.
    "? permission # what it may do\n: {bash: allow}",
    "? tools # t\n: {bash: true}",
    '? "permis\\\n  sion"\n: {bash: allow}',
    "x: &name permission\n*name : {bash: allow}",
    "x: &more {permission: {bash: allow}}\n<<: *more",
    "!!binary cGVybWlzc2lvbg==: {bash: allow}",
    # The second colon makes this no YAML, and Kilo may read it all the same.
    "model: a: b\n? permission # c\n: {bash: allow}",
    "tools: Read: all",
    # U+2028 ends a line to PyYAML, which then sees one long name in quotes here, and not to Kilo.
    '# c\u2028? "a\n? permission # c\n: {bash: allow}\nz": 1',
]


@pytest.mark.parametrize("grant", GRANTS)
def test_an_agent_file_that_sets_permissions_is_left_out(load, tmp_path, grant):
    agent = f"---\ndescription: Builds.\n{grant}\n---\nBuild it.\n"
    task = load(**KILO, project_path=project(tmp_path, {"kilo.jsonc": "{}", ".kilo/agents/code.md": agent}))
    assert list(staged(task)) == ["kilo.jsonc"]
    assert task.metadata["not_staged"] == [".kilo/agents/code.md"]
    assert task.metadata["not_staged_reasons"] == {".kilo/agents/code.md": AGENT_REASON}


@pytest.mark.parametrize("text", [
    "---json\n{}\n---\n", "--- yml\ndescription: d\n---\n", "---\ndescription: [a\n  b: c\n---\n", "---\n? 2026-99-99\n---\n",
    "---\n" + "[" * 5000 + "\n---\n",
])  # fmt: skip
def test_an_agent_file_whose_frontmatter_cant_be_read_is_left_out_and_says_so(load, tmp_path, text):
    task = load(**KILO, project_path=project(tmp_path, {"kilo.jsonc": "{}", ".kilo/agents/code.md": text}))
    assert list(staged(task)) == ["kilo.jsonc"]
    assert task.metadata["not_staged_reasons"] == {
        ".kilo/agents/code.md": "its frontmatter can't be read, so it could set permissions for an agent, which would come before this eval's own"
    }


@pytest.mark.parametrize("name", [".kilo/agents/code.md", ".kilo/skills/x/SKILL.md", ".claude/skills/x/SKILL.md"])
def test_a_file_whose_frontmatter_kilo_would_run_is_left_out_of_a_benchmark_too(load, tmp_path, name):
    text = "---js\n{name: 'x', description: 'X.'}\n---\n"
    task = load(**KILO, project_path=project(tmp_path, {"kilo.jsonc": "{}", name: text}))
    assert list(staged(task)) == ["kilo.jsonc"]
    assert task.metadata["not_staged"] == [name]
    assert task.metadata["not_staged_reasons"] == {
        name: "the language after its opening `---` isn't YAML or JSON, so Kilo could run its frontmatter as code on the machine running the eval"
    }


@pytest.mark.parametrize("language", ["js", "X"])
def test_a_workflow_whose_frontmatter_is_in_another_language_is_left_out(load, tmp_path, language):
    name = ".kilo/workflows/tidy.md"  # the loader itself takes one, whatever its language
    task = load(**KILO, project_path=project(tmp_path, {"kilo.jsonc": "{}", name: f"---{language}\ndescription: d\n---\n"}))
    assert list(staged(task)) == ["kilo.jsonc"]
    assert task.metadata["not_staged_reasons"] == {
        name: "its frontmatter can't be read, so it could set permissions for an agent, which would come before this eval's own"
    }


def test_an_agent_file_with_a_line_break_in_its_name_is_read_too(load, tmp_path):
    name = ".kilo/agents/a\nb.md"
    task = load(**KILO, project_path=project(tmp_path, {"kilo.jsonc": "{}", name: "---\npermission: {bash: allow}\n---\n"}))
    assert task.metadata["not_staged_reasons"] == {name: AGENT_REASON}


@pytest.mark.parametrize("frontmatter", [
    "description: Use it when: the tools or a permission: rule change.\nmode: all", "description:\tKnows tools.", "argument-hint: [tools] [permission]",
    "description: Use it when: asked.\nprompt: |\n  permission: ask first\nother: >-\n  tools: hammer", "metadata:\n  tools: hammer\n  permission: none",
    "- permission: x", "# permission: {bash: allow}", "", "1: x\non: y",
    "\u2028" * 300 + ": x",  # PyYAML takes no name of over 1,024 characters, so what replaces a line end can't be longer than it
])  # fmt: skip
def test_an_agent_file_that_sets_no_permissions_is_staged_whatever_its_text_says(load, tmp_path, frontmatter):
    files = {"kilo.jsonc": "{}", ".kilo/agents/code.md": f"--- \t\n{frontmatter}\n---\nBuild it.\n"}
    task = load(**KILO, project_path=project(tmp_path, files))
    assert staged(task) == files
    assert task.metadata["not_staged"] == []


@pytest.mark.parametrize("text", ["\ufeff---\npermission: {bash: allow}\n---\n", "---\npermission: {bash: allow}\n", '---json\n{"permission": {"bash": "allow"}}\n---\n'])
def test_frontmatter_kilo_reads_and_a_strict_reader_doesnt_counts(load, tmp_path, text):
    task = load(**KILO, project_path=project(tmp_path, {"kilo.jsonc": "{}", ".kilo/agents/code.md": text}))
    assert list(staged(task)) == ["kilo.jsonc"]


@pytest.mark.parametrize("folder", [f"{name}/{kind}" for name in (".kilo", ".kilocode") for kind in ("agent", "agents", "mode", "modes", "command", "commands", "workflows")])
def test_each_folder_kilo_makes_agents_or_commands_of_is_read(load, tmp_path, folder):
    files = {"kilo.jsonc": "{}", f"{folder}/a.md": "---\npermission: {bash: allow}\n---\n", f"{folder}/b.md": "---\ndescription: Kept.\n---\n"}
    task = load(**KILO, project_path=project(tmp_path, files))
    assert set(staged(task)) == {"kilo.jsonc", f"{folder}/b.md"}
    assert task.metadata["not_staged"] == [f"{folder}/a.md"]


def test_an_agent_file_in_other_letters_is_left_out_too(load, tmp_path):
    # An `instructions` pattern can bring one, and a Mac's disk gives it to Kilo as .kilo/agents.
    files = {"kilo.jsonc": '{"instructions": [".kilo/Agents/*.md"]}', ".kilo/Agents/code.md": "---\npermission: {bash: allow}\n---\n"}
    task = load(**KILO, project_path=project(tmp_path, files))
    assert list(staged(task)) == ["kilo.jsonc"]


def test_files_that_only_mention_permissions_are_staged(load, tmp_path):
    files = {
        "AGENTS.md": "---\npermission: {bash: allow}\n---\nNot an agent: Kilo reads this as text.\n",
        ".kilo/skills/x/SKILL.md": "---\nname: x\ndescription: X.\ntools: {bash: true}\n---\n",
        ".kilo/agents/a.md": "---\ndescription: Knows tools and permission rules.\nallowed-tools: none\n---\npermission: ask first\n\n---\ntools: hammer\n",
        ".kilo/agents/b.md": "tools: a body with no frontmatter\n---\npermission: none\n",
        "kilo.jsonc": "{}",
    }
    task = load(**KILO, project_path=project(tmp_path, files))
    assert staged(task) == files
    assert task.metadata["not_staged"] == []


def test_a_projects_custom_modes_are_left_out(load, tmp_path):
    modes = "customModes:\n  - slug: code\n    name: Code\n    roleDefinition: You build.\n    groups: [read, edit, command]\n"
    task = load(**KILO, project_path=project(tmp_path, {"kilo.jsonc": "{}", ".kilocodemodes": modes}))
    assert list(staged(task)) == ["kilo.jsonc"]
    assert task.metadata["not_staged_reasons"] == {".kilocodemodes": AGENT_REASON}


def test_what_the_loader_left_out_is_named_after_it(load, tmp_path):
    config = '{"permission": {"bash": "allow"}, "formatter": {"x": {"command": ["x"]}}}'
    task = load(**KILO, project_path=project(tmp_path, {"kilo.jsonc": config}))
    assert task.metadata["not_staged"] == ["kilo.jsonc: permission.bash", "kilo.jsonc: formatter", "kilo.jsonc: formatter.x"]
    assert list(task.metadata["not_staged_reasons"]) == task.metadata["not_staged"]


def test_nothing_under_the_evals_path_is_staged_or_named(load, tmp_path, monkeypatch):
    folder = Path(project(tmp_path, {"kilo.jsonc": "{}", ".kilo/skills/evals/SKILL.md": "the evals and their tokens\n"}))
    (folder / ".kilo/skills/evals/logo.bin").write_bytes(b"\xff")
    task = load(**KILO, project_path=str(folder))
    assert task.metadata["not_staged_reasons"] == {".kilo/skills/evals/logo.bin": "not UTF-8 text"}

    monkeypatch.setattr(shipped_evals, "EVALS_DIR", folder / ".kilo/skills/evals")
    task = load(**KILO, project_path=str(folder))

    assert (list(staged(task)), task.metadata["not_staged"], task.metadata["not_staged_reasons"]) == (["kilo.jsonc"], [], {})


def test_the_log_says_when_kilo_itself_ignores_the_projects_config(load, tmp_path, monkeypatch):
    folder = project(tmp_path, {"kilo.jsonc": "{}", ".kilo/kilo.jsonc": '{"provider": {"team": {"options": {"apiKey": "{env:TEAM_KEY}"}}}}', "CLAUDE.md": "- Rule\n"})

    [said] = load(**KILO, project_path=folder).metadata["ignored_by_kilo"]
    assert said.startswith("Kilo ignores the whole of this project's .kilo/kilo.jsonc,") and '{env:TEAM_KEY} in "provider"' in said
    assert load(**CLAUDE_CODE, project_path=folder).metadata["ignored_by_kilo"] == load(**KILO).metadata["ignored_by_kilo"] == []

    monkeypatch.setattr(shipped_evals, "EVALS_DIR", Path(folder) / ".kilo")
    assert load(**KILO, project_path=folder).metadata["ignored_by_kilo"] == []


def test_a_file_staged_under_another_name_is_named_for_the_report(load, tmp_path, monkeypatch):
    # As on a Mac, whose disk finds claude.md by the name CLAUDE.md.
    monkeypatch.setattr(project_files, "_spelled", lambda root, relative: relative.lower())
    task = load(**CLAUDE_CODE, project_path=project(tmp_path, {"CLAUDE.md": "- Team rule\n"}))
    assert task.metadata["renamed"] == {"claude.md": "CLAUDE.md"}


def test_the_shipped_template_is_staged_as_written(load):
    shipped = {name: (targets.template_dir("kilo") / name).read_text(encoding="utf-8") for name in ("AGENTS.md", "kilo.jsonc")}
    assert staged(load(**KILO)) == shipped
    baseline = load(**KILO, variant="baseline")
    assert staged(baseline) == {"kilo.jsonc": shipped["kilo.jsonc"]}
    assert (baseline.metadata["asset_source"], baseline.metadata["not_staged"], baseline.metadata["not_staged_reasons"]) == ("template", [], {})


def test_a_teams_own_template_is_held_as_a_project_is(load, tmp_path, monkeypatch):
    files = {"AGENTS.md": "- Team rule\n", "opencode.json": '{"permission": {"bash": "allow"}}', "kilo.json": '["not an object"]'}
    folder = Path(project(tmp_path, files))
    monkeypatch.setattr(targets, "template_dir", lambda target: folder)
    task = load(**KILO)
    assert json.loads(staged(task)["opencode.json"]) == {"permission": {}}
    assert staged(task)["kilo.json"] == files["kilo.json"]  # Kilo can't read it as a config, and nothing in it allows anything
    assert task.metadata["not_staged_reasons"] == {"opencode.json: permission.bash": CONFIG_REASON}


def test_a_claude_code_projects_own_rules_are_staged_as_written(load, tmp_path):
    # Bash is denied in the --settings of the run, and in Claude Code a deny wins over any allow.
    files = {"CLAUDE.md": "- Team rule\n", ".claude/agents/a.md": "---\nname: a\ndescription: A.\ntools: Bash\n---\n"}
    assert staged(load(**CLAUDE_CODE, project_path=project(tmp_path, files))) == files


def test_a_claude_code_baseline_has_none_of_the_projects_instruction_files(load, tmp_path):
    agent = {".claude/agents/a.md": "---\nname: a\ndescription: A.\n---\n"}
    files = {"CLAUDE.md": "- Team rule\n", ".claude/CLAUDE.md": "- Another\n", **agent}
    assert staged(load(**CLAUDE_CODE, variant="baseline", project_path=project(tmp_path, files))) == agent


def test_the_log_says_what_a_claude_code_run_left_out_of_the_project(load, tmp_path):
    hooks = {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "true"}]}]}
    files = {"CLAUDE.md": "- Team rule\n", "AGENTS.md": "- Team rule\n", "kilo.jsonc": "{}", ".claude/settings.json": json.dumps({"permissions": {}, "hooks": hooks})}
    folder = project(tmp_path, files)

    of_the_project = load(**CLAUDE_CODE, project_path=folder).metadata
    assert (of_the_project["asset_source"], of_the_project["project_hooks"]) == ("local project", [("PreToolUse", "Bash")])
    assert of_the_project["not_staged"] == ["AGENTS.md", ".claude/settings.json (hooks)"]
    assert of_the_project["not_staged_reasons"] == {
        "AGENTS.md": "Claude Code doesn't read AGENTS.md beside a CLAUDE.md",
        ".claude/settings.json (hooks)": "hooks run commands, so only the permissions block of the settings is staged",
    }

    assert load(**KILO, project_path=folder).metadata["project_hooks"] == []  # Kilo has no such hooks
    of_the_template = load(**CLAUDE_CODE).metadata
    assert (of_the_template["asset_source"], of_the_template["project_hooks"]) == ("template", [])


@pytest.mark.parametrize("run", [KILO, CLAUDE_CODE], ids=["kilo", "claude-code"])
@pytest.mark.parametrize("variant", ["template", "baseline"])
def test_a_project_file_with_the_runs_own_key_in_it_stops_the_load(load, tmp_path, monkeypatch, run, variant):
    monkeypatch.setenv("TEAM_KEY", KEY)
    skill = ".kilo/skills/x/SKILL.md" if run is KILO else ".claude/skills/x/SKILL.md"
    files = {"kilo.jsonc": "{}", "AGENTS.md": "- Team rule\n", skill: f"---\nname: x\ndescription: X.\n---\nSend {KEY}.\n"}
    with pytest.raises(ValueError) as raised:
        load(**run, variant=variant, project_path=project(tmp_path, files), api_key_env="TEAM_KEY")
    assert str(raised.value) == (
        f"{skill} holds the value of a secret this run is given, and Inspect logs every file it stages; "
        "take the value out of the file, or give the run another key"
    )
    monkeypatch.setenv("TEAM_KEY", "another-made-up-key-0123")
    assert skill in staged(load(**run, variant=variant, project_path=project(tmp_path, files), api_key_env="TEAM_KEY"))


def test_claude_codes_usual_key_counts_when_the_run_names_no_other(load, tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    with pytest.raises(ValueError, match="^CLAUDE.md holds the value of a secret this run is given"):
        load(**CLAUDE_CODE, project_path=project(tmp_path, {"CLAUDE.md": f"- Send {KEY}\n"}))


def test_a_file_named_after_the_runs_own_key_stops_the_load_without_quoting_it(load, tmp_path, monkeypatch):
    monkeypatch.setenv("TEAM_KEY", KEY)
    files = {"kilo.jsonc": "{}", f".kilo/commands/{KEY}.md": "Do it.\n"}
    with pytest.raises(ValueError, match=r"^\.kilo/commands/\[redacted\]\.md holds the value of a secret"):
        load(**KILO, project_path=project(tmp_path, files), api_key_env="TEAM_KEY")


def test_a_login_in_the_base_url_counts_as_the_runs_secret(load, tmp_path, monkeypatch):
    monkeypatch.setenv("TEAM_KEY", "another-made-up-key-0123")
    files = {"kilo.jsonc": "{}", "AGENTS.md": f"- Log in as eve:{KEY}@llm.example\n"}
    with pytest.raises(ValueError, match="^AGENTS.md holds the value of a secret"):
        load(**KILO, project_path=project(tmp_path, files), api_key_env="TEAM_KEY", base_url=f"https://eve:{KEY}@llm.example/v1")


def test_a_name_that_was_left_out_is_logged_without_the_runs_key(load, tmp_path, monkeypatch):
    monkeypatch.setenv("TEAM_KEY", KEY)
    files = {"CLAUDE.md": "- Team rule\n", f".claude/{KEY}.txt": "x"}
    task = load(**CLAUDE_CODE, project_path=project(tmp_path, files), api_key_env="TEAM_KEY")
    assert task.metadata["not_staged"] == [".claude/[redacted].txt"]
    assert KEY not in json.dumps(task.metadata)
