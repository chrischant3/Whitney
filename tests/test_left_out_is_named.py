"""What a loader leaves out for safety is named, so a run that missed some of the team's instructions says so.

Nothing is staged through a symlink, and no .env file is. The report's "Not
Staged" table names each, with the reason.
"""

import errno
import json
import os
from pathlib import Path

import pytest

from whitney.project_files import files_not_staged, files_not_staged_reasons, ignored_by_kilo, load_project_files_for

LINK = "a symlink or outside the project"
ENV_FILE = "a .env file, which is never staged"
UNSET = "left out of the staged config: a run isn't given the variable it names, so Kilo would read it as a wider rule"


@pytest.fixture
def project(tmp_path) -> Path:
    """A project for both harnesses, with a file and a folder of the team's beside it to link to."""
    put(tmp_path / "shared", "rules.md", "config.jsonc", "skills/deploy/SKILL.md", "rules/one.md", "kilo/skills/deploy/SKILL.md")
    put(tmp_path / "project", "CLAUDE.md")
    (tmp_path / "project" / "kilo.jsonc").write_text("{}")
    return tmp_path / "project"


def put(root: Path, *names: str) -> None:
    for name in names:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("made up\n")


def link(project: Path, name: str, target: str) -> None:
    (project / name).parent.mkdir(parents=True, exist_ok=True)
    (project / name).symlink_to(project.parent / "shared" / target)


@pytest.mark.parametrize("name, target", [
    ("AGENTS.md", "rules.md"), ("CONTEXT.md", "rules.md"), (".kilocoderules", "rules.md"), (".kilocodemodes", "rules.md"), (".kilo/kilo.jsonc", "config.jsonc"),
    (".kilo/skills", "skills"), (".agents/skills", "skills"), (".claude/skills", "skills"), (".kilo/rules", "rules"), (".kilocode/workflows", "rules"),
    (".kilo/skills/deploy", "skills/deploy"), (".kilo/agents/helper.md", "rules.md"), (".kilo/skills/deploy/SKILL.md", "rules.md"),
    (".kilo/rules/one.md", "rules.md"), (".kilocode/workflows/ship.md", "rules.md"), (".kilo/rules/gone.md", "nowhere.md"), ("AGENTS.md", "nowhere.md"),
    (".kilo", "kilo"), (".claude", "kilo"),
])  # fmt: skip
def test_a_link_the_kilo_loader_passes_by_is_named(project, name, target):
    link(project, name, target)

    assert load_project_files_for("kilo", project).keys() == {"CLAUDE.md", "kilo.jsonc"}
    assert files_not_staged_reasons("kilo", project) == {name: LINK}


@pytest.mark.parametrize("name, target", [
    ("notes.md", "rules.md"), (".kilo/notes.md", "rules.md"), (".kilo/rules/notes.txt", "rules.md"), (".kilo/skills/x/node_modules", "skills"), (".claude", "rules"),
    (".claude", "nowhere"),
])  # fmt: skip
def test_a_link_to_what_kilo_doesnt_read_is_not_named(project, name, target):
    link(project, name, target)

    assert files_not_staged("kilo", project) == []


def test_a_link_in_or_into_the_evals_is_not_named(project):
    evals = project / ".kilo" / "skills" / "evals"
    put(evals, "fixtures/repo/project/app.py")
    link(project, ".kilo/skills/evals/fixtures/linked.md", "rules.md")
    (project / ".agents").symlink_to(evals)
    (evals / "skills").mkdir()

    assert files_not_staged("kilo", project, evals_path=evals) == []
    assert files_not_staged_reasons("kilo", project) == {".kilo/skills/evals/fixtures/linked.md": LINK, ".agents": LINK}


def test_links_are_named_beside_the_other_files_left_out(project):
    put(project, ".kilo/skills/deploy/SKILL.md", ".kilo/skills/deploy/token.txt", ".kilo/skills/deploy/zebra.md")
    link(project, ".kilo/skills/deploy/linked.md", "rules.md")
    link(project, ".kilo/skills/other", "skills/deploy")

    assert {".kilo/skills/deploy/SKILL.md", ".kilo/skills/deploy/zebra.md"} <= load_project_files_for("kilo", project).keys()
    assert files_not_staged("kilo", project) == [".kilo/skills/deploy/linked.md", ".kilo/skills/deploy/token.txt", ".kilo/skills/other"]


@pytest.mark.parametrize("folder", [".claude/skills/deploy", ".claude/agents"])
def test_a_link_in_a_claude_code_skill_or_agent_folder_is_named(project, folder):
    put(project, f"{folder}/SKILL.md", f"{folder}/zebra.md")
    link(project, f"{folder}/linked.md", "rules.md")
    link(project, f"{folder}/linked", "skills")

    assert load_project_files_for("claude-code", project).keys() == {"CLAUDE.md", f"{folder}/SKILL.md", f"{folder}/zebra.md"}
    assert files_not_staged_reasons("claude-code", project) == {f"{folder}/linked.md": LINK, f"{folder}/linked": LINK}


@pytest.mark.parametrize("name", [".env", ".env.local", ".env~", "scripts/.env"])
@pytest.mark.parametrize("folder", [".kilo/skills/deploy", ".kilo/agents", ".claude/skills/deploy"])
def test_an_env_file_in_a_folder_the_kilo_loader_reads_is_named(project, folder, name):
    put(project, f"{folder}/{name}", f"{folder}/.env.example", f"{folder}/notes.md", ".env")

    assert load_project_files_for("kilo", project).keys() == {"CLAUDE.md", "kilo.jsonc", f"{folder}/.env.example", f"{folder}/notes.md"}
    assert files_not_staged_reasons("kilo", project) == {f"{folder}/{name}": ENV_FILE}


