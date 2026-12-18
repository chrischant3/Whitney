"""The names of the targets Whitney can evaluate, with no imports, so validation can use them cheaply.

whitney.targets builds each target's agent; it re-exports TARGETS and DEFAULT_TIMEOUT from here.
"""

TARGETS = ("kilo", "claude-code")
# Seconds an agent run may take when nothing sets a limit: the kilo and claude_code agents' own default.
DEFAULT_TIMEOUT = 300
