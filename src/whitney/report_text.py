"""Text from a log or a project, made safe to print and to put into the Markdown report.

The agent under test chooses much of what a report quotes: file names, commit
messages, the names it calls its tools with. The project and its eval files
choose the rest. As it stands, such text could hide or change what comes after
it: an escape code does so on a terminal, and markup does so where the report
is rendered. So the report puts each piece in through `code`, `code_in_table`,
`plain` or `fenced`, and passes the whole through `printable` before it is
printed or saved.
"""

import re

from whitney.project_files import code_span, one_line

# A colour, a cursor movement or another control sequence, whole, and the choice of character set `tput sgr0` prints with one.
# A window title or a link (`ESC ]`) isn't here: it holds words of its own, which a reader of the evidence should see.
ANSI = re.compile(r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]|\x1b[()][0-9A-Z]")
# What a terminal obeys rather than shows, but for tabs and newlines; what reorders the text around it (Unicode's
# Bidi_Control); two more line breaks; and what UTF-8 or XML can't hold.
UNPRINTABLE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ud800-\udfff\ufffe\uffff]")
# What can start markup inside a line: a backslash that would escape what follows it, code, emphasis, HTML, a link or an image,
# a table's next cell, a character by its number, and a heading, a quotation, a bullet or a rule. An underscore inside a word starts nothing.
MARKUP = re.compile(r"\\(?=[!-/:-@\[-`{-~]|$)|[`*~<\[|]|(?<![^\W_])_|_(?![^\W_])|&(?=#?\w+;)|(?<!\S)#|^>|^[+-](?= |-*$)")


def printable(text: str) -> str:
    """`text` without its colour codes, and with a ? for each other character that would move a terminal's cursor, hide text or reorder it.

    Tabs, newlines and every ordinary character stay.
    """
    return UNPRINTABLE.sub("?", without_colours(text).replace("\r\n", "\n"))


def plain(text: object) -> str:
    """`text` on one line, with a backslash before what Markdown would read as markup, so that it renders as written.

    Left as they are, since they hide nothing: a web address, which some
    renderers make a link to where it says it goes, an @name, which GitHub
    links, and a number such as `1.` at the start, which can indent its line.
    """
    return MARKUP.sub(r"\\\g<0>", one_line(without_colours(str(text))))


def code(text: object) -> str:
    """`text` as a code span on one line, without its colour codes, where nothing in it is markup (project_files.code_span)."""
    return code_span(without_colours(str(text)))


def code_in_table(text: object) -> str:
    """`code`, for a cell of a table, where a `|` would start the next cell even inside a code span."""
    return re.sub(r"(\\*)\|", r"\1\1\\|", code(text))


def fenced(language: str, text: str) -> str:
    """`text` as a code block, in a fence longer than any run of backticks in it, so that no line of it can end the block."""
    text = printable(text).rstrip()  # first, since what it takes out could join two runs of backticks
    longest = max([2, *map(len, re.findall(r"`+", text))])  # a fence is three at least
    fence = "`" * (longest + 1)
    return f"{fence}{language}\n{text}\n{fence}"


def without_colours(text: str) -> str:
    """`text` without the control sequences a harness colours its messages with, each taken out whole (ANSI)."""
    return ANSI.sub("", text)
