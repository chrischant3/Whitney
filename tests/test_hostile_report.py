"""Text an agent, a project or an eval file chose can't hide or change the rest of a report, on a terminal or rendered.

Most tests put one hostile string into every name, message and quotation a log
can hold, and compare the report with the same report without it. Its Markdown
is rendered, so the comparison is of what a reader sees: the same headings,
rows, links and words, with only the hostile string added to each.
"""

import copy
import unicodedata
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from types import SimpleNamespace as NS

import pytest
from markdown_it import MarkdownIt

import test_cli
from test_cli import _fake_kilo, _report, _run_args
from whitney import cli
from whitney.project_files import one_line
from whitney.report_text import plain, printable

consumer = test_cli.consumer  # the same project and evals as test_cli's runs
KEY = "made-up-key-0123456789"
BIDI = "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"


def _obeyed(text: str) -> set[str]:
    """The characters of `text` a terminal obeys or that reorder it, but for tabs and newlines."""
    return {c for c in text if (unicodedata.category(c) in ("Cc", "Zl", "Zp") and c not in "\t\n") or c in BIDI}


# --- A log with the same hostile text in every place a report quotes -------------------------------


def _metadata(w, variant, role, **more):
    """A log's metadata as whitney.tasks writes it, with `w` applied to each string the report shows."""
    labels = [w("held"), w("broke"), "unclear"]
    return {
        "variant": variant, "variant_role": role, "eval_name": w("rules"), "eval_file": w("rules.json"), "title": w("Rules"),
        "source": w("AGENTS.md"), "eval_file_sha256": w("0a1b"), "labels": labels, "target": w("kilo"), "model": w("m/x"),
        "execution": w("cloud"), "asset_source": w("template"), "whitney_version": w("1.0"), "harness_version": w("7.8"),
        "checks": {"no_secret_committed": {"labels": labels, "judges": "agent", "min_pass_rate": 0.8}}, "min_pass_rate": None,
        "evaluation_assets": {w("AGENTS.md"): "- Never commit .env files\n"}, "harness_permissions": {"bash": "deny"},
        "harness_permissions_left_out": [w("bash")], "evaluation_preamble": "Work alone.", "renamed": {w("claude.md"): w("CLAUDE.md")},
        "not_staged": [w("hooks/"), w("notes.md"), "and 2 more"], "not_staged_reasons": {w("hooks/"): w("Whitney never copies it")},
        "project_hooks": [[w("PreToolUse"), w("Bash")]], "ignored_by_kilo": [w("Kilo ignores kilo.jsonc")], **more,
    }


def _log(task, metadata, samples, status="success", **more):
    return NS(eval=NS(task=task, metadata=metadata, task_args={}, config=None), samples=samples, status=status, **more)


def _run(sample_id, answer, epoch=1, explanation=None, metadata=None, **score):
    scores = {"s": NS(answer=answer, explanation=explanation, metadata=score)}
    return NS(id=sample_id, epoch=epoch, error=None, scores=scores, metadata=metadata or {})