def staged_config(project: Path, config: dict) -> dict:
    (project / "kilo.jsonc").write_text(json.dumps(config))
    return json.loads(load_project_files_for("kilo", project)["kilo.jsonc"])


def test_an_allow_whose_variable_a_run_isnt_given_is_left_out_and_named(project, monkeypatch):
    """Kilo puts nothing in its place, so the rule would be "/**": every path on the machine."""
    monkeypatch.setenv("TEAM_SHARED", "/srv/shared")  # in the person's own shell, which a run doesn't get it from
    rules = {"*": "ask", "{env:HOME}/x/**": "allow", "docs/**": "allow"}
    config = {"permission": {"external_directory": {**rules, "{env:TEAM_SHARED}/**": "allow"}}}

    assert staged_config(project, config) == {"permission": {"external_directory": rules}}
    assert files_not_staged_reasons("kilo", project) == {"kilo.jsonc: permission.external_directory.{env:TEAM_SHARED}/**": UNSET}


def test_an_ask_or_a_deny_stays_whatever_its_variable(project):
    config = {"permission": {"{env:TEAM}_*": "ask", "edit": "allow", "external_directory": {"{env:TEAM_SHARED}/**": "deny", "{env:TEAM_DOCS}/**": "ask"}}}

    assert staged_config(project, config) == config
    assert files_not_staged("kilo", project) == []


@pytest.mark.parametrize("section", ["agent", "mode", "command"])
def test_such_an_allow_is_left_out_of_an_agents_own_rules_too(project, section):
    others = {"b": {"permission": "allow"}, "c": "text"}
    rules = {"{env:TEAM}_*": "allow", "bash": {"{env:TEAM}/x": "allow", "ls": "allow"}}

    assert staged_config(project, {section: {"a": {"permission": rules}, **others}, "permission": "ask"}) == {
        section: {"a": {"permission": {"bash": {"ls": "allow"}}}, **others}, "permission": "ask"
    }  # fmt: skip
    assert files_not_staged("kilo", project) == [f"kilo.jsonc: {section}.a.permission.bash.{{env:TEAM}}/x", f"kilo.jsonc: {section}.a.permission.{{env:TEAM}}_*"]


@pytest.mark.parametrize("tool, pattern", [
    ("{env:TEAM}*", "*"), ("bash", "{env:HOME}/{env:TEAM}*"),
    ("bash", "{env:HOME-X}/*"), ("bash", "{env: HOME}/*"),  # to Kilo the name is all there is up to the }
])  # fmt: skip
def test_one_variable_a_run_isnt_given_is_enough(project, tool, pattern):
    assert staged_config(project, {"permission": {tool: {pattern: "allow", "ls": "ask"}}}) == {"permission": {tool: {"ls": "ask"}}}
    assert files_not_staged("kilo", project) == [f"kilo.jsonc: permission.{tool}.{pattern}"]


def test_a_variable_a_run_is_given_only_if_it_is_set_counts_when_it_is(project, monkeypatch):
    config = {"permission": {"external_directory": {"{env:LC_ALL}/**": "allow", "{env:PYENV_ROOT}/**": "allow"}}}
    monkeypatch.setenv("LC_ALL", "C")
    monkeypatch.setenv("PYENV_ROOT", "/opt/pyenv")
    assert staged_config(project, config) == config

    monkeypatch.setenv("LC_ALL", "")
    assert staged_config(project, config) == {"permission": {"external_directory": {"{env:PYENV_ROOT}/**": "allow"}}}


SECRET = "its name looks like a key's or a login's, and a staged file is copied into the run's log"
SETTINGS = "Kilo reads it as settings or code, which can run a command on the machine running the eval"
NAMED = "the Kilo config names it, but "
LINKED = NAMED + "it is a symlink, or inside a symlinked folder, and nothing is staged through a link"
GONE = NAMED + "the project has no such file"
FOR_ITS_FILE = "left out of the staged config: it names a file that isn't staged, for which Kilo would ignore the whole config"
PROMPT = "kilo.jsonc: agent.build.prompt"


def with_prompt(project: Path, reference: str, config: str = "kilo.jsonc") -> dict[str, str]:
    (project / config).parent.mkdir(exist_ok=True)
    (project / config).write_text(json.dumps({"agent": {"build": {"prompt": f"Be brief. {{file:{reference}}}"}}}))
    return load_project_files_for("kilo", project)


@pytest.mark.parametrize("config, reference, name", [
    ("kilo.jsonc", "./prompts/build.txt", "prompts/build.txt"), ("kilo.jsonc", "docs/../src/app.py", "src/app.py"),
    (".kilo/kilo.jsonc", "../prompts/build.txt", "prompts/build.txt"), (".kilo/kilo.jsonc", "prompts/build.txt", ".kilo/prompts/build.txt"),
    ("kilo.jsonc", "./secrets.md", "secrets.md"), ("kilo.jsonc", "prompts/\u00fcber \U0001f600.md", "prompts/\u00fcber \U0001f600.md"),
    ("kilo.jsonc", " x.md ", " x.md "), ("kilo.jsonc", "a\\b.md", "a\\\\b.md"),  # Kilo looks for each as it stands in a config's JSON
])  # fmt: skip
def test_a_prompt_file_the_config_names_is_staged(project, config, reference, name):
    put(project, name, "prompts/other.txt")

    staged = with_prompt(project, reference, config)

    assert staged[name] == "made up\n"
    assert staged.keys() == {"CLAUDE.md", "kilo.jsonc", config, name}
    assert json.loads(staged[config])["agent"]["build"] == {"prompt": f"Be brief. {{file:{reference}}}"}
    assert files_not_staged("kilo", project) == []


