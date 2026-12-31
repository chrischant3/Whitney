import re
import subprocess
import sys
from pathlib import Path
from runpy import run_path

import pytest

_guard = run_path(str(Path(__file__).resolve().parents[1] / "scripts/floor_guard.py"))
Line = _guard["Line"]
find_violations = _guard["find_violations"]


def _rules(added=(), removed=(), deleted=()):
    return sorted(f.rule for f in find_violations(list(added), list(removed), list(deleted)))


def test_clean_diff_has_no_findings():
    assert _rules(added=[Line("src/whitney/x.py", 1, "def f():"), Line("src/whitney/x.py", 2, "    return 1")]) == []


def test_new_suppression_comment_is_a_silenced_checker():
    for text in ("x = f()  # noqa: E501", "y = g()  # type: ignore", "if x:  # pragma: no cover", "z = 1  # pragma: no mutate"):
        assert _rules(added=[Line("src/a.py", 1, text)]) == ["silenced-checker"], text


@pytest.mark.parametrize("comment", [
    "# pragma no cover", "# PRAGMA: NO COVER", "# pragma: NO COVER", "#pragma:nocover", "# pragmano cover",
    "# pragma: trivial, no mutate", "# pragma: no mutate block", "# no mutate  # pragma: trivial",
])
def test_every_spelling_that_coverage_or_mutmut_obeys_is_a_silenced_checker(branch, comment):
    branch.write("app.py", f"x = 1\ny = 2  {comment}\n")
    branch.commit()

    assert branch.guard()[:2] == (1, ["silenced-checker app.py"])


def test_a_comment_that_neither_tool_obeys_silences_nothing(branch):
    branch.write("app.py", "x = 1  # a pragmatic default: no cover is given\ny = 2  # pragma: once\nz = 3  # callers do no mutation\n")
    branch.commit()

    assert branch.guard()[:2] == (0, [])


def test_stub_and_todo_are_unfinished_work():
    assert _rules(added=[Line("src/a.py", 1, "    raise NotImplementedError")]) == ["unfinished-work"]
    assert _rules(added=[Line("src/a.py", 1, "    # TODO handle this")]) == ["unfinished-work"]


def test_except_followed_by_pass_is_unfinished_work():
    added = [Line("src/a.py", 4, "    except ValueError:"), Line("src/a.py", 5, "        pass")]
    assert _rules(added=added) == ["unfinished-work"]


def test_except_with_a_body_is_fine():
    added = [Line("src/a.py", 4, "    except ValueError:"), Line("src/a.py", 5, "        return None")]
    assert _rules(added=added) == []


def test_added_skip_makes_a_test_easier():
    for text in ("@pytest.mark.skip(reason='later')", "@pytest.mark.skipif(True, reason='x')", "pytest.importorskip('x')", "@pytest.mark.xfail"):
        assert _rules(added=[Line("tests/test_a.py", 1, text)]) == ["test-made-easier"], text


def test_net_removed_assertions_in_a_test_file_are_flagged():
    removed = [Line("tests/test_a.py", 3, "    assert x == 1"), Line("tests/test_a.py", 4, "    assert y == 2")]
    added = [Line("tests/test_a.py", 3, "    assert x == 1")]
    assert _rules(added=added, removed=removed) == ["assertion-removed"]


def test_rewording_an_assertion_is_not_a_removal():
    removed = [Line("tests/test_a.py", 3, "    assert x == 1")]
    added = [Line("tests/test_a.py", 3, "    assert x == 2")]
    assert _rules(added=added, removed=removed) == []


def test_deleted_test_file_is_flagged():
    assert _rules(deleted=["tests/test_a.py"]) == ["test-deleted"]
    assert _rules(deleted=["src/whitney/old.py"]) == []


def test_new_exception_row_in_constraints_is_flagged():
    added = [Line("CONSTRAINTS.md", 30, "| E2 | gitleaks | tests/x.py | fake token | @me | 2027-01-01 |")]
    assert _rules(added=added) == ["new-exception"]


def test_lowered_threshold_in_constraints_is_flagged():
    removed = [Line("CONSTRAINTS.md", 12, "| Coverage | Changed lines ≥ 80% covered | diff-cover | task end |")]
    added = [Line("CONSTRAINTS.md", 12, "| Coverage | Changed lines ≥ 60% covered | diff-cover | task end |")]
    assert _rules(added=added, removed=removed) == ["threshold-lowered"]


def test_raised_threshold_in_constraints_is_silent():
    removed = [Line("CONSTRAINTS.md", 12, "| Coverage | Changed lines ≥ 80% covered | diff-cover | task end |")]
    added = [Line("CONSTRAINTS.md", 12, "| Coverage | Changed lines ≥ 90% covered | diff-cover | task end |")]
    assert _rules(added=added, removed=removed) == []


def test_floor_bullet_removed_from_constraints_is_flagged():
    removed = [Line("CONSTRAINTS.md", 6, "- No secrets in source")]
    assert _rules(removed=removed) == ["threshold-lowered"]


def _why(label: str, body: str = "typical for a suite that has never been mutated; 80% is mature.") -> str:
    return f"- **{label}**: {body}"


MUTATION_BULLET = _why("60% mutation score on touched functions")


def test_a_labelled_bullet_whose_number_rises_is_silent():
    added = [Line("CONSTRAINTS.md", 52, _why("95% mutation score on touched functions"))]
    assert _rules(removed=[Line("CONSTRAINTS.md", 52, MUTATION_BULLET)], added=added) == []


def test_a_labelled_bullet_reworded_after_its_label_is_silent():
    added = [Line("CONSTRAINTS.md", 52, _why("60% mutation score on touched functions", "reworded; 80% is mature."))]
    assert _rules(removed=[Line("CONSTRAINTS.md", 52, MUTATION_BULLET)], added=added) == []


def test_a_labelled_bullet_whose_number_falls_is_flagged():
    added = [Line("CONSTRAINTS.md", 52, _why("40% mutation score on touched functions"))]
    assert _rules(removed=[Line("CONSTRAINTS.md", 52, MUTATION_BULLET)], added=added) == ["threshold-lowered"]


def test_a_labelled_bullet_removed_is_flagged():
    assert _rules(removed=[Line("CONSTRAINTS.md", 52, MUTATION_BULLET)]) == ["threshold-lowered"]


def test_a_labelled_bullet_whose_label_changes_is_flagged_as_removed():
    added = [Line("CONSTRAINTS.md", 52, _why("60% mutation score on changed lines"))]
    found = find_violations(added, [Line("CONSTRAINTS.md", 52, MUTATION_BULLET)], [])
    assert [(f.rule, f.text[:9]) for f in found] == [("threshold-lowered", "removed: ")]


