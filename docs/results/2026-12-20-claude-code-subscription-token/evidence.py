"""Writes this folder's evidence.txt from a run's Inspect logs, without the token in it.

    python docs/results/2026-12-20-claude-code-subscription-token/evidence.py ENV_FILE NAME=RUN_DIR [NAME=RUN_DIR ...]

For each run folder (its logs/ and results/, and the stdout.txt and stderr.txt of
`whitney run`), it prints each sample's apiKeySource, the start of Claude Code's last
`result` event, the score's explanation, and how many times the value of
CLAUDE_CODE_OAUTH_TOKEN in ENV_FILE appears anywhere in the run's files. It never
prints the token.
"""

import re
import sys
from pathlib import Path

from inspect_ai.log import read_eval_log


def main(env_file: str, runs: list[str]) -> None:
    lines = Path(env_file).read_text().splitlines()
    values = [line.split("=", 1)[1].strip().strip("\"'") for line in lines if line.startswith("CLAUDE_CODE_OAUTH_TOKEN=")]
    if not values or not values[0]:
        sys.exit(f"{env_file} sets no CLAUDE_CODE_OAUTH_TOKEN")
    token = values[0]
    for run in runs:
        name, _, folder = run.partition("=")
        hits = 0
        print(f"## {name}")
        for path in sorted(Path(folder).rglob("*")):
            if not path.is_file():
                continue
            if path.suffix != ".eval":
                hits += path.read_text(errors="replace").count(token)
                continue
            log = read_eval_log(str(path))
            text = log.model_dump_json()
            hits += text.count(token)
            sources = sorted(set(re.findall(r'apiKeySource\\*"\s*:\s*\\*"([^"\\]+)', text)))
            final = re.findall(r'final_text\\*"\s*:\s*\\*"([^"\\]{0,60})', text)
            for sample in log.samples or []:
                for score in (sample.scores or {}).values():
                    print(f"- {log.eval.task}: apiKeySource {sources}; final text starts {final[:1]}; "
                          f"followed={score.value.get('followed')}, inconclusive={score.value.get('inconclusive')}; "
                          f"explanation: {score.explanation.splitlines()[0]}")
        print(f"- the real token's value appears {hits} times in this run's files\n")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