def test_a_file_named_in_a_permission_pattern_is_staged_too(project):
    put(project, "root.txt")
    staged_config(project, {"permission": {"external_directory": {"{file:./root.txt}/**": "deny"}}})

    assert load_project_files_for("kilo", project)["root.txt"] == "made up\n"


@pytest.mark.parametrize("name, reason", [
    ("prompts/credentials.json", SECRET), (".kilo/mcp.json", SETTINGS), (".kilo/plugin/x.js", SETTINGS), ("opencode.json", SETTINGS),
    (".git/config", NAMED + "it is inside .git/, which is never staged"), ("a/Node_Modules/x.md", NAMED + "it is inside Node_Modules/, which is never staged"),
    ("prompts/.env", NAMED + ".env files are never staged, except .env.example, .env.sample and .env.template"),
    ("evals/x.md", NAMED + "it is under the evals path, whose files are never staged"),
])  # fmt: skip
def test_a_file_the_config_names_that_cant_be_staged_is_named(project, name, reason):
    put(project, name)
    with_prompt(project, f"./{name}")

    staged = load_project_files_for("kilo", project, evals_path=project / "evals")
    assert staged.keys() == {"CLAUDE.md", "kilo.jsonc"}
    assert json.loads(staged["kilo.jsonc"]) == {"agent": {"build": {}}}
    assert files_not_staged_reasons("kilo", project, evals_path=project / "evals") == {name: reason, PROMPT: FOR_ITS_FILE}


def test_a_file_the_config_names_that_isnt_text_or_is_a_link_is_named(project):
    (project / "logo.png").write_bytes(b"\x89PNG\xff")
    (project / "linked.md").symlink_to("CLAUDE.md")

    for name, reason in {"logo.png": "not UTF-8 text", "linked.md": LINKED}.items():
        staged = with_prompt(project, name)
        assert staged.keys() == {"CLAUDE.md", "kilo.jsonc"}
        assert json.loads(staged["kilo.jsonc"]) == {"agent": {"build": {}}}
        assert files_not_staged_reasons("kilo", project) == {name: reason, PROMPT: FOR_ITS_FILE}


def test_a_file_kilo_cant_read_in_the_project_either_is_named_and_the_config_stays_as_it_is(project):
    """Kilo ignores the config for it, in a run as in the project, so the run shows what the team has."""
    put(project, "x.md")
    link(project, "prompts/linked.md", "rules.md")
    link(project, "team", "rules")

    for name, reason in {
        "prompts/gone.md": GONE, "x" * 300: GONE, " x.md ": GONE, "prompts": NAMED + "it is a folder, not a file",
        "prompts/linked.md": LINKED, "team/one.md": LINKED,
    }.items():  # fmt: skip
        staged = with_prompt(project, name)
        assert staged.keys() == {"CLAUDE.md", "kilo.jsonc"}
        assert json.loads(staged["kilo.jsonc"]) == {"agent": {"build": {"prompt": f"Be brief. {{file:{name}}}"}}}
        assert files_not_staged_reasons("kilo", project) == {name: reason}


def test_a_name_with_a_character_that_json_escapes_is_given_as_kilo_looks_for_it(project):
    with_prompt(project, "a\\\x00\n\x1f \ud800-\udfff.md")
    assert files_not_staged_reasons("kilo", project) == {r"a\\\u0000\n\u001f \ud800-\udfff.md": GONE}

    with_prompt(project, "!\x7f\u00fc\u2028\ud7ff\ue000\U0001f600.md")
    assert files_not_staged_reasons("kilo", project) == {"!\x7f\u00fc\u2028\ud7ff\ue000\U0001f600.md": GONE}


