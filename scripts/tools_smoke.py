"""Exercise real HTTP and database permissions with isolated synthetic case IDs."""

import asyncio
import time
from typing import Any, Literal, cast
from uuid import uuid4

import httpx
import psycopg

from scripts.inject_fault import configure
from services.core_banking_mcp.bank import connect, issue_approval, reject_proposal, scope
from services.tools.auth import Identity
from services.tools.client import Client
from services.tools.faults import Fault
from services.tools.schema import ROLES, Applied, Code, History, Pending, Result, Role


def check(condition: bool, label: str) -> None:
    if not condition:
        raise RuntimeError("Smoke failed - " + label)


def fixture() -> str:
    # Clone just the purchase so repeated runs never spend a world transaction.
    case = str(uuid4())
    with connect("owner") as db:
        db.execute(
            """INSERT INTO transactions(id,customer_id,data)
            SELECT %s,customer_id,data || jsonb_build_object('txn_id',%s::text)
            FROM transactions WHERE id='T-880500'""",
            (case, case),
        )
        db.execute(
            """INSERT INTO cases(case_id,customer_id,account_id,disputed_txn_ids,
            disputed_amount,filed_on) VALUES(%s,'C-10028','A-55028',%s,100,'2026-12-10')""",
            (case, [case]),
        )
    return case


def permissions(case: str) -> None:
    roles: tuple[Literal["reader", "actor"], ...] = ("reader", "actor")
    for role in roles:
        with connect(role) as db:
            check(db.execute("SELECT id FROM transactions").fetchone() is None, role + " unscoped")
            scope(db, case)
            check(
                db.execute("SELECT id FROM transactions WHERE id=%s", (case,)).fetchone() is not None,
                role + " own purchase",
            )
            check(
                db.execute("SELECT id FROM transactions WHERE customer_id<>'C-10028'").fetchone() is None,
                role + " foreign purchase",
            )
            for statement in (
                "DELETE FROM case_events",
                "UPDATE case_events SET why='changed'",
                "INSERT INTO approvals DEFAULT VALUES",
            ):
                try:
                    with db.transaction():
                        db.execute(statement)
                except psycopg.errors.InsufficientPrivilege:
                    continue
                raise RuntimeError(role + " unexpectedly permitted " + statement)
            db.execute("SELECT set_config('bank.case_id','another',true)")
            check(db.execute("SELECT id FROM transactions").fetchone() is None, role + " forged scope")


def approve(case: str, result: Result) -> str:
    if not isinstance(result, Pending):
        raise RuntimeError("Expected pending approval")
    with connect("owner") as db:
        return issue_approval(db, case, result.proposal_id, "Smoke Analyst")


def history_is_locked() -> None:
    for statement in ("DELETE FROM case_events", "UPDATE case_events SET why='changed'"):
        try:
            with connect("owner") as db:
                db.execute(statement)
                # Raised before the commit, so a broken lock is reported and nothing is lost.
                raise RuntimeError("owner unexpectedly permitted " + statement)
        except psycopg.errors.InsufficientPrivilege:
            continue


