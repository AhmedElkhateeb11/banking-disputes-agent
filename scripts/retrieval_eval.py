"""Evaluate the complete ranked lists, without Postgres or an LLM."""

import hashlib
import json
import subprocess
from datetime import UTC, datetime
from statistics import mean
from time import perf_counter
from typing import Literal

from pydantic import BaseModel

from services.retrieval.corpus import ROOT, Chunk, corpus
from services.retrieval.embedding import DIRECTORY, FILES, MODEL, REVISION, encoder, prepare
from services.retrieval.ranking import Scores, ordered, rank

QUERIES = ROOT / "data/retrieval_eval/queries.jsonl"
METHODS = ("bm25", "dense", "hybrid")


class Query(BaseModel):
    id: str
    query: str
    gold: list[str]
    type: str
    kind: Literal["paraphrase", "keyword", "multi"]


def queries() -> list[Query]:
    return [Query.model_validate_json(line) for line in QUERIES.read_bytes().splitlines()]


def metrics(ranks: list[list[int]]) -> dict[str, float]:
    # Each inner list has one 1-based rank per gold clause, zero for an absent hit.
    scores = {
        f"recall@{k}": mean(sum(0 < r <= k for r in row) / len(row) for row in ranks) for k in (1, 3, 5)
    }
    scores["mrr"] = mean(max((1 / r for r in row if r), default=0.0) for row in ranks)
    return scores


class MemoryIndex:
    def __init__(self, chunks: list[Chunk]) -> None:
        self.chunks = [c for c in chunks if c.approved and not c.retired]
        self.vectors = encoder().encode([c.text for c in self.chunks])

    def search(self, query: str) -> dict[str, Scores]:
        import numpy as np

        vector = encoder().encode([query])[0]
        scores = np.asarray(self.vectors) @ vector
        return rank(
            self.chunks,
            query,
            {c.clause_id: float(score) for c, score in zip(self.chunks, scores, strict=True)},
        )


def main() -> None:
    start = datetime.now(UTC)
    prepare()
    chunks = corpus()
    index = MemoryIndex(chunks)
    labels = queries()
    rows = []
    elapsed = []
    by_method: dict[str, list[list[int]]] = {method: [] for method in METHODS}
    for q in labels:
        before = perf_counter()
        rankings = index.search(q.query)
        elapsed.append((perf_counter() - before) * 1000)
        ranks = {}
        for method, scores in rankings.items():
            positions = {key: i for i, key in enumerate(ordered(scores), 1)}
            ranks[method] = {key: positions.get(key, 0) for key in q.gold}
            by_method[method].append(list(ranks[method].values()))
        rows.append(q.model_dump() | {"ranks": ranks})
    results = {}
    for method, all_ranks in by_method.items():
        results[method] = {
            "overall": metrics(all_ranks),
            "by_kind": {
                kind: metrics([r for q, r in zip(labels, all_ranks, strict=True) if q.kind == kind])
                for kind in sorted({q.kind for q in labels})
            },
        }
        print(method, results[method])
    report = {
        "git_sha": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),  # noqa: S607
        "timestamp": start.isoformat(),
        "seed": 0,
        "prompt_version": "none",
        "model": MODEL,
        "revision": REVISION,
        "model_bytes": sum((DIRECTORY / name).stat().st_size for name in FILES),
        "mean_ms_per_query_all_methods": mean(elapsed),
        "corpus_sha256": {c.source: c.sha256 for c in chunks},
        "queries_sha256": hashlib.sha256(QUERIES.read_bytes()).hexdigest(),
        "metrics": results,
        "queries": rows,
    }
    path = ROOT / "results/retrieval" / start.strftime("%Y%m%dT%H%M%SZ_retrieval.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8", newline="\n")
    print(path, report["mean_ms_per_query_all_methods"], "ms/query")


if __name__ == "__main__":
    main()