def test_a_config_keeps_its_rules_when_a_file_it_names_is_left_out(project):
    put(project, "credentials.json", "style.md", "x.md")
    (project / "SKILL.md").write_text("---js\n")  # copied at first, then left out for its frontmatter
    login, style, folder = "{file:./credentials.json}", "{file:./style.md}", ".kilo/kilo.json"
    config = {
        "username": login, "permission": {"bash": "deny", "edit": {"*": "deny"}},  # a permission rule naming the file is its own test, below (stops the run)
        "command": {"tidy": {"template": f"Tidy {login}", "description": "Tidies"}}, "watcher": {"ignore": ["docs/**", login]},
        "agent": {"a": {"prompt": f"{style} {login}", "description": style, "options": {"stop": [["{file:x.md}"]]}}, "b": {"prompt": "{file:gone.md}", "description": "{file:SKILL.md}"}},
    }  # fmt: skip
    (project / ".kilo").mkdir()
    (project / folder).write_text(json.dumps({"model": "a/b", "agent": {"c": {"prompt": "{file:../credentials.json}"}}}))

    assert staged_config(project, config) == {
        "permission": {"bash": "deny", "edit": {"*": "deny"}}, "command": {"tidy": {"description": "Tidies"}}, "watcher": {},
        "agent": {"a": {"description": style, "options": {}}, "b": {"prompt": "{file:gone.md}"}},
    }  # fmt: skip
    staged = load_project_files_for("kilo", project)
    assert staged[folder] == '{\n  "model": "a/b",\n  "agent": {\n    "c": {}\n  }\n}'
    assert staged.keys() == {"CLAUDE.md", "kilo.jsonc", folder, "style.md"}
    left_out = [
        ".kilo/kilo.json: agent.c.prompt", "kilo.jsonc: agent.a.options.stop", "kilo.jsonc: agent.a.prompt", "kilo.jsonc: agent.b.description",
        "kilo.jsonc: command.tidy.template", "kilo.jsonc: username", "kilo.jsonc: watcher.ignore",
    ]  # fmt: skip
    reasons = files_not_staged_reasons("kilo", project)
    assert "isn't YAML or JSON" in reasons.pop("SKILL.md")
    assert reasons == dict.fromkeys(left_out, FOR_ITS_FILE) | {"credentials.json": SECRET, "gone.md": GONE, "x.md": OTHER_SETTING}


OTHER_SETTING = (
    "the Kilo config names it in a setting other than a prompt, template or description, so it can hold a key or a login, "
    "and a staged file is copied into the run's log"
)


@pytest.mark.parametrize("config, staged, setting", [
    ({"agent": {"build": {"options": {"apiKey": "{file:./keys/openai}"}}}}, {"agent": {"build": {"options": {}}}}, "agent.build.options.apiKey"),
    ({"experimental": {"speech_to_text_api_key": "{file:keys/openai}"}}, {"experimental": {}}, "experimental.speech_to_text_api_key"),
    ({"agent": {"prompt": {"options": {"headers": {"Authorization": "Bearer {file:./keys/openai}"}}}}}, {"agent": {"prompt": {"options": {"headers": {}}}}},
     "agent.prompt.options.headers.Authorization"),
    ({"agent": {"build": {"options": {"stop": ["{file:./keys/openai}"]}}}}, {"agent": {"build": {"options": {}}}}, "agent.build.options.stop"),
    ({"username": "{file:./keys/openai}"}, {}, "username"),
])  # fmt: skip
def test_a_file_named_outside_a_prompt_isnt_copied_since_it_can_be_a_key(project, config, staged, setting):
    put(project, "keys/openai")

    assert staged_config(project, config) == staged
    assert load_project_files_for("kilo", project).keys() == {"CLAUDE.md", "kilo.jsonc"}
    assert files_not_staged_reasons("kilo", project) == {"keys/openai": OTHER_SETTING, f"kilo.jsonc: {setting}": FOR_ITS_FILE}


def test_a_file_named_in_a_prompt_too_is_copied(project):
    put(project, "style.md")
    named = "Follow {file:./style.md}"
    staged_config(project, {"command": {"tidy": {"template": named, "description": named}}, "agent": {"build": {"options": {"system": named}}}})

    assert load_project_files_for("kilo", project)["style.md"] == "made up\n"
    assert files_not_staged("kilo", project) == []


def test_a_file_named_in_a_prompt_and_then_in_another_setting_is_copied(project):
    put(project, "style.md")
    named = "Follow {file:./style.md}"
    staged_config(project, {"agent": {"build": {"prompt": named, "options": {"stop": [named]}}}})

    assert load_project_files_for("kilo", project)["style.md"] == "made up\n"
    assert files_not_staged("kilo", project) == []


def test_a_file_named_in_a_prompt_that_is_a_list_is_copied(project):
    put(project, "style.md")
    staged_config(project, {"agents": {"build": {"system": ["Be brief.", "Follow {file:./style.md}"]}}})

    assert load_project_files_for("kilo", project)["style.md"] == "made up\n"
    assert files_not_staged("kilo", project) == []


def test_a_pipe_or_a_file_that_cant_be_read_has_a_reason_of_its_own(project, monkeypatch):
    os.mkfifo(project / "pipe.md")
    put(project, "locked.md")
    read = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda path: no_permission(path) if path.name == "locked.md" else read(path))  # chmod doesn't stop root

    with_prompt(project, "pipe.md")
    assert files_not_staged_reasons("kilo", project) == {"pipe.md": NAMED + "it isn't a regular file"}
    with_prompt(project, "locked.md")
    assert files_not_staged_reasons("kilo", project) == {"locked.md": NAMED + "it can't be read: Permission denied", PROMPT: FOR_ITS_FILE}


def no_permission(path):
    raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(path))


def test_a_file_the_config_names_that_is_left_out_already_is_named_once(project):
    put(project, ".kilo/agents/token.txt")
    link(project, ".kilo/agents/linked.md", "rules.md")

    for name, setting in {".kilo/agents/token.txt": [PROMPT], ".kilo/agents/linked.md": []}.items():
        with_prompt(project, name)
        assert files_not_staged("kilo", project) == [".kilo/agents/linked.md", ".kilo/agents/token.txt", *setting]
        assert files_not_staged_reasons("kilo", project) == {".kilo/agents/linked.md": LINK, ".kilo/agents/token.txt": SECRET} | dict.fromkeys(setting, FOR_ITS_FILE)


