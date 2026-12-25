from datetime import date, timedelta
from decimal import Decimal
from typing import cast

import httpx

from services.core_banking_mcp.bank import DB, Row, connect, scope
from services.retrieval.search import search_policy
from services.tools.auth import Identity
from services.tools.schema import (
    READS,
    ROLES,
    Business,
    Code,
    CustomerMemory,
    Disputes,
    Entry,
    History,
    MaskedAccount,
    MemoryItem,
    Notice,
    Profile,
    Proposal,
    Result,
    State,
    failure,
)

PAGE = 100


def transaction(db: DB, row: Row) -> Entry:
    tx = row["data"]
    tx["refunded_amount"] = Decimal(tx["refunded_amount"]) + row["allocated"]
    records = db.execute(
        """SELECT data FROM merchant_records WHERE data->>'txn_id'=%s ORDER BY id""", (tx["txn_id"],)
    )
    return Entry(**tx, merchant_records=[r["data"] for r in records])


def profile(db: DB, customer: str) -> Profile:
    person = db.execute("SELECT data FROM customers WHERE id=%s", (customer,)).fetchone()
    if not person:
        raise ValueError
    accounts = []
    for row in db.execute("SELECT data FROM accounts ORDER BY id"):
        account = row["data"]
        cards = db.execute(
            "SELECT * FROM cards WHERE data->>'account_id'=%s ORDER BY id", (account["account_id"],)
        )
        accounts.append(
            {
                "account_id": account["account_id"],
                "currency": account["currency"],
                "iban_last_four": account["iban"][-4:],
                "cards": [
                    {
                        "card_id": r["id"],
                        "last_four": r["data"]["pan"][-4:],
                        "status": "frozen" if r["frozen"] else r["data"]["status"],
                    }
                    for r in cards
                ],
            }
        )
    data = person["data"]
    return Profile(
        customer_id=customer,
        name=data["name"],
        city=data["city"],
        usual_device_id=data["usual_device_id"],
        accounts=[MaskedAccount.model_validate(a) for a in accounts],
    )


def remote(tool: str, data: Row) -> Result:
    url = "http://fraud:8000/score" if tool == "get_fraud_score" else "http://evidence:8000/parse"
    try:
        response = httpx.post(url, json=data, timeout=3, trust_env=False)
        if response.status_code >= 500:
            return failure(Code.UNAVAILABLE)
        if response.status_code != 200:
            return failure(Code.INVALID)
        return cast(Result, READS[tool][1].model_validate_json(response.content, strict=True))
    except httpx.TimeoutException:
        return failure(Code.TIMEOUT)
    except httpx.HTTPError:
        return failure(Code.UNAVAILABLE)
    except ValueError:
        return failure(Code.MALFORMED)


def read(ctx: Identity, tool: str, raw: Row) -> Result:
    if tool not in ROLES[ctx.role]:
        return failure(Code.DENIED)
    try:
        p = READS[tool][0].model_validate(raw).model_dump(exclude_none=True)
    except ValueError:
        return failure(Code.INVALID)
    with connect("reader") as db:
        scope(db, ctx.case)
        case = db.execute("SELECT * FROM cases WHERE case_id=%s", (ctx.case,)).fetchone()
        if not case or p.get("customer_id", case["customer_id"]) != case["customer_id"]:
            return failure(Code.MISSING)
        today = case["filed_on"]
        match tool:
            case "search_policy":
                try:
                    return search_policy(db, p["query"], p["k"])
                except (ImportError, OSError, ValueError, RuntimeError):
                    return failure(Code.UNAVAILABLE)
            case "get_case_state":
                findings = db.execute("SELECT finding FROM findings ORDER BY id").fetchall()
                proposals = db.execute("""SELECT proposal_id,tool,params,executed FROM proposed_actions
                    ORDER BY created_at""").fetchall()
                case = {key: case[key] for key in State.model_fields if key in case}
                return State(
                    **case,
                    findings=[r["finding"] for r in findings],
                    proposed_actions=[Proposal.model_validate(item) for item in proposals],
                )
            case "get_customer_profile":
                return profile(db, p["customer_id"])
            case "get_customer_memory":
                memories = db.execute(
                    """SELECT case_id,dispute_type,outcome,amount,currency,cited_clauses,closed_on
                    FROM episodic_memory WHERE customer_id=%s ORDER BY written_at DESC,id DESC LIMIT 20""",
                    (p["customer_id"],),
                )
                return CustomerMemory(items=[MemoryItem.model_validate(row) for row in memories])
            case "get_dispute_history":
                history = db.execute(
                    """SELECT data FROM past_disputes WHERE customer_id=%s
                    AND (data->>'filed_on')::date<=%s ORDER BY data->>'filed_on' DESC,id""",
                    (p["customer_id"], today),
                )
                return Disputes(disputes=[r["data"] for r in history])
            case "get_merchant_profile":
                merchant = db.execute(
                    "SELECT data FROM merchants WHERE id=%s", (p["merchant_id"],)
                ).fetchone()
                if merchant:
                    notices = []
                    for r in db.execute(
                        "SELECT data FROM advisories WHERE data->>'merchant_id'=%s ORDER BY id",
                        (p["merchant_id"],),
                    ):
                        notice = Notice(**r["data"], active=False)
                        notice.active = notice.active_on(today)
                        notices.append(notice)
                    return Business(**merchant["data"], advisories=notices)
            case "get_transaction":
                row = db.execute("SELECT * FROM transactions WHERE id=%s", (p["txn_id"],)).fetchone()
                if row:
                    return transaction(db, row)
            case "get_transactions":
                if not db.execute("SELECT id FROM accounts WHERE id=%s", (p["account_id"],)).fetchone():
                    return failure(Code.MISSING)
                start = (
                    date.fromisoformat(p["date_from"]) if "date_from" in p else today - timedelta(days=180)
                )
                end = date.fromisoformat(p["date_to"]) if "date_to" in p else today
                if start > end or end > today:
                    return failure(Code.INVALID)
                rows = db.execute(
                    """SELECT * FROM transactions WHERE data->>'account_id'=%s
                    AND (%s::text IS NULL OR data->>'merchant_id'=%s)
                    AND ((data->>'at')::timestamptz AT TIME ZONE 'Africa/Cairo')::date BETWEEN %s AND %s
                    ORDER BY data->>'at' DESC,id LIMIT %s""",
                    (p["account_id"], p.get("merchant_id"), p.get("merchant_id"), start, end, PAGE + 1),
                ).fetchall()
                return History(
                    transactions=[transaction(db, r) for r in rows[:PAGE]], truncated=len(rows) > PAGE
                )
            case "get_fraud_score":
                score = db.execute("SELECT data FROM fraud_scores WHERE id=%s", (p["txn_id"],)).fetchone()
                if score:
                    return remote(tool, score["data"])
            case "parse_evidence":
                doc = db.execute("SELECT data FROM documents WHERE id=%s", (p["document_id"],)).fetchone()
                if doc:
                    return remote(tool, doc["data"])
        return failure(Code.MISSING)
