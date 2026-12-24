"""Both backends supply cosine similarities to the same ranking functions."""

import math
import re
from collections import Counter

from services.retrieval.corpus import Chunk

type Scores = dict[str, float]


def tokens(text: str) -> list[str]:
    return re.findall(r"\w+", text.casefold())


def ordered(scores: Scores) -> list[str]:
    return sorted(scores, key=lambda key: (-scores[key], key))


def bm25(documents: dict[str, str], query: str) -> Scores:
    """Okapi BM25 with positive IDF, k1=1.5 and b=0.75."""
    if not documents:
        return {}
    k1, b = 1.5, 0.75
    counts = {key: Counter(tokens(text)) for key, text in documents.items()}
    n = len(counts)
    avg = sum(c.total() for c in counts.values()) / n or 1
    df = Counter(term for c in counts.values() for term in c)
    terms = dict.fromkeys(tokens(query))
    scores = {}
    for key, c in counts.items():
        norm = k1 * (1 - b + b * c.total() / avg)
        scores[key] = sum(
            math.log1p((n - df[t] + 0.5) / (df[t] + 0.5)) * c[t] * (k1 + 1) / (c[t] + norm)
            for t in terms
            if c[t]
        )
    return scores


def rrf(*rankings: list[str]) -> Scores:
    scores: Scores = {}
    for ranking in rankings:
        for rank, key in enumerate(ranking, 1):
            scores[key] = scores.get(key, 0.0) + 1 / (60 + rank)
    return scores


def rank(chunks: list[Chunk], query: str, similarities: Scores) -> dict[str, Scores]:
    documents = {c.clause_id: f"{c.clause_id} {c.text}" for c in chunks if c.approved and not c.retired}
    lexical = bm25(documents, query)
    dense = {key: similarities[key] for key in documents}
    # Zero-overlap documents have no lexical evidence. Do not give them arbitrary fusion votes.
    matches = [key for key in ordered(lexical) if lexical[key] > 0]
    return {"bm25": lexical, "dense": dense, "hybrid": rrf(matches, ordered(dense))}
