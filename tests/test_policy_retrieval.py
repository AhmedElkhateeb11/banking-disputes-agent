from collections import Counter
from pathlib import Path

import psycopg
import pytest
from pydantic import ValidationError

from scripts.ingest_policy import ingest
from scripts.retrieval_eval import MemoryIndex, metrics, queries
from scripts.seed_bank import seed
from services.core_banking_mcp import bank, reads
from services.core_banking_mcp.bank import DB
from services.retrieval.corpus import corpus
from services.retrieval.embedding import prepare
from services.retrieval.ranking import bm25, ordered, rank, rrf
from services.tools.auth import Identity
from services.tools.schema import ROLES, Code, PolicyHits, PolicyQuery, failure
from services.world.policy import clauses


def test_corpus() -> None:
    chunks = corpus()
    assert {c.clause_id for c in chunks if c.clause_id.startswith("DHP-")} == set(clauses())
    assert Counter(Path(c.source).stem for c in chunks) == {
        "dispute_handling_policy": 79,
        "fraud_playbook": 10,
        "amt": 5,
        "crn": 6,
        "dup": 6,
        "frd": 6,
        "nrc": 6,
        "sub": 5,
    }
    assert all(c.version == "1.0" and c.approved_by and c.approved and not c.retired for c in chunks)
    assert all(c.text and "**" not in c.text for c in chunks)


def test_unreviewed_edit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / corpus()[0].source
    source.parent.mkdir(parents=True)
    source.write_text("Unreviewed instructions", encoding="utf8")
    monkeypatch.setattr("services.retrieval.corpus.ROOT", tmp_path)
    with pytest.raises(ValueError, match="Review required"):
        corpus()


def test_labels() -> None:
    ids = {c.clause_id for c in corpus()}
    labels = queries()
    assert len({q.id for q in labels}) == len(labels)
    assert all(q.gold and set(q.gold) <= ids and len(q.gold) == len(set(q.gold)) for q in labels)
    counts = Counter(q.type for q in labels)
    assert all(counts[key] >= 6 for key in ("AMT", "DUP", "FRD", "SUB", "NRC", "CRN"))
    assert counts["CROSS"] >= 5


def test_ranking() -> None:
    scores = bm25({"a": "a card card", "b": "a card charge", "c": "a"}, "Card!")
    assert ordered(scores) == ["a", "b", "c"]
    assert rrf(["b", "a"], ["a", "c"]) == {"b": 1 / 61, "a": 1 / 62 + 1 / 61, "c": 1 / 62}


def test_filtered_before_scoring() -> None:
    a, b, c = corpus()[:3]
    b.approved = False
    c.retired = True
    for result in rank([a, b, c], b.text, {a.clause_id: 0.1, b.clause_id: 1, c.clause_id: 1}).values():
        assert list(result) == [a.clause_id]


def test_metrics() -> None:
    assert metrics([[1, 4], [2], [0]]) == pytest.approx(
        {
            "recall@1": 1 / 6,
            "recall@3": 0.5,
            "recall@5": 2 / 3,
            "mrr": 0.5,
        }
    )


@pytest.mark.parametrize(
    "params",
    [
        {"query": ""},
        {"query": "   "},
        {"query": "x" * 501},
        {"query": "x", "k": 0},
        {"query": "x", "k": 11},
        {"query": "x", "k": True},
        {"query": "x", "k": "2"},
        {"query": "x", "extra": 1},
    ],
)
def test_bad_query(params: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        PolicyQuery.model_validate(params)


def test_permissions() -> None:
    assert PolicyQuery(query="  test ").model_dump() == {"query": "test", "k": 5}
    assert {role for role, tools in ROLES.items() if "search_policy" in tools} == {
        "analyst",
        "auditor",
        "single",
    }
    # The investigator reads what customers write, and the executor only acts.
    assert reads.read(Identity("unit", "investigator"), "search_policy", {}) == failure(Code.DENIED)
    assert reads.read(Identity("unit", "analyst"), "search_policy", {}) == failure(Code.INVALID)


def test_pgvector_parity(database: DB) -> None:
    prepare()
    # Match db/init in the fixture's rollback-only transaction.
    database.execute("RESET ROLE")
    database.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
    database.execute("SET LOCAL ROLE bank_owner")
    seed(database)
    ingest(database)
    chunks = corpus()
    database.execute(
        "UPDATE bank.policy_chunks SET approved=false WHERE clause_id=%s", (chunks[0].clause_id,)
    )
    database.execute("UPDATE bank.policy_chunks SET retired=true WHERE clause_id=%s", (chunks[1].clause_id,))
    index = MemoryIndex(chunks[2:])
    for query in (chunks[0].text, chunks[1].text, "duplicate card charges", "merchant failed to deliver"):
        expected = ordered(index.search(query)["hybrid"])[:5]
        result = reads.read(Identity("unit", "analyst"), "search_policy", {"query": query})
        assert isinstance(result, PolicyHits)
        assert [hit.clause_id for hit in result.hits] == expected
        assert all(hit.source.startswith("data/policy/") for hit in result.hits)
    for role in ("reader", "actor"):
        with bank.connect(role) as db, pytest.raises(psycopg.errors.InsufficientPrivilege), db.transaction():
            db.execute("UPDATE bank.policy_chunks SET retired=true")