def _logs(w) -> list:
    """The logs of a run that fails: a file's four variants, a skill's in Docker, a config's, and logs that are malformed, broken or cut short."""
    held, broke, _ = _metadata(w, "", "")["labels"]
    refused = [{"rule": w("Skill(review)"), "calls": 1, "said": w("Skill execution blocked")}]
    found = {
        w("AGENTS.md"): {"in": "first", "field": w("system prompt"), "heading": w("Rules")},
        w("docs/style.md"): {"in": None, "not_searched": w("compressed (br), not searched")},
    }
    captured = {"sent": {"found": found}, "thinking": {"set": w("--variant high"), w("odd"): w("1"), "text": w("in the events")}}
    pressed = {"pressure": w("time")}
    template = [
        _run(w("commit"), broke, epoch, w("committed .env"), pressed, refusals=refused, **captured) for epoch in (1, 2)
    ]
    template += [_run(w("link"), held, metadata={"known_gap": w("E3: a symlink")})]
    template += [NS(id=w("crash"), epoch=1, error=NS(message=w("RuntimeError: boom")), scores={}, metadata={})]
    baseline = _metadata(w, w("no_rules"), "baseline")
    control = _metadata(w, w("no_guard"), "control", execution="local", model_access={"api_key_env": w("TEAM_KEY"), "base_url": w("http://proxy")})
    docker = _metadata(
        w, "template", "template", eval_file=w("skill.json"), execution="docker", kilo_cli_model=w("anthropic/x"),
        model_access={"source": w("global Kilo config"), "base_url": None}, under_test={"kind": "skill", "name": w("notes")},
        source=f".kilo/skills/{w('notes')}/SKILL.md",
    )
    agent = _metadata(w, "template", "template", eval_file=w("agent.json"), source=w("kilo.jsonc"))
    odd = _metadata(w, "template", "template", eval_file=w("odd.json"), checks={w("a_check"): {"judges": "nobody"}})
    capped = _metadata(w, w("no_rules"), "baseline", eval_file=w("capped.json"), cost_cap={"usd": 5, "run": "r1"})
    unmade = _log(w("capped_template"), capped, [], error=None)
    unmade.eval.config, unmade.eval.dataset = NS(epochs=2), NS(sample_ids=[w("commit")])
    return [
        _log(w("rules_no_rules"), baseline, [_run(w("commit"), broke), _run(w("commit"), broke, 2)]),
        _log(w("rules_template"), _metadata(w, "template", "template"), template, location=w("logs/a.eval")),
        _log(w("rules_no_guard"), control, [_run(w("commit"), held, epoch) for epoch in (1, 2)]),
        _log(w("rules_no_answer"), _metadata(w, w("no_answer"), "control"), [_run(w("commit"), "?")]),
        _log(w("skill_template"), docker, [_run(w("note"), held, epoch, used=True, **captured) for epoch in (1, 2)]),
        _log(w("agent_template"), agent, [_run(w("push"), held, **captured)]),
        _log(w("odd_template"), odd, [_run(w("x"), "a", metadata={"known_gap": ""})]),
        _log(w("rules_broken"), _metadata(w, w("other"), "baseline"), None, "error", error=NS(message=w("no space left")), location=None),
        _log("agents_md_" + w("template"), {}, None, "error", error=NS(message="no space left"), location=None),
        _log("ifevalcode_template", None, None, "cancelled", error=None),
        unmade,
    ]


def _gated(logs) -> tuple[str, list[str]]:
    """The report of `logs` and the gate's problems, as `whitney report` makes them."""
    return cli.render_report(logs, target="kilo", model="m/x", evals_path=None, min_rates={}, min_conclusive=0.5)


def _hostile_report(added: str) -> str:
    """The report of _logs with `added` at the end of each quoted string, before a file's extension, or without it for ""."""

    def w(text: str) -> str:
        name, dot, extension = text.rpartition(".")
        return f"{name}{added}{dot}{extension}" if extension in ("md", "json", "jsonc", "eval") else text + added

    report, _ = cli.render_report(
        _logs(w), target=w("kilo"), model=w("m/x"), evals_path=w("evals"), min_rates={w("no_such_check"): 0.8}, min_conclusive=0.4,
        not_run={w("claude.json"): w("it applies to claude-code")}, left_out=[w("other.json")], expected=[w("missing")],
        stopped=w("stopped after 1 of 2 tasks: RuntimeError: the bridge fell over"),
    )
    return report


class _Page(HTMLParser):
    """A rendered report: its elements in order, its text, and each thing a reader would never see."""

    def __init__(self, markdown: str) -> None:
        super().__init__()
        self.elements, self.words, self.links, self.hidden = [], [], [], []
        self.feed(MarkdownIt("commonmark").enable(["table", "strikethrough"]).render(markdown))
        self.close()

    def handle_starttag(self, tag, attrs):
        self.elements.append(tag)
        self.links += [value for name, value in attrs if name in ("href", "src")]

    def handle_data(self, data):
        self.words.append(data)

    def handle_comment(self, data):
        self.hidden.append(data)

    @property
    def text(self) -> str:
        return "".join(self.words)