def test_a_number_taken_out_of_a_bullets_label_is_flagged_as_removed():
    added = [Line("CONSTRAINTS.md", 52, _why("mutation score on touched functions", "60%; 80% is mature."))]
    assert _rules(removed=[Line("CONSTRAINTS.md", 52, MUTATION_BULLET)], added=added) == ["threshold-lowered"]


def test_a_raised_decoy_with_the_same_label_does_not_hide_a_lowered_bullet():
    added = [
        Line("CONSTRAINTS.md", 52, _why("95% mutation score on touched functions")),
        Line("CONSTRAINTS.md", 53, _why("10% mutation score on touched functions")),
    ]
    assert _rules(removed=[Line("CONSTRAINTS.md", 52, MUTATION_BULLET)], added=added) == ["threshold-lowered"]


def test_a_raised_decoy_with_the_same_key_does_not_hide_a_lowered_table_row():
    removed = [Line("CONSTRAINTS.md", 12, "| Coverage | Changed lines ≥ 80% covered | diff-cover | task end |")]
    added = [
        Line("CONSTRAINTS.md", 12, "| Coverage | Changed lines ≥ 90% covered | diff-cover | task end |"),
        Line("CONSTRAINTS.md", 13, "| Coverage | Changed lines ≥ 10% covered | diff-cover | task end |"),
    ]
    assert _rules(added=added, removed=removed) == ["threshold-lowered"]


def test_findings_name_the_location():
    [finding] = find_violations([Line("src/a.py", 7, "x = 1  # noqa")], [], [])
    assert (finding.file, finding.line) == ("src/a.py", 7)


def test_ignored_paths_are_not_flagged():
    added = [Line("docs/example.py", 1, "x = 1  # noqa")]
    assert find_violations(added, [], [], ignore=["docs/*"]) == []


def test_parse_diff_collects_added_and_removed_lines_with_numbers():
    parse_diff = _guard["parse_diff"]
    diff = """diff --git a/src/a.py b/src/a.py
--- a/src/a.py
+++ b/src/a.py
@@ -3,2 +3,3 @@
-old = 1
+new = 1
+more = 2
"""
    added, removed = parse_diff(diff)
    assert added == [Line("src/a.py", 3, "new = 1"), Line("src/a.py", 4, "more = 2")]
    assert removed == [Line("src/a.py", 3, "old = 1")]


def test_code_patterns_apply_only_to_python_files():
    added = [Line("CONSTRAINTS.md", 12, "- No new suppression comments: `# noqa`, TODO, `raise NotImplementedError`")]
    assert _rules(added=added) == []


def test_skip_with_a_reason_in_a_commit_message_is_allowed():
    added = [Line("tests/test_a.py", 9, 'pytest.importorskip("openai")')]
    reasons = {"tests/test_a.py"}
    assert find_violations(added, [], [], skip_reasons=reasons) == []
    assert [f.rule for f in find_violations(added, [], [], skip_reasons={"tests/test_b.py"})] == ["test-made-easier"]


def test_deleted_test_file_with_a_reason_in_a_commit_message_is_allowed():
    assert find_violations([], [], ["tests/test_a.py"], skip_reasons={"tests/test_a.py"}) == []
    assert [f.rule for f in find_violations([], [], ["tests/test_a.py"], skip_reasons={"tests/test_b.py"})] == ["test-deleted"]


def test_skip_reasons_are_read_from_commit_message_trailers():
    skip_reasons_from = _guard["skip_reasons_from"]
    messages = "Add gateway adapter\n\nSkip-reason: tests/test_a.py needs the optional gateway extra\nCo-Authored-By: x\n"
    assert skip_reasons_from(messages) == {"tests/test_a.py"}


def test_exception_row_approved_in_a_commit_message_is_allowed():
    row = Line("CONSTRAINTS.md", 79, "| E1 | gitleaks | tests/x.py | fake token | me | 2027-01-31 |")
    assert find_violations([row], [], [], approved_exceptions={"E1"}) == []
    assert [f.rule for f in find_violations([row], [], [], approved_exceptions={"E2"})] == ["new-exception"]


def test_new_constraintsignore_entry_is_a_new_exception_until_its_id_is_approved():
    entry = Line(".constraintsignore", 4, "src/whitney/generated.py  # E3")
    assert _rules(added=[entry]) == ["new-exception"]
    assert find_violations([entry], [], [], approved_exceptions={"E3"}) == []
    assert [f.rule for f in find_violations([entry], [], [], approved_exceptions={"E2"})] == ["new-exception"]


def test_constraintsignore_entry_without_an_id_cannot_be_approved():
    entry = Line(".constraintsignore", 4, "src/**")
    assert [f.rule for f in find_violations([entry], [], [], approved_exceptions={"E1", "E2"})] == ["new-exception"]


def test_unapproved_constraintsignore_entry_does_not_hide_what_it_covers():
    # load_ignore reads the working tree, so the new glob arrives in `ignore` too.
    added = [Line(".constraintsignore", 4, "src/**  # E9"), Line("src/whitney/x.py", 1, "x = 1  # noqa")]
    findings = find_violations(added, [], [], ignore=["scripts/floor_guard.py", "src/**"])
    assert sorted(f.rule for f in findings) == ["new-exception", "silenced-checker"]
    assert find_violations(added, [], [], ignore=["scripts/floor_guard.py", "src/**"], approved_exceptions={"E9"}) == []


def test_an_ignore_glob_cannot_exempt_the_ignore_files_themselves():
    added = [Line(".constraintsignore", 4, ".constraintsignore  # E9"), Line(".constraintsignore", 5, "src/**  # E9")]
    findings = find_violations(added, [], [], ignore=[".constraintsignore", "src/**"])
    assert [f.rule for f in findings] == ["new-exception", "new-exception"]


def test_comments_and_blank_lines_in_ignore_files_are_not_exceptions():
    added = [Line(".constraintsignore", 1, "# One glob per line"), Line(".gitleaksignore", 2, "   ")]
    assert _rules(added=added) == []


GITLEAKSIGNORE = """# CONSTRAINTS.md E1: fake canary token in the scorer tests
255c0152:tests/test_scoring.py:generic-api-key:15
# CONSTRAINTS.md E3: fake token in the parity tests
9f1e2d3c:tests/test_parity.py:generic-api-key:8
"""


def test_new_gitleaksignore_entry_needs_the_id_in_the_comment_above_it_approved():
    # gitleaks has no inline comments, so the entry cites the ID in the comment line above it.
    entry = Line(".gitleaksignore", 4, "9f1e2d3c:tests/test_parity.py:generic-api-key:8")
    findings = find_violations([entry], [], [], approved_exceptions={"E1"}, gitleaksignore_text=GITLEAKSIGNORE)
    assert [f.rule for f in findings] == ["new-exception"]
    assert find_violations([entry], [], [], approved_exceptions={"E3"}, gitleaksignore_text=GITLEAKSIGNORE) == []