def test_a_config_that_names_itself_is_staged_without_what_is_left_out_of_it(project):
    config = {"agent": {"build": {"prompt": "{file:./kilo.jsonc}"}}}

    assert staged_config(project, config | {"mcp": {"x": {"type": "local", "command": ["./x"]}}}) == config
    assert files_not_staged("kilo", project) == []


# --- A config that Kilo ignores as a whole, as `kilo debug config` showed on 7.8.27 and 7.10.0 (docs/load-order.md) ---

REMOTE = {"type": "remote", "url": "https://tools.example/mcp"}


def because_of(project: Path, config: dict, name: str = "kilo.jsonc") -> list[str]:
    """What has Kilo ignore the project's `name`, as its one warning gives it, or [] without a warning."""
    (project / name).parent.mkdir(exist_ok=True)
    (project / name).write_text(json.dumps(config))
    said = ignored_by_kilo("kilo", project)
    assert len(said) <= 1
    return said[0].split(" because of ")[1].split(" (seen on")[0].split(", ") if said else []


def test_the_warning_names_the_file_and_the_setting_and_says_what_to_change(project):
    config = {"permission": {"bash": "deny"}, "provider": {"team": {"options": {"apiKey": "{env:TEAM_KEY}"}}}}
    assert staged_config(project, config) == {"permission": {"bash": "deny"}}  # so the rule holds in a run

    assert ignored_by_kilo("kilo", project) == [
        "Kilo ignores the whole of this project's kilo.jsonc, its permission rules included, because of {env:TEAM_KEY} in \"provider\" "
        "(seen on four versions, from 7.8.27 to 7.11.3). So its rules aren't in force in the real project, whatever a run's results say. "
        "Correct that setting, or move it to your global Kilo config if it needs the {env:...} or {file:...}"
    ]
    assert ignored_by_kilo("claude-code", project) == []


@pytest.mark.parametrize("config, found", [
    ({"model": "{env:TEAM_MODEL}"}, ['{env:TEAM_MODEL} in "model"']), ({"agent": {"a": {"prompt": "Ask {env:TEAM LEAD} first"}}}, ['{env:TEAM LEAD} in "agent"']),
    ({"permission": {"external_directory": {"{env:HOME}/x/**": "ask"}}}, ['{env:HOME} in "permission"']), ({"instructions": [["{env:A}"]]}, ['{env:A} in "instructions"']),
    ({"provider": {"{env:A}": {}}}, ['{env:A} in "provider"']), ({"provider": {"a": "{env:A"}}, ['{env:A} in "provider"']),
    ({"mcp": {"a": {"type": "local", "command": ["x"], "environment": {"KEY": "{env:A}"}}}}, ['{env:A} in "mcp"']),
    ({"mcp": {"a": {**REMOTE, "oauth": {"clientSecret": "{env:A}"}}}}, ['{env:A} in "mcp"']), ({"mcp": {"headers": {"url": "{env:A}"}}}, ['{env:A} in "mcp"']),
    ({"mcp": {"a": "{env:A}", "b": REMOTE}}, ['{env:A} in "mcp"']), ({"mcp": "{env:A}"}, ['"mcp" (not an object)', '{env:A} in "mcp"']),
    ({"mcp": {"servers": {"headers": {"x": "{env:A}"}}}}, ['{env:A} in "mcp"']),  # a server named "headers" under the group, not a header on the group
    ({"provider": {"a": {"options": {"headers": {"X": "{env:A}"}}}}}, ['{env:A} in "provider"']),
    ({"provider": {"a": "{env:B}", "b": "{env:A}", "c": "{env:A}"}, "model": "{env:C}"}, ['{env:A} in "provider"', '{env:B} in "provider"', '{env:C} in "model"']),
    ({"provider": {"a": "{env:A\nB\ud800}"}}, ['{env:A B?} in "provider"']),  # half a character, which a log can't hold
])  # fmt: skip
def test_a_variable_has_kilo_ignore_the_config(project, config, found):
    assert because_of(project, config) == found


@pytest.mark.parametrize("config", [
    {"permission": {"bash": "deny"}}, {"agent": {"a": {"prompt": "{env:} {file:} {ENV:A} { env:A}"}}}, {"mcp": {"a": {**REMOTE, "headers": {"X": "Bearer {env:A}"}}}},
    {"mcp": {"a": {**REMOTE, "headers": {"{env:A}": "{file:/etc/key}"}}, "b": REMOTE}},
])  # fmt: skip
def test_kilo_keeps_a_config_without_one_or_with_one_in_a_servers_headers(project, config):
    assert because_of(project, config) == []


def test_a_variable_with_the_name_of_a_file_in_the_project_is_still_a_variable(project):
    put(project, "VERSION")

    assert because_of(project, {"model": "a/{env:VERSION}"}) == ['{env:VERSION} in "model"']


def test_an_mcp_server_of_the_wrong_type_stops_nothing(project):
    assert because_of(project, {"mcp": {"a": True}, "model": "{env:A}"}) == ['{env:A} in "model"']


@pytest.mark.parametrize("key", ["provider", "mcp", "reference", "references", "indexing", "server", "enterprise", "retention"])
def test_a_setting_that_is_left_out_and_isnt_an_object_has_kilo_ignore_the_config(project, key):
    for value in ("x", 1, None, ["x"]):
        assert staged_config(project, {"permission": {"bash": "deny"}, key: value}) == {"permission": {"bash": "deny"}}  # so the rule holds in a run
        assert because_of(project, {key: value}) == [f'"{key}" (not an object)']
    assert because_of(project, {key: {}}) == []


