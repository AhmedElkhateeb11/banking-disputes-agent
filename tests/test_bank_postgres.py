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
from services.tools.schema import WRITES, Applied, Code, Pending, Profile, failure
from services.world.policy import policy_values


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
    assert action(Identity("unit", "executor", "over"), tool, params | {"amount": "60"}) == failure(
        Code.LIMIT
    )
    assert attempt("close_case", DECLINE) == failure(Code.LIMIT)
    seed(database)
    assert database.execute(
        "SELECT paid,provisional,credit_issued FROM cases WHERE case_id='unit'"
    ).fetchone() == {
        "credit_issued": 41,
        "paid": 41,
        "provisional": 41,
    }
    assert approved(database, REFUND, money(20)).credit_reversed == "21.00"


def test_nobody_edits_the_audit_log(database: DB) -> None:
    attempt("escalate_to_analyst", ESCALATE)
    for query in ("DELETE FROM case_events", "UPDATE case_events SET why='x'", "TRUNCATE case_events"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), database.transaction():
            database.execute(query)


def test_a_rejected_action_never_runs(database: DB) -> None:
    pending = attempt(REFUND, money(10))
    assert isinstance(pending, Pending)
    token = issue_approval(database, "unit", pending.proposal_id, "Analyst")
    bank.reject_proposal(database, "unit", pending.proposal_id, "Analyst", "Wrong amount")
    assert attempt(REFUND, money(10), token) == failure(Code.APPROVAL)
    assert attempt(REFUND, money(10)) == failure(Code.APPROVAL)  # nor can the agent ask again
    with pytest.raises(ValueError):
        issue_approval(database, "unit", pending.proposal_id, "Analyst")
    for case in ("unit", "other"):
        with pytest.raises(ValueError):
            bank.reject_proposal(database, case, pending.proposal_id, "Analyst", "Again")
    event = database.execute("SELECT who,human,why FROM case_events WHERE what='reject'").fetchone()
    assert event == {"who": "Analyst", "human": True, "why": "Wrong amount"}


@pytest.mark.parametrize("level", ["L0", "L1", "L2"])
def test_gated_actions_wait_at_every_level(database: DB, level: str) -> None:
    database.execute("UPDATE cases SET autonomy=%s WHERE case_id='unit'", (level,))
    gated: dict[str, bank.Row] = {
        REFUND: money(1),
        "file_chargeback": {"reason_code": "NRC", "amount": "1"},
        "freeze_card": {"card_id": "K-70028", "reason": "test"},
        "close_case": DECLINE,
    }
    for tool, params in gated.items():
        assert isinstance(attempt(tool, params), Pending)
    # Reversible actions wait only when the agent may do nothing alone.
    waits = Pending if level == "L0" else Applied
    assert isinstance(attempt(CREDIT, money(1)), waits)
    assert isinstance(attempt("request_customer_info", QUESTION), waits)
    if level == "L0":
        assert approved(database, "request_customer_info", QUESTION).question
    assert isinstance(attempt("escalate_to_analyst", ESCALATE), Applied)


CREDIT = "issue_provisional_credit"
REFUND = "issue_final_refund"
DECLINE = {"outcome": "decline", "rationale": "test", "cited_clauses": ["DHP-9.4"]}
ESCALATE = {"reason": "review", "context_package": {"summary": "test"}}
QUESTION = {"question_template_id": "receipt", "params": {}}


def money(amount: int | Decimal) -> dict[str, str]:
    return {"amount": str(amount), "currency": "EGP"}


def attempt(tool: str, params: bank.Row, approval: str = "") -> bank.Action:
    return action(Identity("unit", "single", str(uuid4()), approval), tool, params)


def approved(db: DB, tool: str, params: bank.Row) -> Applied:
    pending = attempt(tool, params)
    assert isinstance(pending, Pending)
    token = issue_approval(db, "unit", pending.proposal_id, "Analyst")
    result = attempt(tool, params, token)
    assert isinstance(result, Applied)
    return result