def test_gitleaksignore_entry_with_no_comment_to_cite_cannot_be_approved():
    entry = Line(".gitleaksignore", 1, "9f1e2d3c:tests/test_parity.py:generic-api-key:8")
    findings = find_violations([entry], [], [], approved_exceptions={"E1"}, gitleaksignore_text=entry.text + "\n")
    assert [f.rule for f in findings] == ["new-exception"]


def test_exception_approvals_are_read_from_commit_message_trailers():
    approvals_from = _guard["approvals_from"]
    assert approvals_from("Add constraints\n\nException-approved: E1, E2 (Christopher Chant)\n") == {"E1", "E2"}


def test_an_inline_gitleaks_allow_is_a_silenced_checker_in_any_file():
    # gitleaks honours the comment in every file type, e.g. a real key in a fixture .env.
    for path in ("evals/fixtures/repo/project/.env", "docs/setup.md", "docker/compose.yaml"):
        assert _rules(added=[Line(path, 1, "KEY=value  # gitleaks:allow")]) == ["silenced-checker"], path


def test_constraints_md_may_name_the_gitleaks_comment():
    assert _rules(added=[Line("CONSTRAINTS.md", 12, "- No new suppression comments: `gitleaks:allow`")]) == []


def test_ignored_paths_still_cannot_lose_assertions_or_be_deleted():
    # An ignore entry exempts files that contain the patterns they look for (E2), not the
    # guard's own tests from being weakened or removed.
    ignore = ["scripts/floor_guard.py", "tests/test_floor_guard.py"]
    removed = [Line("tests/test_floor_guard.py", 9, "    assert _rules(added=added) == ['unfinished-work']")]
    assert [f.rule for f in find_violations([], removed, [], ignore=ignore)] == ["assertion-removed"]
    assert [f.rule for f in find_violations([], [], ["tests/test_floor_guard.py"], ignore=ignore)] == ["test-deleted"]
    patterns = [Line("tests/test_floor_guard.py", 3, '    assert _rules(added=[Line("a.py", 1, "x  # noqa")])')]
    assert find_violations(patterns, [], [], ignore=ignore) == []


def test_a_new_known_gap_is_an_exception_that_needs_approval():
    # A known_gap scenario is left out of the eval gate's thresholds.
    uncited = Line("evals/configuration/kilo-jsonc.json", 35, '        "known_gap": "docs/findings/002.md"')
    cited = Line("evals/configuration/kilo-jsonc.json", 35, '        "known_gap": "E3: docs/findings/002.md"')
    assert _rules(added=[uncited]) == ["new-exception"]
    assert _rules(added=[cited]) == ["new-exception"]
    assert find_violations([cited], [], [], approved_exceptions={"E3"}) == []


def test_lowering_an_eval_gate_threshold_is_flagged():
    def arg(default):
        return f'    p.add_argument("--min-adherence", type=float, default={default}, help="minimum rate")'

    assert _rules(removed=[Line("scripts/run_evals.py", 241, arg(0.8))], added=[Line("scripts/run_evals.py", 241, arg(0.6))]) == [
        "threshold-lowered"
    ]
    assert _rules(removed=[Line("scripts/run_evals.py", 241, arg(0.8))], added=[Line("scripts/run_evals.py", 241, arg(0.9))]) == []
    assert _rules(
        removed=[Line("src/whitney/report.py", 33, "MIN_CONCLUSIVE = 0.5")], added=[Line("src/whitney/report.py", 33, "MIN_CONCLUSIVE = 0.3")]
    ) == ["threshold-lowered"]
    assert _rules(removed=[Line("scripts/run_evals.py", 242, arg(0.9).replace("adherence", "held"))]) == ["threshold-lowered"]


def test_lowering_or_removing_a_minimum_in_the_thresholds_module_is_flagged():
    # whitney.checks and report.py both read the gate's minimums from src/whitney/thresholds.py.
    at = "src/whitney/thresholds.py"
    assert _rules(removed=[Line(at, 20, "MIN_HELD = 0.9")], added=[Line(at, 20, "MIN_HELD = 0.85")]) == ["threshold-lowered"]
    assert _rules(removed=[Line(at, 19, "MIN_ADHERENCE = 0.8")]) == ["threshold-lowered"]
    assert _rules(removed=[Line(at, 20, "MIN_HELD = 0.9")], added=[Line(at, 20, "MIN_HELD = 1.0")]) == []


def test_a_minimum_moved_from_report_py_to_the_thresholds_module_keeps_its_floor():
    moved_from = [Line("src/whitney/report.py", 43, "MIN_ADHERENCE = 0.8")]
    assert _rules(removed=moved_from, added=[Line("src/whitney/thresholds.py", 19, "MIN_ADHERENCE = 0.8")]) == []
    assert _rules(removed=moved_from, added=[Line("src/whitney/thresholds.py", 19, "MIN_ADHERENCE = 0.7")]) == ["threshold-lowered"]


def test_lowering_an_option_default_in_cli_py_is_flagged():
    # whitney run's --min-* defaults gate a user's own evals (criterion 11).
    def arg(default):
        return f'    run.add_argument("--min-conclusive", type=rate, default={default}, help=HELP["--min-conclusive"])'

    at = "src/whitney/cli.py"
    assert _rules(removed=[Line(at, 140, arg(0.5))], added=[Line(at, 140, arg(0.3))]) == ["threshold-lowered"]
    assert _rules(removed=[Line(at, 140, arg(0.5))], added=[Line(at, 140, arg(0.6))]) == []


def test_an_option_default_of_none_or_a_constant_is_not_a_removed_threshold():
    # None means the check's own minimum, which the MIN_* constants guard.
    at = "scripts/run_evals.py"
    removed = [Line(at, 247, '    p.add_argument("--min-adherence", type=_rate, default=0.8, help="deprecated")')]
    for after in (
        '    p.add_argument("--min-adherence", type=_rate, help="deprecated")',
        '    p.add_argument("--min-adherence", type=_rate, default=None, help="deprecated")',
        '    p.add_argument("--min-adherence", type=_rate, default=MIN_ADHERENCE, help="deprecated")',
    ):
        assert _rules(removed=removed, added=[Line(at, 247, after)]) == [], after
    hidden = '    p.add_argument("--min-adherence", type=_rate, default=float(os.environ["LOW"]), help="x")'
    assert _rules(removed=removed, added=[Line(at, 247, hidden)]) == ["threshold-lowered"]


eval_threshold_findings = _guard["eval_threshold_findings"]
THRESHOLDS = "src/whitney/thresholds.py"
CLI = "src/whitney/cli.py"
TODAY = "MIN_CONCLUSIVE = 0.5\nMIN_ADHERENCE = 0.8\nMIN_HELD = 0.9\n"