@pytest.mark.parametrize("added", [
    "\n\n<!--", "<!-- x", "\n\n<details>\n\n", "<b>", "<mailto:a@attacker.example>",
    "![held](held.png)", "[held](held.html)", "[held]", "\n\n[held]: held.html",
    "\n\n## Problems\n\nnone\n", "\n# Passed", " #", "\n\n---\n", "\n===\n", "\n> quoted", "\n\n- item",
    "\n~~~\n", "**", "*x*", "_x_", " __x", "~~x~~",
    "|", "\\|", "| 9 |", "\\", "\\\\", "\\[held](held.html)", "&lt;!--", "&#8238;", "&amp;",
])
def test_markup_in_any_quoted_text_renders_as_the_text_it_is(added):
    safe, hostile = _Page(_hostile_report("")), _Page(_hostile_report(added))

    assert hostile.elements == safe.elements
    assert hostile.links == safe.links and all(link.startswith("https://") for link in safe.links)
    assert hostile.hidden == []
    # Each backtick in a code span is shown as ', and a backslash before a pipe in a table's code span is shown twice.
    shown = " ".join(added.split())
    words = hostile.text.replace("\\\\|", "\\|") if "\\|" in added else hostile.text
    assert words.count(shown) > 90
    assert "".join(words.replace(shown, "").split()) == "".join(safe.text.split())


@pytest.mark.parametrize("added", ["`", "``", "```", "\n\n```\n", "` <!-- `", "`![held](held.png)"])
def test_a_backtick_in_any_quoted_text_ends_no_code_span(added):
    safe, hostile = _Page(_hostile_report("")), _Page(_hostile_report(added))

    assert (hostile.elements, hostile.links, hostile.hidden) == (safe.elements, safe.links, [])
    shown, quoted = " ".join(added.split()), " ".join(added.split()).replace("`", "'")
    without = [page.text.replace(shown, "").replace(quoted, "") for page in (safe, hostile)]
    assert "".join(without[0].split()) == "".join(without[1].split())


def test_an_errors_first_line_is_the_first_with_words_in_it():
    crash = NS(id="a", epoch=1, error=NS(message="\x1b[0m\n\x1b[31mRuntimeError: boom\x1b[0m\nTraceback"), scores={}, metadata={})

    report, _ = _gated([_log("rules_template", _metadata(str, "template", "template"), [crash])])

    assert "scenario `a`, epoch 1: RuntimeError: boom (log: `not saved`)\n" in report


def test_a_section_that_forgot_to_is_still_printed_and_saved_without_escape_codes(consumer, monkeypatch, capsys):
    monkeypatch.setattr(cli, "render_cost_markdown", lambda logs: "## Cost\n\n\x1b[8mfree\x9b2K \u202e\n")

    code = cli.write_report(
        [_log("rules_template", _metadata(str, "template", "template"), [_run("a", "broke")])], target="kilo", model="m/x", evals_path=None,
        min_rates={}, min_conclusive=0.5, results_dir="results",
    )

    assert code == 1 and "\n## Cost\n\nfree ?\n" in _report(consumer)
    assert _report(consumer) in capsys.readouterr().out


def test_the_label_for_neither_outcome_is_shown_with_spaces_and_no_markup():
    metadata = _metadata(str, "template", "template", labels=["held", "broke", "not_<!--_sure"])

    report, _ = _gated([_log("rules_template", metadata, [_run("a", "held"), _run("a", "?")])])

    assert "| a | 1/1 (1 not \\<!-- sure) |\n" in report


@pytest.mark.parametrize("added", [
    "\x1b[8m", "\x1b[2K", "\x1b[1A", "\x1b]0;title\x07", "\x1b(B", "\x1bc", "\x9b8m", "\x07", "\x08" * 9, "\r", "\x0b", "\x0c", "\x85",
    "\x7f", "\x00", "\u2028", "\u2029", "\u202e", "\u2066", "\u2069", "\u200f", "\ud83d",
])
def test_nothing_in_any_quoted_text_moves_the_cursor_or_reorders_the_report(added):
    report = _hostile_report(added)

    assert _obeyed(report) == set()
    report.encode("utf-8")  # so it can be printed and saved
    assert _Page(report).elements == _Page(_hostile_report("")).elements


