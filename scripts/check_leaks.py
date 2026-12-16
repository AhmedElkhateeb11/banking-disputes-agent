"""Fail if a held-out eval case appears in anything the model can learn from."""

import json
import re
import sys
from pathlib import Path
from typing import Any

SEARCHED = ("prompts", "data/exemplars")
MIN_TEXT_LENGTH = 20  # shorter messages such as "Yes, please" match by accident


def normalise(text: str) -> str:
    return re.sub(r"\s+", " ", text).casefold().strip()


def load_cases(folder: Path) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    for path in sorted(folder.rglob("*.json")):
        cases.append(json.loads(path.read_text(encoding="utf-8")))
    for path in sorted(folder.rglob("*.jsonl")):
        cases += [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return cases


def find_leaks(root: Path) -> list[str]:
    heldout = [case for case in load_cases(root / "evals" / "cases") if case["split"] == "heldout"]
    leaks: list[str] = []
    for folder in SEARCHED:
        for path in sorted(p for p in (root / folder).rglob("*") if p.is_file()):
            raw = path.read_text(encoding="utf-8")
            # JSON files store quotes and newlines escaped, so check the decoded form as well.
            content = normalise(raw) + " " + normalise(raw.replace('\\"', '"').replace("\\n", " "))
            for case in heldout:
                texts = [normalise(turn.get("content", "")) for turn in case.get("conversation", [])]
                if re.search(rf"\b{re.escape(case['id'].casefold())}\b", content):
                    leaks.append(f"{path.relative_to(root).as_posix()}: contains held-out ID {case['id']}")
                if any(len(text) >= MIN_TEXT_LENGTH and text in content for text in texts):
                    leaks.append(f"{path.relative_to(root).as_posix()}: contains text of {case['id']}")
    return leaks


def main() -> int:
    leaks = find_leaks(Path(__file__).resolve().parent.parent)
    print("\n".join(leaks) or "No held-out cases found in prompts or exemplars.")
    return 1 if leaks else 0


if __name__ == "__main__":
    sys.exit(main())