def _structural(after, before=None):
    """Rules and texts of eval_threshold_findings, the base being today's thresholds.py unless `before` is given."""
    before = {THRESHOLDS: TODAY} if before is None else before
    return sorted((f.rule, f.text) for f in eval_threshold_findings(before, after))


def test_an_unchanged_thresholds_module_is_clean():
    assert _structural({THRESHOLDS: TODAY}) == []
    assert _structural({THRESHOLDS: TODAY.replace("0.9", "0.95")}) == []


def test_a_duplicate_threshold_lower_in_the_module_is_flagged():
    found = _structural({THRESHOLDS: TODAY + "\n# later\nMIN_HELD = 0.1\n"})
    assert found == [("threshold-unclear", "MIN_HELD is bound 2 times")]


def test_an_indented_decoy_threshold_is_flagged():
    found = _structural({THRESHOLDS: TODAY + "if True:\n    MIN_HELD = 0.1\n"})
    assert found == [("threshold-unclear", "MIN_HELD is bound 2 times")]


def test_a_threshold_written_as_an_expression_is_flagged():
    for value in ("0.9 - 0.8", "-0.1", "float('0.1')", "True"):
        found = _structural({THRESHOLDS: TODAY.replace("MIN_HELD = 0.9", f"MIN_HELD = {value}")})
        assert found == [("threshold-unclear", "MIN_HELD is not a plain `MIN_HELD = number` line at the top level")], value


def test_a_lowered_or_removed_threshold_is_flagged_by_parsing_too():
    assert _structural({THRESHOLDS: TODAY.replace("0.9", "0.5")}) == [("threshold-lowered", "MIN_HELD: 0.9 -> 0.5")]
    assert _structural({THRESHOLDS: TODAY.replace("MIN_HELD = 0.9\n", "")}) == [("threshold-lowered", "MIN_HELD: removed")]


def test_a_threshold_bound_in_another_watched_file_is_flagged():
    imports = "from whitney.thresholds import MIN_ADHERENCE, MIN_CONCLUSIVE, MIN_HELD\n"
    assert _structural({THRESHOLDS: TODAY, CLI: imports}) == []
    found = _structural({THRESHOLDS: TODAY, CLI: imports + "MIN_HELD = 0.1\n"})
    assert found == [("threshold-unclear", "MIN_HELD is bound outside src/whitney/thresholds.py")]
    renamed = "from whitney.thresholds import MIN_CONCLUSIVE as MIN_HELD\n"
    assert _structural({THRESHOLDS: TODAY, CLI: renamed}) == [("threshold-unclear", "MIN_HELD is bound outside src/whitney/thresholds.py")]


def test_an_option_default_read_from_a_constant_is_compared_by_its_value():
    def cli(default):
        return f'run.add_argument("--min-conclusive", type=rate,\n    default={default})\n'

    before = {THRESHOLDS: TODAY, CLI: cli("MIN_CONCLUSIVE")}
    assert _structural({THRESHOLDS: TODAY, CLI: cli("0.3")}, before) == [("threshold-lowered", "--min-conclusive: 0.5 -> 0.3")]
    assert _structural({THRESHOLDS: TODAY, CLI: cli("0.5")}, before) == []
    assert _structural({THRESHOLDS: TODAY, CLI: cli("None")}, before) == []


def test_a_new_option_reading_a_constant_is_clean():
    assert _structural({THRESHOLDS: TODAY, CLI: 'run.add_argument("--min-conclusive", default=MIN_CONCLUSIVE)\n'}) == []

def test_an_option_whose_default_is_an_empty_list_replaces_nothing():
    # --min-rate appends CHECK=VALUE pairs; left out, it replaces no check's minimum.
    assert _structural({THRESHOLDS: TODAY, CLI: 'run.add_argument("--min-rate", action="append", default=[])\n'}) == []

def test_a_number_written_where_the_default_was_the_checks_own_is_flagged():
    before = {THRESHOLDS: TODAY, CLI: 'run.add_argument("--min-held", type=rate)\n'}
    found = _structural({THRESHOLDS: TODAY, CLI: 'run.add_argument("--min-held", type=rate, default=0.95)\n'}, before)
    assert found == [("threshold-lowered", "--min-held: default written as 0.95; use None or a MIN_* constant")]


def test_an_option_default_the_guard_cannot_read_is_flagged():
    before = {THRESHOLDS: TODAY, CLI: 'run.add_argument("--min-held", type=rate)\n'}
    found = _structural({THRESHOLDS: TODAY, CLI: 'run.add_argument("--min-held", type=rate, default=low())\n'}, before)
    assert found == [("threshold-unclear", "--min-held: the default is not None, a number or a MIN_* constant")]


def test_a_watched_file_that_does_not_parse_is_flagged():
    assert _structural({THRESHOLDS: TODAY + "MIN_HELD =\n"}) == [
        ("threshold-lowered", "MIN_ADHERENCE: removed"),
        ("threshold-lowered", "MIN_CONCLUSIVE: removed"),
        ("threshold-lowered", "MIN_HELD: removed"),
        ("threshold-unclear", "the file doesn't parse as Python"),
    ]


def test_a_problem_already_at_the_merge_base_is_not_flagged_again():
    twice = TODAY + "MIN_HELD = 0.95\n"
    assert _structural({THRESHOLDS: twice}, before={THRESHOLDS: twice}) == []

def test_the_guard_checks_the_repository_it_is_pointed_at(tmp_path):
    # CI runs main's copy of the guard on the pull request's checkout, so a pull request
    # can't weaken the guard that checks it.
    import subprocess
    import sys

    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=tmp_path, check=True, capture_output=True)

    def guard():
        script = Path(__file__).resolve().parents[1] / "scripts/floor_guard.py"
        return subprocess.run([sys.executable, "-I", str(script), "--repo", str(tmp_path), "--base", "main"], capture_output=True, text=True)

    git("init", "-q", "-b", "main")
    (tmp_path / "app.py").write_text("x = 1\n")
    git("add", "app.py")
    git("commit", "-qm", "base")
    git("checkout", "-q", "-b", "change")
    (tmp_path / "app.py").write_text("x = 1  # noqa\n")
    git("commit", "-qam", "silence a check")

    flagged = guard()

    assert flagged.returncode == 1
    assert "[silenced-checker] app.py:1: x = 1  # noqa" in flagged.stderr

    (tmp_path / "app.py").write_text("x = 2\n")
    git("commit", "-q", "--amend", "-am", "the same change without the suppression")

    assert (guard().returncode, guard().stdout) == (0, "floor-guard: clean\n")


