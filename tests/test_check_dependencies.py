"""What scripts/check.py makes of osv-scanner's answer about the installed packages. osv-scanner itself isn't run."""

import subprocess
from datetime import date
from pathlib import Path
from runpy import run_path

import pytest

_check = run_path(str(Path(__file__).resolve().parents[1] / "scripts/check.py"))


def _summary(critical=0, high=0, medium=0, low=0, unknown=0, advisory="GHSA-aaaa-bbbb-cccc") -> str:
    """What osv-scanner 2.8.1 prints for these counts, cut to the lines that matter."""
    total = critical + high + medium + low + unknown
    counts = f"({critical} Critical, {high} High, {medium} Medium, {low} Low, {unknown} Unknown)"
    return f"Total 1 package affected by {total} known vulnerabilities {counts} from 1 ecosystem.\n| https://osv.dev/{advisory} |      | PyPI | x | 1 |\n"


def _dependencies(output: str, code: int = 1) -> tuple[str, str]:
    """The outcome and detail of the dependency check when osv-scanner prints `output` and exits with `code`."""
    checks = _check["Checks"](
        "main", date(2026, 12, 26), run=lambda command: subprocess.CompletedProcess(command, code, output, "no network"))
    checks.dependencies()
    [(name, outcome, detail)] = checks.results
    assert name.startswith("dependency vulnerabilities")
    return outcome, detail


def test_a_package_osv_lists_as_malware_fails_the_dependency_scan():
    # Most have no score, so osv-scanner counts them as Unknown.
    assert _dependencies(_summary(unknown=1, advisory="MAL-2025-47454")) == ("FAIL", "1 found, malware: MAL-2025-47454")
    assert _dependencies(_summary(low=1, advisory="MAL-2025-47454"))[0] == "FAIL"


@pytest.mark.parametrize("counts, detail", [
    ({"critical": 1}, "1 found"), ({"high": 2}, "2 found"), ({"critical": 1, "high": 2, "medium": 4, "low": 8}, "3 found"),
    ({"unknown": 3}, "3 found (3 with no severity, which can hide a high one)"),
    ({"critical": 1, "high": 1, "unknown": 1}, "3 found (1 with no severity, which can hide a high one)"),
])
def test_an_advisory_at_high_or_above_or_with_no_severity_fails_the_dependency_scan(counts, detail):
    assert _dependencies(_summary(**counts)) == ("FAIL", detail)


def test_advisories_below_high_pass_the_dependency_scan():
    assert _dependencies(_summary(medium=1, low=2)) == ("pass", "none")
    assert _dependencies("No issues found\n", code=0) == ("pass", "none")


def test_a_summary_check_py_cannot_read_is_an_error_not_a_pass():
    outcome, detail = _dependencies("1 vulnerable package: 1 critical\n")

    assert outcome == "ERROR"
    assert "osv-scanner found vulnerabilities" in detail
    assert _dependencies("", code=127) == ("ERROR", "no network")