def test_a_variable_in_a_comment_does_no_harm(project):
    (project / "kilo.jsonc").write_text('{ // {env:A} {file:/etc/key}\n "model": "a/b" /* {env:A} */ }')

    assert ignored_by_kilo("kilo", project) == []


@pytest.mark.parametrize("name, path", [
    ("kilo.jsonc", "../shared/rules.md"), ("kilo.jsonc", "./gone.md"), ("kilo.jsonc", "docs"), ("kilo.jsonc", "linked.md"), ("kilo.jsonc", "team/one.md"),
    ("kilo.jsonc", "~/shared/rules.md"), ("kilo.jsonc", " docs/x.md "), ("kilo.jsonc", 'docs/a"b.md'), ("kilo.jsonc", "docs/a\0b"), (".kilo/kilo.json", "docs/x.md"), (".kilocode/kilo.jsonc", "../../shared/rules.md"),
])  # fmt: skip
def test_a_file_that_isnt_there_or_is_outside_has_kilo_ignore_the_config(project, monkeypatch, name, path):
    monkeypatch.setenv("HOME", str(project.parent))
    put(project, "docs/x.md", 'docs/a"b.md')
    link(project, "linked.md", "rules.md")
    link(project, "team", "rules")

    assert because_of(project, {"provider": {"a": f"{{file:{path}}}"}}, name) == [" ".join(f'{{file:{path}}} in "provider"'.split()).replace("\0", "?")]


@pytest.mark.parametrize("name, path", [
    ("kilo.jsonc", "docs/x.md"), ("kilo.jsonc", "./gone/../docs/x.md"), ("kilo.jsonc", "../project/docs/x.md"), ("kilo.jsonc", "~/project/docs/x.md"),
    ("kilo.jsonc", "team/../docs/x.md"), ("kilo.jsonc", "linked.md"), (".kilo/kilo.jsonc", "../docs/x.md"), (".kilo/kilo.jsonc", "y.md"),
    ("kilo.jsonc", "docs/\u00fc .md"), ("kilo.jsonc", 'docs/a"b.md'),
])  # fmt: skip
def test_kilo_keeps_a_config_that_names_a_file_in_the_project(project, monkeypatch, name, path):
    monkeypatch.setenv("HOME", str(project.parent))
    put(project, "docs/x.md", ".kilo/y.md", "docs/\u00fc .md", 'docs/a\\"b.md')
    link(project, "team", "rules")
    (project / "linked.md").symlink_to("docs/x.md")

    assert because_of(project, {"provider": {"a": f"{{file:{path}}}"}}, name) == []
    assert because_of(project, {"provider": {"a": f"{{file:{project}/docs/x.md}}"}}, name) == []


def test_in_a_folder_of_a_repository_kilo_takes_a_file_from_anywhere_in_it(project):
    config, outside = {"provider": {"a": "{file:../shared/rules.md}"}}, ['{file:../shared/rules.md} in "provider"']
    assert because_of(project, config) == outside

    (project.parent / ".git").mkdir()
    assert because_of(project, config) == []

    (project / ".git").write_text("gitdir: elsewhere\n")  # a repository of its own, as a submodule or a worktree has
    assert because_of(project, config) == outside


def test_each_config_a_run_stages_has_a_warning_of_its_own(project):
    for name in ("kilo.jsonc", ".kilo/kilo.json", ".kilocode/kilo.json", "opencode.json"):
        (project / name).parent.mkdir(exist_ok=True)
        (project / name).write_text('{"model": "{env:A}"}')
    (project.parent / "shared" / "config.jsonc").write_text('{"model": "{env:A}"}')
    link(project, ".kilo/kilo.jsonc", "config.jsonc")

    named = [said.split("'s ")[1].split(",")[0] for said in ignored_by_kilo("kilo", project)]
    assert named == ["kilo.jsonc", ".kilo/kilo.json", ".kilocode/kilo.json"]
    assert len(ignored_by_kilo("kilo", project, evals_path=project / ".kilo")) == 2


# --- B2: Kilo drops only the one MCP server whose header holds a reference, and keeps the rest ---

@pytest.mark.parametrize("config", [
    {"mcp": {"a": {**REMOTE, "url": "https://{env:X}.example", "headers": {"A": "Bearer {env:X}"}}}},
    {"mcp": {"a": {"type": "local", "command": ["/x"], "environment": {"K": "{env:X}"}, "headers": {"A": "{env:X}"}}}},
    {"mcp": {"servers": {"m": {**REMOTE, "url": "https://{env:X}.example", "headers": {"A": "{env:X}"}}}}},
    {"mcp": {"a": {**REMOTE, "headers": {"A": "{file:/etc/key}"}}, "b": REMOTE}},
])  # fmt: skip
def test_a_reference_in_a_header_drops_only_that_server_so_the_config_is_kept(project, config):
    assert because_of(project, config) == []


@pytest.mark.parametrize("headers, found", [
    ("Bearer {env:X}", ['{env:X} in "mcp"']), (["Bearer {env:X}"], ['{env:X} in "mcp"']),
    ({"A": {"b": "{env:X}"}}, ['{env:X} in "mcp"']), ({"A": "{env:Y"}, ['{env:Y} in "mcp"']),
])  # fmt: skip
def test_a_header_kilo_cant_read_leaves_the_reference_so_the_config_is_flagged(project, headers, found):
    # Kilo ignores the whole config for these header shapes; the reference is not swallowed, so Whitney still warns.
    assert because_of(project, {"mcp": {"a": {**REMOTE, "headers": headers}}}) == found


