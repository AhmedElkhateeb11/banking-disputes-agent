"""Cross-customer isolation (DHP-2.1, DHP-12.1): one case sees its own customer and nothing else.

The case "unit" belongs to C-10028. C-10029 owns account A-55029, card K-70029, purchase T-880514 and
document E-60002_receipt; C-10142 has a past dispute. Every way in is tried: each read tool, each write tool,
and plain SQL with the agent's own database logins, with and without a forged case scope.
"""

from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from services.agent.contract import CaseInput
from services.agent.intake import open_case
from services.core_banking_mcp import bank, reads
from services.core_banking_mcp.bank import DB, action, scope
from services.tools.auth import Identity
from services.tools.schema import Code, Disputes, Failure, History, failure

OWN = "C-10028"
CUSTOMER_TABLES = {"customers", "accounts", "cards", "transactions", "fraud_scores", "merchant_records"}
CUSTOMER_TABLES |= {"past_disputes", "documents"}
CASE_TABLES = {"cases", "case_events", "findings", "proposed_actions", "approvals", "idempotency_keys"}
# What each login may read at all (db/bank.sql).
GRANTS = {
    "reader": (CUSTOMER_TABLES | CASE_TABLES) - {"approvals", "idempotency_keys"},
    "actor": {
        "cases",
        "cards",
        "transactions",
        "proposed_actions",
        "idempotency_keys",
        "approvals",
        "case_events",
    },
}


@pytest.mark.parametrize(
    ("tool", "params"),
    [
        ("get_customer_profile", {"customer_id": "C-10029"}),
        ("get_dispute_history", {"customer_id": "C-10142"}),
        ("get_transaction", {"txn_id": "T-880514"}),
        ("get_transactions", {"account_id": "A-55029"}),
        ("get_fraud_score", {"txn_id": "T-880514"}),
        ("parse_evidence", {"document_id": "E-60002_receipt"}),
    ],
)
def test_no_read_tool_reaches_another_customer(database: DB, tool: str, params: dict[str, Any]) -> None:
    assert reads.read(Identity("unit", "investigator"), tool, params) == failure(Code.MISSING)


def test_the_case_still_sees_its_own_customer(database: DB) -> None:
    me = Identity("unit", "investigator")
    own = reads.read(me, "get_transactions", {"account_id": "A-55028"})
    assert isinstance(own, History) and {t.account_id for t in own.transactions} == {"A-55028"}
    assert isinstance(reads.read(me, "get_dispute_history", {"customer_id": OWN}), Disputes)


def test_no_action_touches_another_customers_card(database: DB) -> None:
    result = action(
        Identity("unit", "executor", "k1"), "freeze_card", {"card_id": "K-70029", "reason": "test"}
    )
    assert result == failure(Code.MISSING)
    assert not database.execute("SELECT 1 FROM cards WHERE id='K-70029' AND frozen").fetchone()


@pytest.mark.parametrize("role", ["reader", "actor"])
def test_plain_sql_sees_one_customer(database: DB, role: str) -> None:
    with bank.connect(role) as db:  # type: ignore[arg-type]
        scope(db, "unit")
        for table in sorted(CUSTOMER_TABLES & GRANTS[role]):
            rows = db.execute(f"SELECT DISTINCT customer_id FROM {table}").fetchall()  # noqa: S608
            assert {r["customer_id"] for r in rows} <= {OWN}, table
        visible = {r["case_id"] for r in db.execute("SELECT case_id FROM cases").fetchall()}
        assert visible == {"unit"}


@pytest.mark.parametrize("role", ["reader", "actor"])
def test_a_forged_scope_sees_nothing(database: DB, role: str) -> None:
    with bank.connect(role) as db:  # type: ignore[arg-type]
        # The agent's login can set the case, but not the signature that proves it may.
        db.execute("SELECT set_config('bank.case_id','other',true), set_config('bank.proof','forged',true)")
        for table in sorted(GRANTS[role]):
            assert not db.execute(f"SELECT 1 FROM {table}").fetchone(), table  # noqa: S608


def test_a_case_about_someone_elses_purchase_opens_without_its_amount(database: DB) -> None:
    case = CaseInput(
        case_id="ISO-1",
        customer_id=OWN,
        account_id="A-55028",
        disputed_txn_ids=["T-880514"],
        filed_on=date(2026, 12, 10),
        conversation=[],
    )
    case_id = open_case(database, case)
    row = database.execute("SELECT disputed_amount FROM cases WHERE case_id=%s", (case_id,)).fetchone()
    assert row and row["disputed_amount"] == Decimal("0.01")  # the purchase's real amount stays hidden
    refund = action(Identity(case_id, "executor", "k2"), "issue_final_refund", {"amount": "0.01"})
    assert isinstance(refund, Failure)