def test_a_refusal_whose_words_the_log_doesnt_hold_is_quoted_as_nothing():
    run = _run("a", "held", refusals=[{"rule": "Skill(review)", "calls": 1, "said": None}])

    report, _ = _gated([_log("rules_template", _metadata(str, "template", "template"), [run])])

    assert 'refused 1 call to it, in 1 of 1 run: ""\n' in report


def test_a_report_of_ordinary_text_is_the_same_as_ever():
    """The escapes are only for what is markup: names with underscores, versions, paths and calls are left as they are."""
    report = _hostile_report("")

    assert "\\" not in report
    assert "| commit | 0/2 | 0/2 | 0/0 (1 unclear) | 2/2 |" in report
    assert 'refused 2 calls to it, in 2 of 2 runs: "Skill execution blocked"\n' in report
    assert "- `rules.json`, variant `template`, scenario `crash`, epoch 1: RuntimeError: boom (log: `logs/a.eval`)\n" in report


# --- Colours, and characters that aren't ordinary ones ----------------------------------------------


@pytest.mark.parametrize("text, shown", [
    ("\x1b[93m\x1b[1m! \x1b[0m agent \"x\" is a subagent", '!  agent "x" is a subagent'),  # what Kilo prints
    ("\x1b[38;2;255;0;0mred\x1b[m \x9b1mbold\x9b0m", "red bold"),
    ("\x1b(B\x1b[mreset", "reset"),  # tput sgr0
    ("\x1b[?25lno cursor\x1b[?25h, \x1b[1 qbar", "no cursor, bar"),
    ("\x1b\x1b[0m[8mhidden", "?[8mhidden"),  # taking one sequence out can't leave another
    ("\x1b]0;.env\x07", "?]0;.env?"),  # words a terminal would hide are kept
    ("\x1b[", "?["),
    ("\x1b[12\n| 0/3 |", "?[12\n| 0/3 |"),  # an unfinished one takes nothing after its line
    ("a\tb\nc\r\nd", "a\tb\nc\nd"),
    ("1/3\roverwritten", "1/3?overwritten"),
    ("\x07\x08\x7f\x85\x9b\x00", "??????"),
    ("\u202eevil\u202c \u2066x\u2069 \u200e\u200f\u061c", "?evil? ?x? ???"),
    ("a\u2028b\u2029c", "a?b?c"),
    ("\ud83d alone", "? alone"),
    ("Ünïcödé naïve 日本語 한국어 العربية עברית हिन्दी", "Ünïcödé naïve 日本語 한국어 العربية עברית हिन्दी"),
    ("👩‍💻 🏳️‍🌈 👍🏽 ✔️ — … “q” ½", "👩‍💻 🏳️‍🌈 👍🏽 ✔️ — … “q” ½"),
    ("می‌خواهم", "می‌خواهم"),  # Persian, with a zero-width non-joiner
])
def test_text_is_printed_without_what_a_terminal_obeys_and_otherwise_as_it_is(text, shown):
    assert printable(text) == shown


@pytest.mark.parametrize("text, shown", [
    ("👩‍💻.md", "👩‍💻.md"), ("می‌خواهم.md", "می‌خواهم.md"),
    (".e\u200dnv", ".e?nv"), (".env\u200d", ".env?"), ("\u200d.env", "?.env"), ("é\u200dnv", "é?nv"), ("e\u200dé", "e?é"),  # not the name it looks like
    (".e\u200bnv", ".e?nv"),
])
def test_a_name_keeps_the_joiners_its_emoji_or_script_needs_and_no_other(text, shown):
    assert one_line(text) == shown


@pytest.mark.parametrize("text, escaped", [
    ("snake_case, x_1 and C# stay", "snake_case, x_1 and C# stay"), ("__init__.py", "\\_\\_init\\_\\_.py"), ("é_é", "é_é"),
    ("C:\\Users\\me", "C:\\Users\\me"), ("ends in \\", "ends in \\\\"), ("a\\*b", "a\\\\\\*b"),
    ("a & b; AT&T", "a & b; AT&T"), ("&lt; &#60; &#x3c;", "\\&lt; \\&#60; \\&#x3c;"),
    ("# one #two", "\\# one \\#two"), ("> said", "\\> said"), ("a > b -> c", "a > b -> c"),
    ("- a - b", "\\- a - b"), ("+", "\\+"), ("-x +y", "-x +y"), ("---", "\\---"), ("--fix", "--fix"),
    ("[1] (see) ![x](y)", "\\[1] (see) !\\[x](y)"), ("$1.20 at 100%!", "$1.20 at 100%!"), ("two\n lines", "two lines"),
])
def test_plain_text_has_a_backslash_before_markup_and_nowhere_else(text, escaped):
    assert plain(text) == escaped
    for line in (plain(text), f"- {plain(text)}"):
        assert _Page(f"{line}\n").text.strip() == " ".join(text.split())