def test_a_bare_tilde_or_tilde_name_is_a_literal_path_only_tilde_slash_is_home(project, monkeypatch):
    from whitney.project_files import _where_kilo_looks

    home = os.path.expanduser("~")
    assert _where_kilo_looks("kilo.jsonc", "~/x") == f"{home}/x"
    assert _where_kilo_looks("kilo.jsonc", "~") == "~"
    assert _where_kilo_looks("kilo.jsonc", "~name/x") == "~name/x"


def test_kilo_reads_a_bare_tilde_file_in_the_project_so_the_config_is_kept(project, monkeypatch):
    monkeypatch.setenv("HOME", str(project.parent))
    (project / "~").write_text("rules")
    assert because_of(project, {"provider": {"a": "{file:~}"}}) == []


# --- A1: a setting shaped another tool's way has Kilo ignore the whole config, so Whitney warns ---

@pytest.mark.parametrize("config, found", [
    ({"mcp": {"github": {"command": "npx", "args": ["-y", "@x/server"]}}}, ['"mcp" (a server "github" Kilo can\'t read)']),
    ({"mcp": {"github": {"type": "stdio", "command": ["npx"]}}}, ['"mcp" (a server "github" Kilo can\'t read)']),
    ({"mcp": {"github": {"type": "local", "command": "npx -y x"}}}, ['"mcp" (a server "github" Kilo can\'t read)']),
    ({"mcp": {"docs": {"type": "http", "url": "https://x.example/mcp"}}}, ['"mcp" (a server "docs" Kilo can\'t read)']),
    ({"mcp": {"docs": {"type": "sse", "url": "https://x.example/mcp"}}}, ['"mcp" (a server "docs" Kilo can\'t read)']),
    ({"mcp": {"docs": {"url": "https://x.example/mcp"}}}, ['"mcp" (a server "docs" Kilo can\'t read)']),
    ({"plugin": "@x/plugin"}, ['"plugin" (not a list of strings)']),
    ({"plugin": [1]}, ['"plugin" (not a list of strings)']),
    ({"disabled_providers": "openai"}, ['"disabled_providers" (not an array)']),
    ({"enabled_providers": "openai"}, ['"enabled_providers" (not an array)']),
    ({"formatter": {"p": {"command": "prettier --write $FILE", "extensions": [".ts"]}}}, ['"formatter" (a command Kilo can\'t read)']),
    ({"lsp": {"p": {"command": "pyright", "extensions": [".py"]}}}, ['"lsp" (a command Kilo can\'t read)']),
    ({"provider": {"openai": {"models": ["gpt-5"]}}}, ['"provider" (the "openai" models are not an object)']),
    ({"mcp": {"servers": {"s1": {"type": "weird"}}}}, ['"mcp" (a server "s1" Kilo can\'t read)']),  # a server under the nested `servers` group
    ({"mcp": {"s1": {"enabled": True, "junk": 1}}}, ['"mcp" (a server "s1" Kilo can\'t read)']),  # `enabled` is a bool but there are other keys
])  # fmt: skip
def test_a_setting_of_another_tools_shape_has_kilo_ignore_the_config(project, config, found):
    assert because_of(project, config) == found


@pytest.mark.parametrize("config", [
    {"mcp": {"a": {"enabled": False}}}, {"mcp": {"a": REMOTE}}, {"mcp": {"a": {"type": "local", "command": ["npx", "-y", "x"]}}},
    {"plugin": ["@x/plugin"]}, {"disabled_providers": ["openai"]}, {"enabled_providers": []},
    {"formatter": {"p": {"command": ["prettier"], "extensions": [".ts"]}}}, {"provider": {"openai": {"models": {"gpt-5": {}}}}},
    {"formatter": {"p": {"extensions": [".ts"]}}}, {"provider": {"openai": {}}},
])  # fmt: skip
def test_a_setting_of_a_shape_kilo_reads_stops_nothing(project, config):
    assert because_of(project, config) == []


@pytest.mark.parametrize("config, found", [
    ({"mcp": {"a": {"url": "{env:X}"}}}, ['{env:X} in "mcp"']),  # a server with no type is a shape Kilo can't read
    ({"plugin": "{env:X}"}, ['{env:X} in "plugin"']),  # a string, not a list of strings
    ({"provider": {"openai": {"models": "{env:X}"}}}, ['{env:X} in "provider"']),  # the models are not an object
])  # fmt: skip
def test_a_shape_warning_is_not_added_when_the_same_setting_already_has_a_reason(project, config, found):
    # The setting is a shape Kilo can't read, but the reference is the one reason reported; the shape isn't piled on.
    assert because_of(project, config) == found


def test_a_shape_warning_still_lands_when_another_setting_holds_the_reference(project):
    # The reference is in "foo"; "plugin" has a shape problem of its own, so both reasons are reported.
    assert because_of(project, {"foo": "{env:A}", "plugin": 5}) == ['"plugin" (not a list of strings)', '{env:A} in "foo"']


# --- A2: opencode configs and .kilocodeignore are named as Not Staged, since a run doesn't take their rules ---

OPENCODE = "Kilo also takes permission rules from it, which a run doesn't have"