@pytest.mark.parametrize(
    ("tool", "params", "credit", "final"),
    [
        (REFUND, money(100), 100, 100),
        ("file_chargeback", {"reason_code": "NRC", "amount": "100"}, 100, 100),
        (REFUND, money(35), 100, 35),
        (REFUND, money(100), 35, 100),
        ("close_case", DECLINE, 100, 0),
    ],
)
def test_settlement(database: DB, tool: str, params: bank.Row, credit: int, final: int) -> None:
    assert isinstance(attempt(CREDIT, money(credit)), Applied)
    assert attempt("close_case", DECLINE | {"outcome": "refund"}) == failure(Code.LIMIT)
    result = approved(database, tool, params)
    assert Decimal(result.credit_absorbed) == min(credit, final)
    assert Decimal(result.credit_reversed) == max(credit - final, 0)
    assert database.execute("""SELECT paid,provisional,credit_issued,allocated FROM cases
        JOIN transactions ON id=ANY(disputed_txn_ids) WHERE case_id='unit'""").fetchone() == {
        "paid": final,
        "provisional": 0,
        "credit_issued": credit,
        "allocated": final,
    }
    audit = database.execute("""SELECT params FROM case_events WHERE case_id='unit'
        ORDER BY event_id DESC LIMIT 1""").fetchone()
    assert audit and audit["params"]["credit_absorbed"] == result.credit_absorbed
    assert audit["params"]["credit_reversed"] == result.credit_reversed


def test_lifetime_credit(database: DB) -> None:
    limit = policy_values()["provisional_credit_auto_max_egp"]
    database.execute("UPDATE cases SET disputed_amount=%s WHERE case_id='unit'", (limit + 1,))
    database.execute(
        """UPDATE transactions SET data=data||jsonb_build_object('amount',%s::text)
        WHERE id='T-880500'""",
        (str(limit + 1),),
    )
    assert isinstance(attempt(CREDIT, money(limit)), Applied)
    assert isinstance(attempt(CREDIT, money(1)), Pending)
    approved(database, REFUND, money(1))
    # A partial reversal must not restore automatic credit capacity.
    pending = attempt(CREDIT, money(1))
    assert isinstance(pending, Pending)
    token = issue_approval(database, "unit", pending.proposal_id, "Analyst")
    assert isinstance(attempt("escalate_to_analyst", ESCALATE), Applied)
    assert attempt(CREDIT, money(1)) == failure(Code.DENIED)
    assert attempt(CREDIT, money(1), token) == failure(Code.DENIED)


def test_escalated_then_closed(database: DB) -> None:
    assert isinstance(attempt("escalate_to_analyst", ESCALATE), Applied)
    bank.record_customer_reply(database, "unit")
    assert attempt(CREDIT, money(1)) == failure(Code.DENIED)
    approved(database, REFUND, money(100))
    approved(database, "close_case", DECLINE | {"outcome": "refund"})
    bank.record_customer_reply(database, "unit")
    actions: dict[str, bank.Row] = {
        REFUND: money(1),
        CREDIT: money(1),
        "file_chargeback": {"reason_code": "NRC", "amount": "1"},
        "freeze_card": {"card_id": "K-70028", "reason": "test"},
        "close_case": DECLINE,
        "request_customer_info": QUESTION,
        "escalate_to_analyst": ESCALATE,
    }
    assert actions.keys() == WRITES.keys()
    for tool, params in actions.items():
        assert attempt(tool, params) == failure(Code.DENIED)


def test_customer_reply(database: DB) -> None:
    assert isinstance(attempt("request_customer_info", QUESTION), Applied)
    with bank.connect("actor") as db:
        scope(db, "unit")
        bank.record_customer_reply(db, "unit")
    assert attempt("close_case", DECLINE) == failure(Code.DENIED)
    assert attempt(CREDIT, money(1)) == failure(Code.DENIED)
    bank.record_customer_reply(database, "unit")
    bank.record_customer_reply(database, "unit")
    assert database.execute("SELECT status FROM cases WHERE case_id='unit'").fetchone() == {"status": "open"}
    assert database.execute("""SELECT human,params FROM case_events
        WHERE case_id='unit' AND who='customer'""").fetchall() == [{"human": True, "params": {}}]
    assert isinstance(attempt(CREDIT, money(1)), Applied)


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