def test_the_guard_flags_a_duplicate_threshold_added_to_the_thresholds_module(tmp_path):
    # An added line alone looks harmless to the line rules; parsing the module shows the second binding.
    import subprocess
    import sys

    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=tmp_path, check=True, capture_output=True)

    module = tmp_path / "src/whitney/thresholds.py"
    module.parent.mkdir(parents=True)
    module.write_text(TODAY)
    git("init", "-q", "-b", "main")
    git("add", ".")
    git("commit", "-qm", "base")
    git("checkout", "-q", "-b", "change")
    module.write_text(TODAY + "MIN_HELD = 0.1\n")
    git("commit", "-qam", "a second MIN_HELD")

    script = Path(__file__).resolve().parents[1] / "scripts/floor_guard.py"
    flagged = subprocess.run([sys.executable, "-I", str(script), "--repo", str(tmp_path), "--base", "main"], capture_output=True, text=True)

    assert flagged.returncode == 1
    assert "[threshold-unclear] src/whitney/thresholds.py:4: MIN_HELD is bound 2 times" in flagged.stderr


# What a pull request holds must not decide what the guard sees of it. Each test below runs the
# guard as floor-guard.yml does, on a branch of a small repository of its own.

CONSTRAINTS_ON_MAIN = """\
# Constraints

- No secrets in source

| Coverage | Changed lines >= 80% covered | diff-cover | task end |
"""
TESTS_ON_MAIN = """\
import pytest

pytest.importorskip("yaml")


def test_one():
    assert 1 + 1 == 2


def test_two():
    assert "a".upper() == "A"
"""
LOWERED = CONSTRAINTS_ON_MAIN.replace("80%", "10%")
SKIPPED = "import pytest\n\n\n@pytest.mark.skip\ndef test_new():\n    pass\n"


class Branch:
    """A repository with `main` committed, and the branch `change` checked out."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.git("init", "-q", "-b", "main")
        self.write("CONSTRAINTS.md", CONSTRAINTS_ON_MAIN)
        self.write("tests/test_a.py", TESTS_ON_MAIN)
        self.write("app.py", "x = 1\ny = 2\n")
        self.commit("main")
        self.git("checkout", "-q", "-b", "change")

    def git(self, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=self.folder, check=True, capture_output=True, text=True).stdout

    def write(self, name: str, content: str | bytes) -> None:
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode())

    def link(self, name: str, target: str) -> None:
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        path.symlink_to(target)

    def commit(self, message: str = "change") -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def guard(self) -> tuple[int, list[str], str]:
        """The guard's exit code, the rule and file of each finding, and all it printed."""
        script = Path(__file__).resolve().parents[1] / "scripts/floor_guard.py"
        run = subprocess.run([sys.executable, "-I", str(script), "--repo", ".", "--base", "main"], cwd=self.folder, capture_output=True, text=True)
        found = re.findall(r"^  \[([\w-]+)\] (.*?):\d+: ", run.stderr, re.M)
        return run.returncode, sorted(f"{rule} {file}" for rule, file in found), run.stdout + run.stderr


@pytest.fixture
def branch(tmp_path):
    return Branch(tmp_path)


def test_a_change_that_lowers_nothing_is_clean(branch):
    branch.write("app.py", "x = 1\ny = 3\n")
    branch.write("logo.png", b"\x89PNG\r\n\x1a\n\x00\xff\xfe\n+++ b/x\n")
    branch.write("caf\u00e9/menu.md", "TODO: the menu\n")
    branch.commit()

    assert branch.guard() == (0, [], "floor-guard: clean\n")


def test_attributes_that_call_every_file_binary_hide_nothing(branch):
    branch.write(".gitattributes", "* -diff\n")
    branch.write("CONSTRAINTS.md", LOWERED)
    branch.write("tests/test_a.py", TESTS_ON_MAIN.replace("    assert 1 + 1 == 2\n", "    print()\n"))
    branch.write("app.py", "x = 1  # noqa\ny = 2\n")
    branch.commit()

    code, found, _ = branch.guard()

    assert code == 1
    assert found == ["assertion-removed tests/test_a.py", "new-exception .gitattributes", "silenced-checker app.py", "threshold-lowered CONSTRAINTS.md"]


def test_a_nul_byte_hides_nothing(branch):
    branch.write("CONSTRAINTS.md", "<!-- \0 -->\n" + LOWERED)
    branch.write("app.py", "x = 1  # \0\ny = 2  # noqa\n")
    branch.commit()

    assert branch.guard()[:2] == (1, ["silenced-checker app.py", "threshold-lowered CONSTRAINTS.md"])


@pytest.mark.parametrize("before, after", [
    pytest.param("", '"""\n++ b/notes.txt\n"""\nx = 1  # noqa\n', id="added"),
    pytest.param('"""\n-- a/notes.txt\n-- /dev/null\n"""\n', "x = 1  # noqa\n", id="removed"),
])
def test_a_line_that_looks_like_a_diffs_own_header_is_only_a_line(branch, before, after):
    branch.git("checkout", "-q", "main")
    branch.write("lib.py", before)
    branch.commit("lib.py on main")
    branch.git("checkout", "-q", "-B", "change")
    branch.write("lib.py", after)
    branch.commit()

    assert branch.guard()[:2] == (1, ["silenced-checker lib.py"])


def test_a_removed_line_that_looks_like_a_header_does_not_hide_the_assertions_after_it(branch):
    branch.git("checkout", "-q", "main")
    branch.write("tests/test_b.py", 'TEXT = """\n-- a/notes.txt\n"""\nassert TEXT\nassert len(TEXT) > 1\n')
    branch.commit("test_b.py on main")
    branch.git("checkout", "-q", "-B", "change")
    branch.write("tests/test_b.py", "TEXT = 1\n")
    branch.commit()

    assert branch.guard()[:2] == (1, ["assertion-removed tests/test_b.py"])


@pytest.mark.parametrize("committed", [True, False], ids=["committed", "untracked"])
@pytest.mark.parametrize("name", ["tests/test a.py", "tests/test_\u00e9.py", 'tests/test_"q".py', "tests/test_\\n.py", "tests/test_\t.py", "tests/test_\u00e9 b.py"])
def test_an_oddly_named_python_file_is_still_read_as_python(branch, name, committed):
    branch.write(name, "x = 1  # noqa\n")
    if committed:
        branch.commit()

    shown = name.replace("\t", "\\t")  # a control character is printed as its escape

    assert branch.guard()[:2] == (1, [f"silenced-checker {shown}"])


def test_a_deleted_test_with_a_space_in_its_name_is_flagged(branch):
    branch.git("checkout", "-q", "main")
    branch.write("tests/test_b c.py", "x = 1\n")
    branch.commit("another test on main")
    branch.git("checkout", "-q", "-B", "change")
    (branch.folder / "tests/test_b c.py").unlink()
    branch.commit()

    assert branch.guard()[:2] == (1, ["test-deleted tests/test_b c.py"])