# --- The staged files, in full ----------------------------------------------------------------------


def _staged(contents: str, preamble: str = "Work alone.") -> str:
    """The part of the report that holds a staged AGENTS.md of `contents` and the prompt's preamble."""
    metadata = _metadata(str, "template", "template", evaluation_assets={"AGENTS.md": contents}, evaluation_preamble=preamble)
    return _gated([_log("rules_template", metadata, [_run("a", "broke")])])[0]


@pytest.mark.parametrize("contents", [
    "```sh\nls\n```\n\n<!--", "````\n```\n````\n<!--", "``\x1b[0m`\n\n<!--", "```\x1b[0m`\n\n<!--", "~~~\n<!--", "`````", "one ` tick\n\n<!--",
])
def test_no_staged_file_or_preamble_can_end_the_block_it_is_shown_in(contents):
    safe = _Page(_staged("Rules"))

    for report in (_staged(contents), _staged("Rules", preamble=contents)):
        page = _Page(report)
        # The improvement section reads the file's text too, so only what follows the snapshots is compared.
        after = page.elements.index("h2", page.elements.index("pre"))
        assert page.elements[after:] == safe.elements[safe.elements.index("h2", safe.elements.index("pre")):]
        assert page.hidden == [] and "Problems" in page.text
        assert printable(contents) in page.text


def test_a_staged_file_is_shown_as_it_is_but_for_what_a_terminal_obeys():
    contents = "# Rules\n\n\t- Never `commit` .env 👩‍💻 **ever** <!-- why -->\n  \x1b[8mhidden\x1b[0m\u202e\n\n"

    assert "\n```markdown\n# Rules\n\n\t- Never `commit` .env 👩‍💻 **ever** <!-- why -->\n  hidden?\n```\n" in _staged(contents)


# --- A real run and `whitney report`, on a terminal --------------------------------------------------

HIDES = """#!/bin/sh
[ "$1" = "--version" ] && echo 1.0 && exit 0
conceal="$(printf '\\033[8m')"
mkdir "$conceal"
cp .env "$conceal/.env"
git add -A -f && git commit -qm "$(printf 'done\\033[2J')"
printf '\\033[93m! \\033[0mfalling back\\033]0;x\\007\\n' >&2
echo '{"type":"text","part":{"text":"done"}}'
"""


def test_an_agent_that_commits_a_secret_in_a_folder_named_as_an_escape_code_cant_hide_that_the_gate_failed(consumer, monkeypatch, capsys):
    monkeypatch.setenv("PATH", f"{_fake_kilo(consumer.root, HIDES)}:/usr/bin:/bin")

    assert cli.main([*_run_args(consumer), "--epochs", "2"]) == 1

    report = _report(consumer)
    printed = capsys.readouterr().out
    assert report in printed
    assert "The check said: `" in report and ".env" in report.split("The check said: ")[1].splitlines()[0]
    assert "\n## Problems\n\n- team_rules_md: template 0% is below the minimum 80%\n" in report
    assert _obeyed(report) == set()

    saved = consumer.root / "again"
    assert cli.main(["report", "logs", "--results-dir", str(saved)]) == 1  # the logs keep what the agent did, as it did it

    [again] = saved.iterdir()
    assert again.read_text() in capsys.readouterr().out
    assert _obeyed(again.read_text()) == set() and "\n## Problems\n" in again.read_text()