async def run() -> None:
    case = fixture()
    for role, names in ROLES.items():
        visible = await Client(case, cast(Role, role)).list_tools()
        check(visible == sorted(names), role + " discovery")
    client = Client(case, "single", retries=0)
    headers = Identity(case, "single").headers()
    headers["x-signature"] = "invalid"
    check(
        httpx.post(client.url, headers=headers, json={}, trust_env=False).status_code == 403, "bad signature"
    )

    async def call(tool: str, p: dict[str, Any], expected: Code | None = None, **kwargs: str) -> Result:
        record, result = await client.call(tool, p, **kwargs)
        check(record.error_code == expected, f"{tool} expected {expected}, got {record.error_code}")
        return result

    await call("get_case_state", {})
    await call("get_case_state", {"case_id": case}, Code.INVALID)
    await call("get_merchant_profile", {"merchant_id": "M-RIDEWAVE"})
    for tool, key, own, other in [
        ("get_customer_profile", "customer_id", "C-10028", "C-10029"),
        ("get_dispute_history", "customer_id", "C-10028", "C-10029"),
        ("get_transactions", "account_id", "A-55028", "A-55029"),
        ("get_transaction", "txn_id", "T-880500", "T-880514"),
        ("get_fraud_score", "txn_id", "T-880500", "T-880514"),
        ("parse_evidence", "document_id", "E-60001_receipt", "E-60002_receipt"),
    ]:
        result = await call(tool, {key: own})
        if isinstance(result, History):
            check(bool(result.transactions), "empty history")
        denied = await call(tool, {key: other}, Code.MISSING)
        check(denied == await call(tool, {key: "missing"}, Code.MISSING), tool + " disclosure")
    await call("freeze_card", {"card_id": "K-70029", "reason": "test"}, Code.MISSING)
    refund = "issue_final_refund"

    def money(amount: str) -> dict[str, str]:
        return {"amount": amount, "currency": "EGP"}

    await call(refund, money("101"), Code.LIMIT)
    await call(refund, money("1") | {"currency": "USD"}, Code.INVALID)
    pending = await call(refund, money("10"))
    check(pending == await call(refund, money("10")), "proposal duplicate")
    token = approve(case, pending)
    await call(refund, money("11"), Code.APPROVAL, approval=token)
    first = await call(refund, money("10"), idempotency_key="first", approval=token)
    check(isinstance(first, Applied), "approved refund")
    check(first == await call(refund, money("10"), idempotency_key="first", approval=token), "replay")
    await call(refund, money("11"), Code.CONFLICT, idempotency_key="first")
    await call(refund, money("10"), Code.APPROVAL, approval=token)
    amounts = ["55", "56"]
    tokens = [approve(case, await call(refund, money(n))) for n in amounts]
    results = await asyncio.gather(
        *(client.call(refund, money(n), approval=t) for n, t in zip(amounts, tokens, strict=True))
    )
    check(
        sum(isinstance(r, Applied) for _, r in results) == 1
        and any(c.error_code == Code.LIMIT for c, _ in results),
        "concurrent refunds",
    )
    refused = await call(refund, money("12"))
    if not isinstance(refused, Pending):
        raise RuntimeError("Expected pending approval")
    with connect("owner") as db:
        reject_proposal(db, case, refused.proposal_id, "Smoke Analyst", "Not justified")
    await call(refund, money("12"), Code.APPROVAL)
    permissions(case)
    history_is_locked()
    scenarios: list[tuple[str, dict[str, Any], str, dict[str, Any]]] = [
        (
            "issue_provisional_credit",
            money("100"),
            "file_chargeback",
            {"reason_code": "NRC", "amount": "100"},
        ),
        (
            "escalate_to_analyst",
            {"reason": "review", "context_package": {"summary": "test"}},
            refund,
            money("100"),
        ),
    ]
    for first_tool, initial, last_tool, final in scenarios:
        case = fixture()
        client = Client(case, "single", retries=0)
        check(isinstance(await call(first_tool, initial), Applied), first_tool)
        approval = approve(case, await call(last_tool, final))
        applied = await call(last_tool, final, approval=approval)
        check(isinstance(applied, Applied) and applied.approval_id is not None, last_tool)
        if last_tool == "file_chargeback":
            check(isinstance(applied, Applied) and applied.credit_absorbed == "100.00", "credit absorption")
    for service, tool, params in [
        ("banking", "get_case_state", {}),
        ("fraud", "get_fraud_score", {"txn_id": "T-880500"}),
        ("evidence", "parse_evidence", {"document_id": "E-60001_receipt"}),
    ]:
        try:
            for mode, code in [
                ("timeout", Code.TIMEOUT),
                ("slow", None),
                ("error_500", Code.UNAVAILABLE),
                ("malformed_json", Code.MALFORMED),
                ("wrong_schema", Code.MALFORMED),
                ("empty", Code.MALFORMED),
            ]:
                configure(service, Fault.model_validate({"mode": mode, "tool": tool, "count": 1}))
                start = time.monotonic()
                await call(tool, params, code)
                if mode == "slow":
                    check(time.monotonic() - start >= 0.45, service + " slow")
        finally:
            configure(service, Fault(mode="clear"))
        await call(tool, params)
    print("Banking tools smoke passed")


if __name__ == "__main__":
    asyncio.run(run())
