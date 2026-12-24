"""Read current clauses and score by cosine similarity in pgvector."""

import json

from services.core_banking_mcp.bank import DB
from services.retrieval.corpus import Chunk
from services.retrieval.embedding import REVISION, encoder
from services.retrieval.ranking import ordered, rank
from services.tools.schema import PolicyHit, PolicyHits


def search_policy(db: DB, query: str, k: int) -> PolicyHits:
    vector = encoder().encode([query])[0]
    rows = db.execute(
        """SELECT clause_id, text, source, sha256, version, approved_by, approved, retired,
                  1 - (embedding <=> %s::public.vector) AS similarity
           FROM bank.policy_chunks WHERE approved AND NOT retired AND model_revision=%s""",
        (json.dumps(vector), REVISION),
    ).fetchall()
    chunks = {r["clause_id"]: Chunk.model_validate(r) for r in rows}
    similarities = {r["clause_id"]: float(r["similarity"]) for r in rows}
    scores = rank(list(chunks.values()), query, similarities)["hybrid"]
    return PolicyHits(
        hits=[
            PolicyHit(clause_id=key, text=chunks[key].text, score=scores[key], source=chunks[key].source)
            for key in ordered(scores)[:k]
        ]
    )