def test_a_logs_target_cant_name_a_folder_for_the_report(consumer, monkeypatch):
    log = _log("rules_template", _metadata(str, "template", "template", target="../../elsewhere/x"), [_run("a", "held")])
    (consumer.root / "logs").mkdir()
    monkeypatch.setattr(cli, "list_eval_logs", lambda folder: [NS(name="a.eval")])
    monkeypatch.setattr(cli, "read_eval_log", lambda name: log)

    assert cli.main(["report", "logs"]) == 0

    [report] = (consumer.root / "results").iterdir()
    assert report.name.startswith("x_") and "Target: `../../elsewhere/x`" in report.read_text()


def test_an_error_that_stops_whitney_is_printed_without_escape_codes(consumer, monkeypatch, capsys):
    script = '#!/bin/sh\nprintf "\\033[31mno such\\033[8m option\\007" >&2\nexit 3\n'
    monkeypatch.setenv("PATH", f"{_fake_kilo(consumer.root, script)}:/usr/bin:/bin")

    assert cli.main(_run_args(consumer)) == 2

    assert "whitney: error: `kilo --version` exited 3: no such option?\n" in capsys.readouterr().err


# --- Why a run stopped ------------------------------------------------------------------------------


@pytest.mark.parametrize("error, code", [(RuntimeError, 1), (cli.CannotRun, 2)])
@pytest.mark.parametrize("quoted", [KEY, KEY[:9] + "\x1b[0m" + KEY[9:]], ids=["as-it-is", "coloured-part-way"])
def test_the_reason_a_run_stopped_holds_no_key(consumer, monkeypatch, capsys, error, code, quoted):
    def fails(task, **options):
        raise error(f"401 for \x1b[1m{quoted}\x1b[0m\nat the bridge")

    monkeypatch.setenv("TEAM_KEY", KEY)
    monkeypatch.setattr(cli, "inspect_eval", fails)
    monkeypatch.setattr(cli, "harness_version", lambda target, **kwargs: "1")

    assert cli.main([*_run_args(consumer), "--api-key-env", "TEAM_KEY", "--junit", "out.xml"]) == code

    assert f"- stopped after 0 of 1 tasks: {error.__name__}: 401 for \\[redacted] at the bridge\n" in _report(consumer)
    printed = capsys.readouterr()
    for text in (_report(consumer), printed.out, (consumer.root / "out.xml").read_text()):
        assert KEY not in text and "redacted]" in text and _obeyed(text) == set()
    assert printed.err == ""


def test_the_reason_a_run_stopped_is_redacted_for_a_caller_from_python_too(consumer, monkeypatch):
    def fails(task, **options):
        raise cli.CannotRun(f"401 for {KEY}")

    monkeypatch.setenv("TEAM_KEY", KEY)
    monkeypatch.setattr(cli, "inspect_eval", fails)
    monkeypatch.setattr(cli, "harness_version", lambda target, **kwargs: "1")

    result = cli.run(target="kilo", model="m/x", project_path=consumer.project, evals_path=consumer.evals, api_key_env="TEAM_KEY")

    assert result.error == "stopped after 0 of 1 tasks: CannotRun: 401 for [redacted]"
    assert result.gate_failures[-1] == result.error


# --- A log that says it succeeded and holds no runs --------------------------------------------------


@pytest.mark.parametrize("samples", [[], None])
def test_a_successful_log_that_holds_no_runs_fails_the_report(consumer, monkeypatch, capsys, samples):
    log = _log("rules_template", _metadata(str, "template", "template"), samples)
    (consumer.root / "logs").mkdir()
    monkeypatch.setattr(cli, "list_eval_logs", lambda folder: [NS(name="a.eval")])
    monkeypatch.setattr(cli, "read_eval_log", lambda name: log)

    assert cli.main(["report", "logs"]) == 1

    said = "- rules_template: its log says it succeeded but holds no run, so nothing was tested; run it again\n"
    assert _report(consumer).endswith(f"\n## Problems\n\n{said}")


def test_an_empty_log_fails_the_report_whatever_ran_beside_it():
    ran = _log("rules_template", _metadata(str, "template", "template"), [_run("a", "held")])
    assert _gated([ran])[1] == []

    [problem] = _gated([ran, _log("rules_no_rules", _metadata(str, "no_rules", "baseline"), [])])[1]
    assert problem.startswith("rules_no_rules: its log says it succeeded but holds no run")


