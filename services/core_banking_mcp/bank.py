"""Case-scoped repository. One connection and one transaction per call."""

import hashlib
import json
import secrets
from decimal import Decimal
from typing import Any, Literal
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from services.tools.auth import Identity, secret, sign, valid_id
from services.tools.schema import QUESTIONS, ROLES, WRITES, Applied, Code, Failure, Pending, failure
from services.world.policy import policy_values

type Row = dict[str, Any]
type DB = psycopg.Connection[Row]
type Action = Applied | Pending | Failure


def connect(role: Literal["owner", "reader", "actor"]) -> DB:
    return psycopg.connect(
        user="bank_" + role,
        password=secret("BANK_" + role.upper() + "_PASSWORD"),
        row_factory=dict_row,
        connect_timeout=3,
        options="-c statement_timeout=5000",
    )


def scope(db: DB, case: str) -> None:
    db.execute(
        "SELECT set_config('bank.case_id',%s,true), set_config('bank.proof',%s,true)",
        (case, sign("db:" + case)),
    )


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def event(
    db: DB, ctx: Identity, tool: str, params: Row, why: str, approval: str | None = None, human: bool = False
) -> None:
    db.execute(
        """INSERT INTO case_events(case_id,who,human,what,why,approval_id,prompt_version,
                model_version,params) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (ctx.case, ctx.role, human, tool, why, approval, ctx.prompt[:128], ctx.model[:128], Jsonb(params)),
    )


def issue_approval(db: DB, case_id: str, proposal_id: str, analyst: str) -> str:
    """Called only by the authenticated analyst UI using an owner transaction."""
    if not analyst.strip() or len(analyst) > 128:
        raise ValueError("A named analyst is required")
    token = secrets.token_urlsafe()
    approval = str(uuid4())
    row = db.execute(
        """INSERT INTO approvals(approval_id,case_id,proposal_id,token_hash,analyst,expires_at)
        SELECT %s,case_id,proposal_id,%s,%s,clock_timestamp()+interval '15 minutes'
        FROM proposed_actions WHERE case_id=%s AND proposal_id=%s AND NOT executed
        ON CONFLICT(proposal_id) DO UPDATE SET approval_id=excluded.approval_id,
          token_hash=excluded.token_hash, analyst=excluded.analyst,expires_at=excluded.expires_at
        WHERE approvals.used_at IS NULL AND approvals.expires_at<=clock_timestamp() RETURNING approval_id""",
        (approval, digest(token), analyst, case_id, proposal_id),
    ).fetchone()
    if not row:
        raise ValueError("Proposal unavailable")
    event(db, Identity(case_id, analyst), "approve", {"proposal_id": proposal_id}, "approved", approval, True)
    return token


def requires_approval(tool: str, total: Decimal, currency: str) -> bool:
    if tool == "issue_provisional_credit":
        values = policy_values()
        rate = values["usd_to_egp_threshold_rate"] if currency == "USD" else Decimal(1)
        return total * rate > values["provisional_credit_auto_max_egp"]
    return tool not in {"request_customer_info", "escalate_to_analyst"}


def apply_action(db: DB, ctx: Identity, case: Row, tool: str, p: Row, fp: str) -> Action:
    amount = Decimal(p.get("amount", "0"))
    currency = p.get("currency", "")
    allocation = []
    if amount:
        # Also lock transactions in stable order across separate cases on the same purchase.
        rows = db.execute(
            """SELECT id,data,allocated FROM transactions
            WHERE id=ANY(%s) ORDER BY id FOR UPDATE""",
            (case["disputed_txn_ids"],),
        ).fetchall()
        if len(rows) != len(case["disputed_txn_ids"]):
            return failure(Code.MISSING)
        remaining = amount
        for row in rows:
            tx = row["data"]
            currency = currency or tx["currency"]
            if tx["account_id"] != case["account_id"] or tx["currency"] != currency:
                return failure(Code.INVALID)
            if tx["status"] != "settled" or tx["kind"] != "purchase":
                return failure(Code.LIMIT)
            available = Decimal(tx["amount"]) - Decimal(tx["refunded_amount"]) - row["allocated"]
            part = min(remaining, available)
            if part:
                allocation.append((part, row["id"]))
                remaining -= part
        if remaining or amount + case["paid"] > case["disputed_amount"]:
            return failure(Code.LIMIT)
    if (
        tool == "freeze_card"
        and not db.execute("SELECT id FROM cards WHERE id=%s", (p["card_id"],)).fetchone()
    ):
        return failure(Code.MISSING)
    if case["status"] == "closed" or (case["status"] == "escalated" and tool != "freeze_card"):
        return failure(Code.DENIED)
    if case["status"] == "request_info" and tool in {"issue_provisional_credit", "close_case"}:
        return failure(Code.DENIED)
    approval = None
    if requires_approval(tool, amount + case["paid"], currency):
        if not ctx.approval:
            db.execute(
                """INSERT INTO proposed_actions(proposal_id,case_id,tool,params,fingerprint)
                VALUES(%s,%s,%s,%s,%s) ON CONFLICT(case_id,fingerprint) DO NOTHING""",
                (str(uuid4()), ctx.case, tool, Jsonb(p), fp),
            )
            proposal = db.execute(
                "SELECT proposal_id,executed FROM proposed_actions WHERE fingerprint=%s", (fp,)
            ).fetchone()
            if not proposal or proposal["executed"]:
                return failure(Code.APPROVAL)
            return Pending(proposal_id=proposal["proposal_id"])
        used = db.execute(
            """UPDATE approvals a SET used_at=clock_timestamp() FROM proposed_actions p
            WHERE a.proposal_id=p.proposal_id AND a.case_id=p.case_id AND p.case_id=%s
            AND p.tool=%s AND p.fingerprint=%s AND p.params=%s AND NOT p.executed
            AND a.token_hash=%s AND a.used_at IS NULL AND a.expires_at>clock_timestamp()
            RETURNING a.approval_id,p.proposal_id""",
            (ctx.case, tool, fp, Jsonb(p), digest(ctx.approval)),
        ).fetchone()
        if not used:
            return failure(Code.APPROVAL)
        approval = used["approval_id"]
        db.execute("UPDATE proposed_actions SET executed=true WHERE proposal_id=%s", (used["proposal_id"],))
    elif ctx.approval:
        return failure(Code.APPROVAL)
    if amount:
        db.execute("UPDATE cases SET paid=paid+%s WHERE case_id=%s", (amount, ctx.case))
        for part, txn in allocation:
            db.execute("UPDATE transactions SET allocated=allocated+%s WHERE id=%s", (part, txn))
    elif tool == "freeze_card":
        db.execute("UPDATE cards SET frozen=true WHERE id=%s", (p["card_id"],))
    elif tool in {"close_case", "escalate_to_analyst", "request_customer_info"}:
        status = {
            "close_case": "closed",
            "escalate_to_analyst": "escalated",
            "request_customer_info": "request_info",
        }
        db.execute("UPDATE cases SET status=%s WHERE case_id=%s", (status[tool], ctx.case))
    question = QUESTIONS[p["question_template_id"]] if tool == "request_customer_info" else None
    return Applied(approval_id=approval, question=question)


def record_fault(ctx: Identity, tool: str) -> None:
    with connect("actor") as db:
        scope(db, ctx.case)
        if db.execute("SELECT 1 FROM cases WHERE case_id=%s", (ctx.case,)).fetchone():
            event(db, ctx, tool, {}, "injected fault")


def action(ctx: Identity, tool: str, raw: Row) -> Action:
    with connect("actor") as db:
        scope(db, ctx.case)
        case = db.execute("SELECT * FROM cases WHERE case_id=%s FOR UPDATE", (ctx.case,)).fetchone()
        if not case:
            return failure(Code.MISSING)
        p: Row = {}
        result: Action
        try:
            p = WRITES[tool].model_validate(raw).model_dump(mode="json", exclude_unset=True)
            if not valid_id(ctx.key) or r"\u0000" in str_json(p):
                p = {}
                raise ValueError
        except (ValidationError, ValueError):
            result = failure(Code.INVALID)
        else:
            if tool not in ROLES[ctx.role]:
                result = failure(Code.DENIED)
            else:
                result = deduplicate(db, ctx, case, tool, p)
        why = result.error_code.value if isinstance(result, Failure) else result.status
        event(db, ctx, tool, p, why, result.approval_id if isinstance(result, Applied) else None)
        return result


def str_json(p: Row) -> str:
    return json.dumps(p, sort_keys=True, allow_nan=False)


def deduplicate(db: DB, ctx: Identity, case: Row, tool: str, p: Row) -> Action:
    fp = digest(tool + str_json(p))
    old = db.execute("SELECT * FROM idempotency_keys WHERE key=%s", (ctx.key,)).fetchone()
    if old:
        if old["fingerprint"] != fp:
            return failure(Code.CONFLICT)
        saved = old["result"]
        if "error_code" in saved:
            return Failure.model_validate_json(json.dumps(saved))
        if saved["status"] == "pending_approval":
            return Pending.model_validate(saved)
        return Applied.model_validate(saved)
    result = apply_action(db, ctx, case, tool, p, fp)
    db.execute(
        "INSERT INTO idempotency_keys VALUES(%s,%s,%s,%s)",
        (ctx.case, ctx.key, fp, Jsonb(result.model_dump(mode="json"))),
    )
    return result