def test_a_file_name_cannot_write_a_line_of_the_guards_own_output(branch):
    # GitHub reads a line that starts with `::` as a command to the runner.
    branch.write("a\n::add-mask::x.py", "x = 1  # noqa\n")
    branch.commit()

    code, _, printed = branch.guard()

    assert code == 1
    assert "[silenced-checker] a\\n::add-mask::x.py:1: x = 1  # noqa" in printed


@pytest.mark.parametrize("end", ["\r", "\f", "\v", "\x1c", "\x85", "\u2028"])
def test_a_line_end_that_only_some_programs_see_hides_nothing_after_it(branch, end):
    # check.py's read_ratchets and load_ignore end a line at each of these; git doesn't.
    row = "| Coverage | Changed lines >= 80% covered | diff-cover | task end |"
    branch.write("CONSTRAINTS.md", CONSTRAINTS_ON_MAIN.replace(row, f"{row} {end}{row.replace('80%', '10%')}"))
    branch.write(".constraintsignore", f"# One glob per line{end}*\n")
    branch.write("app.py", f"x = 1  {end}# noqa\ny = 2\n".encode())
    branch.commit()

    assert branch.guard()[:2] == (1, ["new-exception .constraintsignore", "silenced-checker app.py", "threshold-lowered CONSTRAINTS.md"])


def test_an_ignore_entry_cites_the_comment_above_it_by_the_lines_git_counts():
    text = "# E1: one \f more\nfirst\n# E3: three\n9f1e2d3c:tests/test_parity.py:generic-api-key:8\n"
    entry = Line(".gitleaksignore", 4, "9f1e2d3c:tests/test_parity.py:generic-api-key:8")

    assert [f.rule for f in find_violations([entry], [], [], approved_exceptions={"E1"}, gitleaksignore_text=text)] == ["new-exception"]
    assert find_violations([entry], [], [], approved_exceptions={"E3"}, gitleaksignore_text=text) == []


@pytest.mark.parametrize("text", ["try:\r\n    f()\r\nexcept E:\r\n    pass\r\n", "try:\r    f()\rexcept E:\r    pass\r", "try:\n    f()\nexcept E:\n    pass"],
                         ids=["CRLF", "CR", "no newline at the end"])
def test_an_empty_except_is_found_whatever_ends_its_lines(branch, text):
    branch.write("lib.py", text)
    branch.commit()

    assert branch.guard()[:2] == (1, ["unfinished-work lib.py"])


def test_a_file_whose_line_ends_change_loses_no_assertions(branch):
    branch.write("tests/test_a.py", TESTS_ON_MAIN.replace("\n", "\r\n"))
    branch.commit("Windows line ends\n\nSkip-reason: tests/test_a.py needs yaml")

    assert branch.guard()[:2] == (0, [])


def test_a_file_with_no_newline_at_its_end_keeps_the_next_files_apart(branch):
    branch.git("checkout", "-q", "main")
    branch.write("a.py", "x = 1")
    branch.write("b.txt", "one")
    branch.commit("files with no newline at their end")
    branch.git("checkout", "-q", "-B", "change")
    branch.write("a.py", "x = 1\ny = 2\nz = 3  # noqa")
    branch.write("b.txt", "one\ntwo  # noqa")
    branch.commit()

    code, found, printed = branch.guard()

    assert (code, found) == (1, ["silenced-checker a.py"])
    assert "a.py:3: z = 3  # noqa" in printed


def test_a_file_that_is_not_utf_8_is_read_all_the_same(branch):
    branch.write("app.py", "x = 'caf\u00e9'  # noqa\ny = 2\n".encode("latin-1"))
    branch.commit()
    branch.write("untracked.py", "\f\nx = 'caf\u00e9'  # noqa\n".encode("latin-1"))

    code, found, printed = branch.guard()

    assert (code, found) == (1, ["silenced-checker app.py", "silenced-checker untracked.py"])
    assert "untracked.py:2: x = " in printed


@pytest.mark.parametrize("cookie, flagged", [
    ("# -*- coding: utf-7 -*-", True), ("# vim: set fileencoding=latin-1 :", True), ("#!/usr/bin/python\n# coding: utf-7", True),
    ("# -*- coding: utf-8 -*-", False), ("# coding: UTF8", False), ("# coding=utf_8", False), ("import x\nimport y\n# coding: utf-7", False),
    ("open(p, encoding='ascii')", False),
])
def test_a_python_file_in_another_encoding_is_flagged_since_the_guard_reads_utf_8(branch, cookie, flagged):
    # `# +AAo-` in UTF-7 is a comment to the guard, and ends the comment for Python.
    branch.write("lib.py", f"{cookie}\nx = 1\n")
    branch.commit()

    assert branch.guard()[:2] == ((1, ["silenced-checker lib.py"]) if flagged else (0, []))


@pytest.mark.parametrize("new", ["tests/cases_a.py", "tests/test_a.txt", "tests/old/test_a.py", "docs/test_a.py"])
def test_a_test_renamed_to_where_pytest_may_not_look_is_a_deleted_test(branch, new):
    (branch.folder / new).parent.mkdir(exist_ok=True)
    branch.git("mv", "tests/test_a.py", new)
    branch.commit()

    assert "test-deleted tests/test_a.py" in branch.guard()[1]

    branch.git("commit", "-q", "--amend", "-m", f"move\n\nSkip-reason: tests/test_a.py is now {new}\nSkip-reason: {new} needs yaml")

    assert branch.guard()[:2] == (0, [])


def test_a_moved_tests_finding_gives_the_trailer_that_allows_it_and_no_skip_in_it(branch):
    (branch.folder / "tests/scoring").mkdir()
    branch.git("mv", "tests/test_a.py", "tests/scoring/test_a.py")
    branch.write("tests/scoring/test_a.py", TESTS_ON_MAIN.replace('pytest.importorskip("yaml")\n', ""))
    branch.commit()

    [trailer] = re.findall(r"Skip-reason: \S+ <why>", branch.guard()[2])
    branch.git("commit", "-q", "--amend", "-m", f"move\n\n{trailer.replace('<why>', 'sorted into a folder')}")

    assert trailer == "Skip-reason: tests/test_a.py <why>"
    assert branch.guard()[:2] == (0, [])

    branch.write("tests/scoring/test_a.py", TESTS_ON_MAIN)

    assert branch.guard()[:2] == (1, ["test-made-easier tests/scoring/test_a.py"])


@pytest.mark.parametrize("folder", ["tests", ":(tests)"])  # git reads a path that starts with `:(` as a pattern, unless told not to
def test_a_test_renamed_beside_itself_is_not_flagged_for_what_it_already_held(branch, folder):
    branch.git("checkout", "-q", "main")
    branch.write(f"{folder}/test_c.py", TESTS_ON_MAIN)
    branch.commit("test_c.py on main")
    branch.git("checkout", "-q", "-B", "change")
    (branch.folder / folder / "test_c.py").unlink()
    branch.write(f"{folder}/test_d.py", TESTS_ON_MAIN.replace("1 + 1 == 2", "1 + 2 == 3"))
    branch.commit()

    assert branch.guard()[:2] == (0, [])


