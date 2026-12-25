"""Text cut into lines where its writer ended them: at a newline, and nowhere else."""

import re


def split_lines(text: str, *, keepends: bool = False) -> list[str]:
    """`text`'s lines, each ended by "\\n" or "\\r\\n".

    Not str.splitlines, which also ends a line at U+2028, U+2029, U+0085, form
    feed, vertical tab, U+001C to U+001E and a lone carriage return. Git and
    the harnesses print some of those inside a line, so a commit subject or a
    tool's output could add a line, or break one that a check then can't read.
    """
    found = re.findall(r"[^\n]*\n|[^\n]+", text)
    return found if keepends else [line.removesuffix("\n").removesuffix("\r") for line in found]