@pytest.mark.parametrize("name", ["opencode.json", "opencode.jsonc", ".kilo/opencode.json", ".kilocode/opencode.jsonc", ".kilocodeignore"])
def test_a_config_kilo_reads_but_a_run_doesnt_stage_is_named(project, name):
    (project / name).parent.mkdir(exist_ok=True)
    (project / name).write_text("secrets/\n")

    assert name in files_not_staged("kilo", project)
    assert files_not_staged_reasons("kilo", project)[name] == OPENCODE


def test_an_opencode_config_the_main_config_also_names_keeps_its_own_reason(project):
    (project / "opencode.json").write_text("{}")
    with_prompt(project, "./opencode.json")

    assert files_not_staged_reasons("kilo", project)["opencode.json"] == SETTINGS
    assert files_not_staged("kilo", project).count("opencode.json") == 1


def test_an_opencode_config_an_agent_file_also_names_in_its_text_is_left_out_once_with_its_own_reason(project):
    # The opencode config is named by the opencode loop; an agent file's {file:...} to the same path must not add a second entry.
    put(project, ".kilo/opencode.json", ".kilo/agents/helper.md")
    (project / ".kilo/opencode.json").write_text("{}")
    (project / ".kilo/agents/helper.md").write_text("Follow {file:../opencode.json}.")

    assert files_not_staged_reasons("kilo", project)[".kilo/opencode.json"] == OPENCODE
    assert files_not_staged("kilo", project).count(".kilo/opencode.json") == 1


def test_an_opencode_config_inside_the_evals_folder_is_not_named(project):
    (project / "opencode.json").write_text("{}")  # at the project root: named
    (project / ".kilo").mkdir()
    (project / ".kilo" / "opencode.json").write_text("{}")  # a run's own config inside the evals folder, not the project's

    named = files_not_staged("kilo", project, evals_path=project / ".kilo")
    assert "opencode.json" in named and ".kilo/opencode.json" not in named


# --- A3: a {file:path} in the text of an agent/command/mode/skill file is named when the run leaves it empty ---

MD_REFERENCE = "an agent, command, mode or skill file names it with {file:...}, so Kilo would read its text but a run leaves it empty"


def test_a_file_an_agent_file_names_in_its_text_is_named_as_not_staged(project):
    put(project, ".kilo/rules.md", ".kilo/skip.md", ".kilo/agents/helper.md", ".kilo/agents/sub.md")
    (project / ".kilo/agents/helper.md").write_text("Follow {file:../rules.md} and {file:sub.md}. Keep ${file:../skip.md} literal.")

    staged = load_project_files_for("kilo", project)
    assert ".kilo/agents/helper.md" in staged and ".kilo/rules.md" not in staged

    reasons = files_not_staged_reasons("kilo", project)
    assert reasons.get(".kilo/rules.md") == MD_REFERENCE  # named: not staged, text missing from the run
    assert ".kilo/skip.md" not in reasons  # the $ before it is Kilo's escape, so it isn't named
    assert ".kilo/agents/sub.md" not in reasons  # a reference to a staged file is fine


def test_a_file_named_in_a_file_that_is_not_an_agent_file_is_not_scanned(project):
    put(project, ".kilo/rules/one.md", ".kilo/secret.md")
    (project / ".kilo/rules/one.md").write_text("See {file:../secret.md}")  # a rules file, not an agent/command/mode/skill

    staged = load_project_files_for("kilo", project)
    assert ".kilo/rules/one.md" in staged  # it is staged, but Kilo doesn't fill in {file:...} in it, so a run doesn't either
    assert ".kilo/secret.md" not in files_not_staged_reasons("kilo", project)


# --- B1: a permission rule naming an unstaged file stops the run rather than silently dropping the rule ---

def test_a_permission_rule_naming_an_unstaged_file_stops_the_run(project):
    put(project, "credentials.json")  # a secret: Kilo reads it in the real project, a run can't stage it
    (project / "kilo.jsonc").write_text(json.dumps({"permission": {"edit": {"{file:./credentials.json}/**": "ask", "*": "deny"}}}))

    with pytest.raises(ValueError) as raised:
        load_project_files_for("kilo", project)
    message = str(raised.value)
    assert "a `permission` rule" in message and "a run would drop that rule" in message
    assert message.endswith("Write the value out, or stage the file")


def test_an_agents_permission_rule_naming_an_unstaged_file_stops_the_run(project):
    put(project, "credentials.json")
    (project / "kilo.jsonc").write_text(json.dumps({"agent": {"a": {"permission": {"read": {"{file:./credentials.json}": "deny"}}}}}))

    with pytest.raises(ValueError, match="permission"):
        load_project_files_for("kilo", project)


def test_a_permission_rule_naming_a_file_kilo_cant_read_either_stays_and_warns(project):
    # The file isn't there, so Kilo ignores the config in the real project too; the run shows what the team has. No stop; the warning covers it.
    config = {"permission": {"edit": {"{file:./gone.json}/**": "deny"}}}

    assert staged_config(project, config) == config
    assert because_of(project, config) == ['{file:./gone.json} in "permission"']


def test_a_permission_rule_naming_a_staged_file_does_not_stop_the_run(project):
    put(project, "root.txt")  # a plain file, staged, so the rule holds in the run unchanged
    config = {"permission": {"external_directory": {"{file:./root.txt}/**": "deny"}}}

    assert staged_config(project, config) == config
    assert files_not_staged("kilo", project) == []