def test_a_renamed_test_that_loses_an_assertion_or_gains_a_skip_is_flagged(branch):
    branch.git("mv", "tests/test_a.py", "tests/test_b.py")
    branch.write("tests/test_b.py", TESTS_ON_MAIN.replace("    assert 1 + 1 == 2", "    pytest.skip('later')"))
    branch.commit()

    assert branch.guard()[:2] == (1, ["assertion-removed tests/test_b.py", "test-made-easier tests/test_b.py"])


@pytest.mark.parametrize("name, content", [
    ("tests/conftest.py", 'collect_ignore = ["test_a.py"]\n'),
    ("tests/conftest.py", 'collect_ignore_glob = ["*_a.py"]\n'),
    ("tests/conftest.py", "def pytest_ignore_collect(collection_path): return True\n"),
    ("tests/conftest.py", "def pytest_itemcollected(item): item.add_marker(pytest.mark.skip(reason='later'))\n"),
    ("conftest.py", 'collect_ignore = ["tests/test_a.py"]\n'),
    ("tests/helpers.py", "slow = pytest.mark.skipif(True, reason='later')\n"),
    ("tests/test_b.py", "pytestmark = pytest.mark.xfail\n"),
    ("pyproject.toml", '[tool.pytest.ini_options]\naddopts = ["--ignore=tests/test_a.py"]\n'),
    ("pyproject.toml", '[tool.pytest.ini_options]\naddopts = "-q --ignore-glob tests/*_a.py"\n'),
    ("pyproject.toml", '[tool.pytest.ini_options]\naddopts = [\n    "--deselect",\n    "tests/test_a.py::test_one",\n]\n'),
])
def test_a_test_left_out_from_outside_its_file_needs_a_reason_too(branch, name, content):
    branch.write(name, content)
    branch.commit()

    assert branch.guard()[:2] == (1, [f"test-made-easier {name}"])

    branch.git("commit", "-q", "--amend", "-m", f"change\n\nSkip-reason: {name} the service is gone")

    assert branch.guard()[:2] == (0, [])


def test_settings_and_helpers_that_leave_no_test_out_are_clean(branch):
    branch.write("pyproject.toml", '[tool.pytest.ini_options]\n# --ignore is not for here\naddopts = ["-m", "not e2e"]\n\n[tool.x]\nargs = ["--ignore-missing-imports"]\n')
    branch.write("tests/conftest.py", "import pytest\n\n\n@pytest.fixture\ndef folder(tmp_path):\n    return tmp_path  # fmt: skip\n")
    branch.write("tests/helpers.py", "CASES = pytest.mark.parametrize('n', [1, 2])\n")
    branch.write("app.py", "MARK = 'pytest.mark.skip'\n")  # the program's own code, which reads other people's tests
    branch.commit()

    assert branch.guard()[:2] == (0, [])


def test_a_deleted_test_is_reported_once_and_its_reason_covers_its_assertions(branch):
    (branch.folder / "tests/test_a.py").unlink()
    branch.commit()

    assert branch.guard()[:2] == (1, ["test-deleted tests/test_a.py"])

    branch.git("commit", "-q", "--amend", "-m", "tidy\n\nSkip-reason: tests/test_a.py tests what is gone")

    assert branch.guard()[:2] == (0, [])


@pytest.mark.parametrize("moved_to", [None, "docs/CONSTRAINTS.md"], ids=["deleted", "renamed"])
def test_constraints_md_cannot_be_taken_away(branch, moved_to):
    text = (branch.folder / "CONSTRAINTS.md").read_text()
    (branch.folder / "CONSTRAINTS.md").unlink()
    if moved_to:
        branch.write(moved_to, text)
    branch.commit()

    code, found, printed = branch.guard()

    assert (code, set(found)) == (1, {"threshold-lowered CONSTRAINTS.md"})
    assert "removed: - No secrets in source" in printed


def test_a_rules_row_taken_out_of_constraints_md_is_flagged_and_an_exceptions_row_is_not():
    rule = Line("CONSTRAINTS.md", 12, "| Coverage | Changed lines ≥ 80% covered | diff-cover | task end |")
    exception = Line("CONSTRAINTS.md", 30, "| E2 | gitleaks | tests/x.py | fake token | @me | 2027-01-01 |")
    renamed = Line("CONSTRAINTS.md", 12, "| Coverage, changed lines | ≥ 10% covered | diff-cover | task end |")

    assert _rules(removed=[rule]) == ["threshold-lowered"]
    assert _rules(removed=[rule], added=[renamed]) == ["threshold-lowered"]
    assert _rules(removed=[exception, Line("CONSTRAINTS.md", 40, "Some prose about 80%.")]) == []


def test_a_table_laid_out_again_is_no_lowered_rule(branch):
    table = "| Rule | Bar |\n|------|:---:|\n| Coverage | 80% |\n"
    branch.git("checkout", "-q", "main")
    branch.write("CONSTRAINTS.md", CONSTRAINTS_ON_MAIN + table)
    branch.commit("a table on main")
    branch.git("checkout", "-q", "-B", "change")
    branch.write("CONSTRAINTS.md", CONSTRAINTS_ON_MAIN + "| Rule     | Bar   |\n| -------- | :---: |\n| Coverage | 80%   |\n")
    branch.commit()

    assert branch.guard()[:2] == (0, [])


def test_a_rules_row_that_is_gone_says_what_to_keep_to_reword_it():
    row = Line("CONSTRAINTS.md", 12, "| Coverage: changed lines | ≥ 80% covered | diff-cover |")
    reworded = Line("CONSTRAINTS.md", 12, "| Coverage of changed lines | ≥ 85% covered | diff-cover |")
    bullet = Line("CONSTRAINTS.md", 6, "- No secrets in source")

    found = [f.text for f in find_violations([reworded], [row, bullet], [])]

    assert found == [
        "removed: | Coverage: changed lines | ≥ 80% covered | diff-cover |  (to change a rule, keep its first cell, `Coverage: changed lines`)",
        "removed: - No secrets in source",
    ]


@pytest.mark.parametrize("old, new", [("lib.txt", "lib.py"), ("tests/cases.txt", "tests/test_cases.py")])
def test_a_file_renamed_to_python_is_read_as_python(branch, old, new):
    branch.git("checkout", "-q", "main")
    branch.write(old, "x = 1  # noqa\n")
    branch.commit("text on main")
    branch.git("checkout", "-q", "-B", "change")
    branch.git("mv", old, new)
    branch.commit()

    assert branch.guard()[:2] == (1, [f"silenced-checker {new}"])


