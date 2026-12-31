"""Whitney's code can be read by Python 3.11, the oldest that pyproject.toml allows, whichever Python runs these tests.

CI also runs the suite on 3.11 (`.github/workflows/checks.yml`). These find the same fault on the newer Python that
most work is done on, before it gets there: an f-string that needs 3.12 once stopped `whitney` from starting.
"""

import ast
import io
import tokenize
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
# One test per file, since mutmut's copy of src/ is about 40 times the size and its tests have 30 seconds each.
SOURCES = sorted(path for folder in ("src", "scripts") for path in (ROOT / folder).rglob("*.py"))


def refused_lines(source: str) -> list[int]:
    """The lines of `source` that Python 3.11 can't read, for one of the usual reasons.

    `feature_version` finds newer syntax, such as a `type` statement, but not an f-string that needs 3.12 (PEP 701).
    In 3.11, what is inside an f-string's braces can't hold a comment, a backslash, the f-string's own quotes or,
    unless those are triple, a line break. On 3.11 itself, `ast.parse` refuses these too. Rarer faults, such as a
    line continued with a backslash inside the braces, are left to CI's run on 3.11.
    """
    try:
        ast.parse(source, feature_version=(3, 11))
    except SyntaxError as error:
        return [error.lineno]
    lines, quotes = [], []  # quotes: those of each f-string the token is in, outermost first
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        kind, text = tokenize.tok_name[token.type], token.string
        if kind == "FSTRING_END":
            quotes.pop()
        # An f-string's own text isn't inside its braces, but it is inside those of an f-string around it.
        for quote in quotes[:-1] if kind == "FSTRING_MIDDLE" else quotes:
            if kind == "COMMENT" or "\\" in text or quote in text or (len(quote) == 1 and "\n" in text):
                lines.append(token.start[0])
        if kind == "FSTRING_START":
            quotes.append(text.lstrip("frFR"))
    return lines


@pytest.mark.parametrize("path", SOURCES, ids=lambda path: path.relative_to(ROOT).as_posix())
def test_python_3_11_can_read_the_file(path):
    assert refused_lines(path.read_text(encoding="utf-8")) == []


def test_both_folders_have_files_to_read():
    assert {path.relative_to(ROOT).parts[0] for path in SOURCES} == {"src", "scripts"}


@pytest.mark.parametrize("source", [
    '''f"`{name.replace('`', "'")}`"''',
    '''rf"{f'say "{name}"'}"''',
    r'''f"{'\n'.join(names)}"''',
    'f"""{\n    name  # whose\n}"""',
    'f"{\n    name\n}"',
    "type Name = str",
])
def test_code_that_needs_a_newer_python_is_found(source):
    assert refused_lines(source)


@pytest.mark.parametrize("source", [
    '''f"{name.replace('#', '')}\\n # {{'{names['a']}'}}" + "it's"''',
    'f"""{\n    names["a"]\n}"""',
])
def test_an_f_string_that_3_11_can_read_is_not(source):
    assert refused_lines(source) == []
