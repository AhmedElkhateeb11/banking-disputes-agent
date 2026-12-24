"""Refresh the approved snapshot in one owner transaction."""

import json

from services.core_banking_mcp.bank import DB, connect
from services.retrieval.corpus import corpus
from services.retrieval.embedding import REVISION, encoder, prepare


def ingest(db: DB) -> None:
    chunks = corpus()
    vectors = encoder().encode([c.text for c in chunks])
    with db.transaction():
        db.execute("LOCK TABLE bank.policy_chunks IN SHARE ROW EXCLUSIVE MODE")
        db.execute("UPDATE bank.policy_chunks SET retired=true WHERE NOT retired")
        with db.cursor() as cur:
            cur.executemany(
                """INSERT INTO bank.policy_chunks
                (clause_id,text,source,sha256,version,approved_by,approved,retired,embedding,model_revision)
                VALUES (%(clause_id)s,%(text)s,%(source)s,%(sha256)s,%(version)s,%(approved_by)s,
                        %(approved)s,false,%(vector)s::public.vector,%(revision)s)
                ON CONFLICT (clause_id,sha256) DO UPDATE SET
                    text=excluded.text, source=excluded.source, version=excluded.version,
                    approved_by=excluded.approved_by, approved=excluded.approved, retired=false,
                    embedding=excluded.embedding, model_revision=excluded.model_revision""",
                [
                    c.model_dump() | {"vector": json.dumps(v), "revision": REVISION}
                    for c, v in zip(chunks, vectors, strict=True)
                ],
            )


if __name__ == "__main__":
    prepare()
    with connect("owner") as conn:
        ingest(conn)
