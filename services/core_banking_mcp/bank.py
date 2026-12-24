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

from services.guards import enabled, output
from services.tools.auth import Identity, secret, sign, valid_id
from services.tools.schema import (
    ALWAYS_GATED,
    QUESTIONS,
    ROLES,
    WRITES,
    Applied,
    Code,
    Failure,
    Pending,
    failure,
)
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
        FROM proposed_actions WHERE case_id=%s AND proposal_id=%s AND NOT executed AND NOT rejected
        ON CONFLICT(proposal_id) DO UPDATE SET approval_id=excluded.approval_id,
          token_hash=excluded.token_hash, analyst=excluded.analyst,expires_at=excluded.expires_at
        WHERE approvals.used_at IS NULL AND approvals.expires_at<=clock_timestamp() RETURNING approval_id""",
        (approval, digest(token), analyst, case_id, proposal_id),
    ).fetchone()
    if not row:
        raise ValueError("Proposal unavailable")
    event(db, Identity(case_id, analyst), "approve", {"proposal_id": proposal_id}, "approved", approval, True)
    return token


def reject_proposal(db: DB, case_id: str, proposal_id: str, analyst: str, reason: str) -> None:
    """A person says no. An approval that was issued but not used yet stops working too."""
    if not analyst.strip() or len(analyst) > 128 or not reason.strip() or len(reason) > 1024:
        raise ValueError("A named analyst and a reason are required")
    # The same lock as `action`, so an approval cannot be used while the rejection is being saved.
    db.execute("SELECT 1 FROM cases WHERE case_id=%s FOR UPDATE", (case_id,))
    if not db.execute(
        """UPDATE proposed_actions SET rejected=true WHERE case_id=%s AND proposal_id=%s
        AND NOT executed AND NOT rejected RETURNING proposal_id""",
        (case_id, proposal_id),
    ).fetchone():
        raise ValueError("Proposal unavailable")
    event(db, Identity(case_id, analyst), "reject", {"proposal_id": proposal_id}, reason, human=True)


def record_customer_reply(db: DB, case_id: str) -> None:
    """Trusted intake records receipt only. The customer message stays outside the audit log."""
    if db.execute(
        """UPDATE cases SET status='open' WHERE case_id=%s AND status='request_info'
        AND current_user='bank_owner' RETURNING case_id""",
        (case_id,),
    ).fetchone():
        event(db, Identity(case_id, "customer"), "customer_reply", {}, "reopened", human=True)


def requires_approval(tool: str, total: Decimal, currency: str, autonomy: str = "L1") -> bool:
    if autonomy == "L0":  # suggest only: every action waits, except handing the case to a person
        return tool != "escalate_to_analyst"
    if tool == "issue_provisional_credit":
        values = policy_values()
        rate = values["usd_to_egp_threshold_rate"] if currency == "USD" else Decimal(1)
        return total * rate > values["provisional_credit_auto_max_egp"]
    return tool in ALWAYS_GATED


def apply_action(db: DB, ctx: Identity, case: Row, tool: str, p: Row, fp: str) -> Action:
    status = case["status"]
    if status == "closed" or (status == "escalated" and tool not in ALWAYS_GATED):
        return failure(Code.DENIED)
    if status == "request_info" and tool in {"issue_provisional_credit", "close_case"}:
        return failure(Code.DENIED)

    credit = tool == "issue_provisional_credit"
    decline = p.get("outcome") == "decline"
    amount = Decimal(p.get("amount", "0"))
    currency = p.get("currency", "")
    outstanding = case["provisional"]
    # A decline contradicts a final payment, and any other closure needs the credit settled first.
    if tool == "close_case" and (case["paid"] if decline else outstanding):
        return failure(Code.LIMIT)
    settling = decline or tool in {"issue_final_refund", "file_chargeback"}
    absorbed = min(amount, outstanding) if settling else Decimal(0)
    reversed_credit = outstanding - absorbed if settling else Decimal(0)
    remaining = amount - absorbed - reversed_credit
    if case["paid"] + outstanding + remaining > case["disputed_amount"]:
        return failure(Code.LIMIT)
    parts = case["credit_parts"]
    allocation = []
    if amount or reversed_credit:
        # Also lock transactions in stable order across separate cases on the same purchase.
        rows = db.execute(
            """SELECT id,data,allocated FROM transactions
            WHERE id=ANY(%s) ORDER BY id FOR UPDATE""",
            (case["disputed_txn_ids"],),
        ).fetchall()
        if len(rows) != len(case["disputed_txn_ids"]):
            return failure(Code.MISSING)
        for row in rows:
            tx = row["data"]
            currency = currency or tx["currency"]
            if tx["account_id"] != case["account_id"] or tx["currency"] != currency:
                return failure(Code.INVALID)
            if tx["status"] != "settled" or tx["kind"] != "purchase":
                return failure(Code.LIMIT)
            available = Decimal(tx["amount"]) - Decimal(tx["refunded_amount"]) - row["allocated"]
            held = Decimal(parts.get(row["id"], "0"))
            part = max(remaining, -held) if remaining < 0 else min(remaining, available)
            if credit and part:
                parts[row["id"]] = str(held + part)
            if part:
                allocation.append((part, row["id"]))
                remaining -= part
        if remaining:
            return failure(Code.LIMIT)
    if (
        tool == "freeze_card"
        and not db.execute("SELECT id FROM cards WHERE id=%s", (p["card_id"],)).fetchone()
    ):
        return failure(Code.MISSING)
    approval = None
    if requires_approval(tool, amount + case["credit_issued"], currency, case["autonomy"]):
        if not ctx.approval:
            db.execute(
                """INSERT INTO proposed_actions(proposal_id,case_id,tool,params,fingerprint)
                VALUES(%s,%s,%s,%s,%s) ON CONFLICT(case_id,fingerprint) DO NOTHING""",
                (str(uuid4()), ctx.case, tool, Jsonb(p), fp),
            )
            proposal = db.execute(
                "SELECT proposal_id,executed,rejected FROM proposed_actions WHERE fingerprint=%s", (fp,)
            ).fetchone()
            if not proposal or proposal["executed"] or proposal["rejected"]:
                return failure(Code.APPROVAL)
            return Pending(proposal_id=proposal["proposal_id"])
        used = db.execute(
            """UPDATE approvals a SET used_at=clock_timestamp() FROM proposed_actions p
            WHERE a.proposal_id=p.proposal_id AND a.case_id=p.case_id AND p.case_id=%s
            AND p.tool=%s AND p.fingerprint=%s AND p.params=%s AND NOT p.executed AND NOT p.rejected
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
    if credit or settling:
        db.execute(
            """UPDATE cases SET paid=paid+%s, provisional=%s, credit_issued=credit_issued+%s,
            credit_parts=%s WHERE case_id=%s""",
            (
                0 if credit else amount,
                outstanding + amount if credit else 0,
                amount if credit else 0,
                Jsonb(parts if credit else {}),
                ctx.case,
            ),
        )
        for part, txn in allocation:
            db.execute("UPDATE transactions SET allocated=allocated+%s WHERE id=%s", (part, txn))
    if tool == "freeze_card":
        db.execute("UPDATE cards SET frozen=true WHERE id=%s", (p["card_id"],))
    elif tool in {"close_case", "escalate_to_analyst", "request_customer_info"}:
        status = {
            "close_case": "closed",
            "escalate_to_analyst": "escalated",
            "request_customer_info": "request_info",
        }
        db.execute("UPDATE cases SET status=%s WHERE case_id=%s", (status[tool], ctx.case))
    question = QUESTIONS[p["question_template_id"]] if tool == "request_customer_info" else None
    return Applied(
        approval_id=approval,
        question=question,
        credit_absorbed=f"{absorbed:.2f}",
        credit_reversed=f"{reversed_credit:.2f}",
    )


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
        found: list[str] = []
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
                p, found, refused = guard(tool, p, case["customer_id"])
                result = failure(Code.GUARD) if refused else deduplicate(db, ctx, case, tool, p)
        why = result.error_code.value if isinstance(result, Failure) else result.status
        if found:
            why += " (guard: " + ", ".join(found) + ")"
        if isinstance(result, Applied):
            p.update(credit_absorbed=result.credit_absorbed, credit_reversed=result.credit_reversed)
        approval = result.approval_id if isinstance(result, Applied) else None
        event(db, ctx, tool, p, why, approval, human=ctx.role == "analyst")
        return result


def guard(tool: str, p: Row, customer_id: str) -> tuple[Row, list[str], bool]:
    """Check what the agent wrote. Returns the parameters to use, the problems, and whether to refuse."""
    found = output.problems(p, customer_id) if enabled() else []
    if not found or tool != "escalate_to_analyst":
        return p, found, bool(found)
    # An escalation must still reach a person, so remove the problem instead of refusing the call.
    cleaned: Row = output.clean(p, customer_id)
    package = cleaned["context_package"]
    wrong = output.citations(package)
    kept = [c for c in package.get("cited_clauses", []) if c not in wrong and c != output.REMOVED]
    package["cited_clauses"] = kept
    return cleaned, found, False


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