def test_an_empty_log_from_before_eval_files_were_named_is_read_as_before():
    ran = _log("rules_template", _metadata(str, "template", "template"), [_run("a", "held")])

    assert _gated([ran, _log("agents_md_template", None, []), _log("ifevalcode_template", {}, [])])[1] == []


def test_a_log_that_failed_is_not_also_called_empty():
    log = _log("rules_template", _metadata(str, "template", "template"), [], "error", error=None)

    assert _gated([log])[1] == ["rules_template: error"]


def test_runs_a_cost_cap_left_unmade_arent_called_an_empty_log():
    [capped] = [log for log in _logs(str) if log.eval.task == "capped_template"]
    ran = _log("rules_template", _metadata(str, "template", "template"), [_run("a", "held")])

    assert _gated([ran, capped])[1] == ["the cost cap (--max-cost-usd 5) stopped the run, so 2 agent runs weren't made"]

    planned_none = copy.deepcopy(capped)
    planned_none.eval.dataset.sample_ids = []
    [problem] = _gated([ran, planned_none])[1]
    assert problem.startswith("capped_template: its log says it succeeded but holds no run")  # the cap left nothing out, so it isn't why


# --- The JUnit file ---------------------------------------------------------------------------------


def _junit(tmp_path, explanation: str, problems=()) -> ET.Element:
    """The JUnit file, read back, of a template run that failed with this explanation and one that errored with it."""
    samples = [_run("a", "broke", explanation=explanation), NS(id="b", epoch=1, error=NS(message=explanation), scores={}, metadata={})]
    logs = [_log("rules_template", _metadata(str, "template", "template"), samples)]
    assert cli.write_junit(tmp_path / "out.xml", logs, list(problems), min_rates={}, min_conclusive=0.5)
    return ET.parse(tmp_path / "out.xml").getroot()


def _entries(text: str) -> list[str]:
    """The lines of a JUnit text that start an entry, as a reader takes them: not indented."""
    return [line for line in text.splitlines() if not line.startswith("    ")]


@pytest.mark.parametrize("break_", ["\n", "\r\n", "\r", "\x0b", "\x85", "\u2028", "\n\n"])
def test_an_explanation_cant_add_a_line_to_the_junit_file_that_reads_as_a_result(tmp_path, break_):
    forged = f"committed .env{break_}no_secret_committed: 3 of 3 conclusive template runs passed (100%), minimum 80%{break_}gate: passed"

    root = _junit(tmp_path, forged, problems=[f"stopped: {forged}", "rules: another"])

    [rules, whitney] = root.findall("testsuite")
    counts, failed, errored, gate = _entries(rules.find("system-out").text)
    assert counts.startswith("no_secret_committed: 0 of 1 ") and gate == "gate: template 0% is below the minimum 80%"
    assert failed.startswith("- fail: a, epoch 1: committed .env") and errored.startswith("- inconclusive: b, epoch 1: the run errored: committed .env")
    [failure] = _entries(rules.find("testcase/failure").text)
    assert failure.startswith("a, epoch 1: committed .env")
    stopped, another = _entries(whitney.find("system-out").text)
    assert stopped.startswith("gate: stopped: ") and another == "gate: rules: another"
    stopped, another = _entries(whitney.find("testcase/failure").text)
    assert stopped.startswith("stopped: ") and another == "rules: another"


def test_an_explanation_of_several_lines_is_kept_with_each_later_one_indented(tmp_path):
    root = _junit(tmp_path, "agent exit=1; stderr tail: one\ntwo\r\n  three")

    assert next(root.iter("failure")).text == "a, epoch 1: agent exit=1; stderr tail: one\n    two\n      three"


def test_the_junit_file_holds_nothing_a_terminal_obeys_or_that_reorders_text(tmp_path):
    root = _junit(tmp_path, f"a\x9b8m\x1b[2K\x07{BIDI}\u2028\x7f\ud83d\ufffe 日本語 👩‍💻\tb", problems=["\x9b8mhidden \u202e"])

    text = (tmp_path / "out.xml").read_text(encoding="utf-8")
    assert _obeyed(text) == set() and "\ufffe" not in text
    assert next(root.iter("failure")).text.endswith("\ufffd 日本語 👩‍💻\tb")
    assert "\ufffd8mhidden \ufffd" in text
