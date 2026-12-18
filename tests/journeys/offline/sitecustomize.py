"""Loaded by each journey's child Python (PYTHONPATH), before `whitney` runs.

It sends `whitney run`'s claude-code key check to a closed local port, as
tests/conftest.py does in-process, so a journey's made-up key never reaches
the Anthropic API. Nothing answers there, so the check lets the run go on.
"""

from whitney import claude_code

claude_code.KEY_CHECK_URL = "http://127.0.0.1:9/v1/models"
