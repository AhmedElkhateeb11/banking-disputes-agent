"""How many of the clauses a case needs does the agent get to read? No model server and no database needed.

python -m scripts.case_recall --split train dev

Compares searching with the customer's own first message, with one long question per dispute type, and with
the short standard questions the agent really uses (config/policy_questions.yaml). The dispute type is the
true one: the agent searches again when it finds that the type is another one than planned.
"""

import argparse
import json
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from evals.run import ROOT, _git, load_cases
from evals.schema import EvalCase
from scripts.retrieval_eval import MemoryIndex
from services.agent.learning import searches
from services.retrieval.corpus import corpus
from services.retrieval.embedding import MODEL, prepare
from services.retrieval.ranking import ordered

# Code applies these itself: comparing with limits, and handing a case or a suspicious document to a person.
BY_CODE = ("DHP-1.", "DHP-11.", "DHP-8.1", "DHP-8.4")

SHOWN = 25  # the short questions together show about this many, so every way gets the same room


def needed(case: EvalCase) -> list[str]:
    return [c for c in case.expected_outcome.cited_clauses if not c.startswith(BY_CODE)]


def measure(cases: list[EvalCase], find: Callable[[EvalCase], set[str]]) -> dict[str, Any]:
    missed: Counter[str] = Counter()
    total = complete = shown = 0
    for case in cases:
        found, gold = find(case), needed(case)
        absent = [clause for clause in gold if clause not in found]
        missed.update(absent)
        total, shown, complete = total + len(gold), shown + len(found), complete + (not absent)
    return {
        "clause_recall": round(1 - missed.total() / total, 4),
        "cases_with_every_clause": round(complete / len(cases), 4),
        "clauses_shown": round(shown / len(cases), 1),
        "missed": dict(missed.most_common()),
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--split", nargs="+", choices=["train", "dev", "heldout"], default=["train", "dev"])
    args = parser.parse_args()
    prepare()
    index = MemoryIndex(corpus())

    def top(query: str, k: int) -> set[str]:
        return set(ordered(index.search(query)["hybrid"])[:k])

    def message(case: EvalCase) -> set[str]:
        return top(case.conversation[0].content[:500] or "dispute", SHOWN)

    def standard(case: EvalCase) -> list[dict[str, Any]]:
        return searches(case.expected_outcome.dispute_type)

    ways: dict[str, Callable[[EvalCase], set[str]]] = {
        "customer_message": message,
        "one_long_question": lambda c: top(". ".join(s["query"] for s in standard(c)), SHOWN),
        "short_standard_questions": lambda c: set().union(*(top(s["query"], s["k"]) for s in standard(c))),
    }
    cases = [case for split in args.split for case in load_cases(ROOT / f"evals/cases/{split}.jsonl")]
    now = datetime.now(UTC)
    report = {
        "git_sha": _git("rev-parse", "HEAD"),
        "uncommitted_changes": bool(_git("status", "--porcelain", "--untracked-files=no")),
        "dispute_type": "the correct one is given; the agent plans one and searches again if it changes",
        "clauses_shown_at_most": SHOWN,
        "created_at": now.isoformat(timespec="seconds"),
        "splits": args.split,
        "cases": len(cases),
        "model": MODEL,
        "seed": 0,
        "prompt_version": "none",
        "not_counted": BY_CODE,
        "results": {name: measure(cases, find) for name, find in ways.items()},
    }
    path = Path(ROOT / "results/retrieval") / f"{now:%Y%m%dT%H%M%SZ}_cases_{'_'.join(args.split)}.json"
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps(report["results"], indent=2))
    print(f"Saved to {path}")


if __name__ == "__main__":
    main()
