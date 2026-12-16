"""TEST_DATABASE_URL must point to a disposable Postgres 16 database with bootstrap privileges."""

import os
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.rows import dict_row

from scripts.seed_bank import seed
from services.core_banking_mcp import bank, reads
from services.core_banking_mcp.bank import DB, action, issue_approval, scope
from services.tools.auth import Identity
from services.tools.schema import Applied, Code, Pending, Profile, failure


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch) -> Iterator[DB]:
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL unset - requires disposable PostgreSQL with role creation")
    monkeypatch.setenv("BANK_HMAC_KEY", secrets.token_hex())
    with psycopg.connect(url, row_factory=dict_row) as db, db.transaction(force_rollback=True):
        db.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")
        for role in ("bank_owner", "bank_reader", "bank_actor"):
            if not db.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (role,)).fetchone():
                db.execute(sql.SQL("CREATE ROLE {}").format(sql.Identifier(role)))
        db.execute("CREATE SCHEMA IF NOT EXISTS bank AUTHORIZATION bank_owner")
        db.execute("GRANT USAGE ON SCHEMA bank TO bank_reader,bank_actor")
        db.execute("SET LOCAL search_path=bank,public")
        db.execute("SET LOCAL ROLE bank_owner")
        seed(db)
        db.execute("""INSERT INTO cases(case_id,customer_id,account_id,disputed_txn_ids,
            disputed_amount,filed_on) VALUES('unit','C-10028','A-55028',ARRAY['T-880500'],100,'2026-12-10'),
            ('other','C-10029','A-55029',ARRAY['T-880514'],100,'2026-12-10')""")

        @contextmanager
        def connection(role: str) -> Iterator[DB]:
            with db.transaction():
                db.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier("bank_" + role)))
                yield db
                db.execute("SET LOCAL ROLE bank_owner")

        monkeypatch.setattr(bank, "connect", connection)
        monkeypatch.setattr(reads, "connect", connection)
        yield db


def test_rls_and_audit(database: DB) -> None:
    for role in ("reader", "actor"):
        with bank.connect(role) as db:
            db.execute("SELECT set_config('bank.case_id','',true)")
            assert not db.execute("SELECT * FROM transactions").fetchone()
            scope(db, "unit")
            assert not db.execute("SELECT * FROM transactions WHERE id='T-880514'").fetchone()
            assert db.execute("SELECT * FROM transactions WHERE id='T-880500'").fetchone()
            for query in (
                "DELETE FROM case_events",
                "UPDATE case_events SET why='test'",
                "INSERT INTO approvals DEFAULT VALUES",
            ):
                with pytest.raises(psycopg.errors.InsufficientPrivilege), db.transaction():
                    db.execute(query)
    profile = reads.read(Identity("unit", "investigator"), "get_customer_profile", {"customer_id": "C-10028"})
    assert isinstance(profile, Profile) and len(profile.accounts[0].cards[0].last_four) == 4
    assert reads.read(Identity("unit", "investigator"), "get_transaction", {"txn_id": "T-880514"}) == failure(
        Code.MISSING
    )
    assert action(
        Identity("unit", "auditor", "k"), "freeze_card", {"card_id": "K-70028", "reason": "test"}
    ) == failure(Code.DENIED)
    assert action(Identity("unit", "executor", "k"), "close_case", {"case_id": "other"}) == failure(
        Code.INVALID
    )
    assert len(database.execute("SELECT * FROM case_events WHERE case_id='unit'").fetchall()) == 2


def test_actions_and_reseed(database: DB) -> None:
    tool = "issue_final_refund"
    params = {"amount": "41.00", "currency": "EGP"}
    first = action(Identity("unit", "executor", "first"), tool, params)
    assert isinstance(first, Pending)
    assert action(Identity("unit", "executor", "new"), tool, params) == first
    token = issue_approval(database, "unit", first.proposal_id, "Analyst")
    for case, amount in [("other", "41.00"), ("unit", "40.00")]:
        assert action(
            Identity(case, "executor", str(uuid4()), token), tool, params | {"amount": amount}
        ) == failure(Code.APPROVAL)
    ctx = Identity("unit", "executor", "approved", token)
    result = action(ctx, tool, params)
    assert isinstance(result, Applied)
    assert action(ctx, tool, params) == result
    assert action(ctx, tool, params | {"amount": "1"}) == failure(Code.CONFLICT)
    assert action(Identity("unit", "executor", "replay", token), tool, params) == failure(Code.APPROVAL)
    assert isinstance(
        action(Identity("unit", "executor", "credit"), "issue_provisional_credit", params), Applied
    )
    assert action(Identity("unit", "executor", "over"), tool, params) == failure(Code.LIMIT)
    seed(database)
    assert database.execute("SELECT paid FROM cases WHERE case_id='unit'").fetchone() == {"paid": Decimal(82)}


@pytest.mark.parametrize(
    ("tool", "params"),
    [
        ("freeze_card", {"card_id": "K-70028", "reason": "test"}),
        ("file_chargeback", {"amount": "1", "reason_code": "FRD"}),
        ("close_case", {"outcome": "decline", "rationale": "test", "cited_clauses": ["DHP-3.1"]}),
    ],
)
def test_expiration(database: DB, tool: str, params: dict[str, object]) -> None:
    proposal = action(Identity("unit", "executor", "first"), tool, params)
    assert isinstance(proposal, Pending)
    token = issue_approval(database, "unit", proposal.proposal_id, "Analyst")
    database.execute("UPDATE approvals SET expires_at=now() WHERE case_id='unit'")
    assert action(Identity("unit", "executor", "expired", token), tool, params) == failure(Code.APPROVAL)
    fresh = issue_approval(database, "unit", proposal.proposal_id, "Analyst")
    assert isinstance(action(Identity("unit", "executor", "fresh", fresh), tool, params), Applied)
