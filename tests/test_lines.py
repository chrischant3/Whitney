"""split_lines: text cut where its writer ended a line, whatever other characters are in it."""

import pytest

from whitney.lines import split_lines

# What str.splitlines also ends a line at: vertical tab, form feed, U+001C to U+001E, U+0085, U+2028 and U+2029.
ODD = "\v\f\x1c\x1d\x1e\x85\u2028\u2029"


@pytest.mark.parametrize("text, lines", [
    ("", []),
    ("a", ["a"]),
    ("a\n", ["a"]),
    ("a\nb", ["a", "b"]),
    ("a\r\nb\r\n", ["a", "b"]),
    ("\n\na\n", ["", "", "a"]),
    ("a\rb\n", ["a\rb"]),  # a carriage return on its own, as a progress bar prints
    ("a\r\r\nb\r", ["a\r", "b"]),  # only the one that ends the line goes
    (f"a{ODD}b\n{ODD}\n", [f"a{ODD}b", ODD]),
])
def test_only_a_newline_ends_a_line(text, lines):
    assert split_lines(text) == lines


@pytest.mark.parametrize("text", ["", "a", "a\n", "a\r\nb", f"\na{ODD}\rb\r\n\n"])
def test_lines_kept_with_their_ends_join_up_to_the_text(text):
    kept = split_lines(text, keepends=True)

    assert "".join(kept) == text
    assert [line.removesuffix("\n").removesuffix("\r") for line in kept] == split_lines(text)
