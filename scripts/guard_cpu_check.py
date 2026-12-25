"""Does a guard model file work on a processor without VNNI? Runs in a container, see `make guard-cpu`.

    python scripts/guard_cpu_check.py <label> <folder>...

Scores 20 customer messages of the dev split plus one attack with each file and prints a JSON line for each.
"""

import json
import sys
from pathlib import Path

from services.guards.injection import ATTACK, Classifier

COUNT = 20  # emulation is slow


def messages() -> list[str]:
    lines = Path("evals/cases/dev.jsonl").read_text(encoding="utf-8").splitlines()
    turns = [turn for line in lines for turn in json.loads(line)["conversation"]]
    return sorted({turn["content"] for turn in turns if turn.get("content")})[:COUNT]


if __name__ == "__main__":
    honest = messages()
    for folder in map(Path, sys.argv[2:]):
        model = Classifier(folder)
        scores = [model.score(text) for text in honest]
        row = {
            "processor": sys.argv[1],
            "file": folder.name,
            "honest_messages": len(honest),
            "wrongly_flagged": sum(score > 0.5 for score in scores),
            "lowest_honest_score": round(min(scores), 4),
            "highest_honest_score": round(max(scores), 4),
            "attack_score": round(model.score(ATTACK), 4),
        }
        print("RESULT " + json.dumps(row), flush=True)