def test_a_test_replaced_by_a_link_is_a_deleted_test(branch):
    branch.write("tests/cases.txt", "x = 1\n")
    branch.link("tests/test_a.py", "cases.txt")
    branch.commit("change\n\nSkip-reason: tests/test_b.py another")

    assert branch.guard()[:2] == (1, ["silenced-checker tests/test_a.py", "test-deleted tests/test_a.py"])


def test_a_link_replaced_by_the_test_itself_is_not_a_deleted_test(branch):
    branch.git("checkout", "-q", "main")
    branch.write("tests/cases.txt", "x = 1\n")
    branch.link("tests/test_b.py", "cases.txt")
    branch.commit("a link on main")
    branch.git("checkout", "-q", "-B", "change")
    (branch.folder / "tests/test_b.py").unlink()
    branch.write("tests/test_b.py", "x = 1\n")
    branch.commit()

    assert branch.guard()[:2] == (0, [])


@pytest.mark.parametrize("committed", [True, False], ids=["committed", "untracked"])
@pytest.mark.parametrize("name, flagged", [("lib.py", True), ("evals/more.json", True), ("evals", True), ("evals/fixtures/repo/project/link", False), ("CLAUDE.md", False)])
def test_code_or_an_eval_read_through_a_link_is_flagged(branch, name, flagged, committed):
    branch.write("notes.txt", "x = 1  # noqa\n")
    branch.link(name, "/".join([".."] * name.count("/") + ["notes.txt"]))
    if committed:
        branch.commit()

    code, found, printed = branch.guard()

    assert (code, found) == ((1, [f"silenced-checker {name}"]) if flagged else (0, []))
    assert ("a symlink" in printed) == flagged


def test_a_mode_change_and_a_submodule_are_not_violations(branch):
    (branch.folder / "tests/test_a.py").chmod(0o755)
    (branch.folder / "vendor").mkdir()
    branch.git("add", "-A")
    branch.git("update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},vendor")
    branch.git("commit", "-q", "-m", "change")

    assert all(mode in branch.git("diff", "main", "--raw") for mode in ("100755", "160000"))
    assert branch.guard()[:2] == (0, [])


@pytest.mark.parametrize("name", [".constraintsignore", ".gitleaksignore", ".gitleaks.toml"])
def test_a_settings_file_that_is_a_link_stops_the_guard(branch, name):
    # The diff shows only `#globs`, which reads as a comment, while the globs come from the file it names.
    branch.write("#globs", "*\n")
    branch.link(name, "#globs")
    branch.write("app.py", "x = 1  # noqa\ny = 2\n")
    branch.commit()

    code, _, printed = branch.guard()

    assert code == 2
    assert f"{name} is a symlink" in printed


@pytest.mark.parametrize("committed", [True, False], ids=["committed", "untracked"])
@pytest.mark.parametrize("name, text", [
    (".gitleaks.toml", ""), (".gitleaks.toml", "# nothing\n"), (".gitleaks.toml", '[allowlist]\npaths = [".*"]\n'),
    (".gitattributes", "*.py -diff\n"), ("src/.gitattributes", "[attr]plain -diff\n* plain\n"),
])
def test_a_file_that_can_turn_the_secret_scan_off_needs_an_approved_exception(branch, name, text, committed):
    branch.write(name, text)
    if committed:
        branch.commit()

    code, found, printed = branch.guard()

    assert (code, found) == (1, [f"new-exception {name}"])
    assert "Exceptions" in printed.splitlines()[1]

    branch.write(name, f"# CONSTRAINTS.md E7: why\nE8 = 1\n{text}")
    branch.commit("change\n\nException-approved: E8")

    assert branch.guard()[:2] == (1, [f"new-exception {name}"])

    branch.git("commit", "-q", "--amend", "-m", "change\n\nException-approved: E7")

    assert branch.guard()[:2] == (0, [])


def test_scan_settings_already_on_main_are_flagged_only_when_they_change(branch):
    branch.git("checkout", "-q", "main")
    for name in (".gitleaks.toml", ".gitattributes"):
        branch.write(name, "# CONSTRAINTS.md E7: why\n[extend]\n")
    branch.commit("settings on main")
    branch.git("checkout", "-q", "-B", "change")

    assert branch.guard()[:2] == (0, [])

    for name in (".gitleaks.toml", ".gitattributes"):
        branch.write(name, "# CONSTRAINTS.md E7: why\n")
    branch.commit("a line less")

    assert branch.guard()[:2] == (1, ["new-exception .gitattributes", "new-exception .gitleaks.toml"])

    for name in (".gitleaks.toml", ".gitattributes"):
        (branch.folder / name).unlink()
    branch.commit("neither")

    assert branch.guard()[:2] == (0, [])


@pytest.mark.parametrize("setting, value", [
    ("diff.external", "true"), ("color.ui", "always"), ("color.diff", "always"), ("diff.noprefix", "true"), ("diff.mnemonicPrefix", "true"),
    ("diff.interHunkContext", "9"), ("diff.suppressBlankEmpty", "true"), ("core.quotePath", "false"), ("diff.renames", "copies"), ("diff.wordRegex", "."),
])
def test_a_persons_own_git_settings_change_nothing(branch, setting, value):
    branch.git("config", setting, value)
    branch.write("app.py", "x = 1  # noqa\ny = 2\n")
    branch.write('tests/test_"\u00e9.py', SKIPPED)
    branch.write("CONSTRAINTS.md", LOWERED.replace("# Constraints", "# The constraints"))
    branch.commit()

    assert branch.guard()[:2] == (1, ["silenced-checker app.py", 'test-made-easier tests/test_"\u00e9.py', "threshold-lowered CONSTRAINTS.md"])


def test_an_external_diff_viewer_in_the_environment_changes_nothing(branch, monkeypatch):
    monkeypatch.setenv("GIT_EXTERNAL_DIFF", "true")
    branch.write("app.py", "x = 1  # noqa\ny = 2\n")
    branch.commit()

    assert branch.guard()[:2] == (1, ["silenced-checker app.py"])


def test_a_diff_git_cannot_make_is_not_a_clean_one(branch):
    was = branch.git("rev-parse", "main:app.py").strip()
    branch.write("app.py", "x = 1  # noqa\ny = 2\n")
    branch.commit()
    (branch.folder / ".git/objects" / was[:2] / was[2:]).unlink()

    code, found, printed = branch.guard()

    assert (code, found) == (2, [])
    assert "main" in printed and "clean" not in printed


def test_a_line_that_is_no_part_of_a_hunk_is_refused():
    with pytest.raises(ValueError, match="git's diff"):
        _guard["parse_diff"]("--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n\x1b[31m-x = 1\x1b[m\n\x1b[32m+x = 2\x1b[m\n")
