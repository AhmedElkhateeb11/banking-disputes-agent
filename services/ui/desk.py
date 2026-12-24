"""What an analyst can do with a case. Trusted code with owner access: it runs only behind the sign-in.

The screen (`app.py`) calls these functions and holds no rules of its own. The bank still checks every
action, so a mistake on the screen cannot pay out money.
"""

import asyncio
import hashlib
import hmac
import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, timedelta
from decimal import Decimal
from typing import Any, Literal
from uuid import uuid4

import httpx
import psycopg
from pydantic import BaseModel

from services.agent.contract import AgentRun, Autonomy, Message
from services.core_banking_mcp.bank import Row, connect, event, issue_approval, reject_proposal
from services.guards import enabled, output
from services.tools.auth import Identity, secret, sign
from services.tools.client import Client
from services.tools.schema import (
    ALWAYS_GATED,
    Applied,
    Business,
    Code,
    Disputes,
    Entry,
    Evidence,
    Failure,
    History,
    Pending,
    Profile,
    Result,
    failure,
)
from services.world.models import FraudScore
from services.world.policy import clauses

AGENT_URL = os.getenv("AGENT_URL", "http://agent:8000")
BANKING_URL = os.getenv("BANKING_URL", "http://banking:8000/mcp/")
AGENT_SECONDS = 180  # the agent stops itself after 120
HISTORY_DAYS = 180

type State = Literal["new", "waiting", "escalated", "customer", "failed", "ready", "closed"]


class NotAllowed(Exception):
    """The analyst asked for something the rules forbid. The text can be shown as it is."""


def signed_in(name: str, passcode: str) -> bool:
    return 0 < len(name.strip()) <= 64 and hmac.compare_digest(
        passcode.encode(), secret("ANALYST_PASSCODE").encode()
    )


class Action(BaseModel):
    proposal_id: str
    tool: str
    params: dict[str, Any]
    state: Literal["waiting", "done", "rejected"]
    note: str = ""  # who decided, and the reason for a rejection


class LogLine(BaseModel):
    at: str
    who: str
    human: bool
    what: str
    why: str
    params: dict[str, Any]


class QueueRow(BaseModel):
    case_id: str
    label: str
    customer: str
    amount: Decimal
    currency: str
    filed_on: date
    state: State
    dispute_type: str | None
    decision: str | None
    confidence: float | None
    waiting: int  # actions that need a decision


@dataclass
class Facts:
    """What the bank's own systems say. None means that system did not answer."""

    profile: Profile | None = None
    history: list[Entry] | None = None
    disputes: Disputes | None = None
    merchants: dict[str, Business | None] = field(default_factory=dict)
    scores: dict[str, FraudScore | None] = field(default_factory=dict)
    documents: dict[str, Evidence | None] = field(default_factory=dict)
    down: list[str] = field(default_factory=list)  # tools that failed, for one clear warning


@dataclass
class CaseView:
    row: QueueRow
    status: str  # the bank's own status
    autonomy: Autonomy
    disputed_txn_ids: list[str]
    paid: Decimal
    credit: Decimal  # provisional credit still outstanding
    messages: list[Message]
    run: AgentRun | None
    handover: dict[str, Any] | None  # the context package, if the case was escalated
    actions: list[Action]
    log: list[LogLine]
    cited: dict[str, str]  # clause ID to its text


def label(case_id: str) -> str:
    return case_id.rsplit("-", 1)[0]  # the bank adds a random part, so that a case can be opened again


def state_of(status: str, run: AgentRun | None, waiting: int) -> State:
    if status == "closed":
        return "closed"
    if status == "escalated":
        return "escalated"
    if waiting:
        return "waiting"
    if status == "request_info":
        return "customer"
    if not run:
        return "new"
    return "failed" if run.error or not run.proposal else "ready"


QUEUE = """SELECT c.*, p.data->>'name' AS customer, t.data->>'currency' AS currency,
  (SELECT run FROM agent_runs r WHERE r.case_id=c.case_id ORDER BY run_id DESC LIMIT 1) AS run,
  (SELECT count(*) FROM proposed_actions a WHERE a.case_id=c.case_id AND NOT a.executed AND NOT a.rejected)
    AS waiting
  FROM cases c JOIN customers p ON p.id=c.customer_id
  LEFT JOIN transactions t ON t.id=c.disputed_txn_ids[1] AND t.customer_id=c.customer_id
  WHERE c.queued AND (%(case)s::text IS NULL OR c.case_id=%(case)s)
  ORDER BY c.filed_on, c.case_id"""


def queue_row(row: Row) -> tuple[QueueRow, AgentRun | None]:
    run = AgentRun.model_validate(row["run"]) if row["run"] else None
    proposal = run.proposal if run else None
    return QueueRow(
        case_id=row["case_id"],
        label=label(row["case_id"]),
        customer=row["customer"],
        amount=row["disputed_amount"],
        currency=row["currency"] or "EGP",
        filed_on=row["filed_on"],
        state=state_of(row["status"], run, row["waiting"]),
        dispute_type=proposal.dispute_type if proposal else None,
        decision=proposal.decision if proposal else None,
        confidence=proposal.confidence if proposal else None,
        waiting=row["waiting"],
    ), run


def queue() -> list[QueueRow]:
    with connect("owner") as db:
        return [queue_row(row)[0] for row in db.execute(QUEUE, {"case": None})]


def open_view(case_id: str) -> CaseView | None:
    with connect("owner") as db:
        row = db.execute(QUEUE, {"case": case_id}).fetchone()
        if not row:
            return None
        summary, run = queue_row(row)
        events = db.execute(
            """SELECT e.*, a.analyst, a.proposal_id AS approved FROM case_events e
            LEFT JOIN approvals a USING (approval_id) WHERE e.case_id=%s ORDER BY event_id""",
            (case_id,),
        ).fetchall()
        proposals = db.execute(
            "SELECT * FROM proposed_actions WHERE case_id=%s ORDER BY created_at", (case_id,)
        ).fetchall()
    notes = {}
    for e in events:
        if e["what"] in {"approve", "reject"}:
            said = "Approved" if e["what"] == "approve" else "Rejected"
            reason = f": {e['why']}" if e["what"] == "reject" else ""
            notes[e["params"]["proposal_id"]] = f"{said} by {e['who']}{reason}"
    handovers = [
        e["params"] for e in events if e["what"] == "escalate_to_analyst" and e["why"].split()[0] == "ok"
    ]
    handover = handovers[-1]["context_package"] | {"reason": handovers[-1]["reason"]} if handovers else None
    cited = [*(run.proposal.cited_clauses if run and run.proposal else [])]
    cited += (handover or {}).get("cited_clauses", [])
    return CaseView(
        row=summary,
        status=row["status"],
        autonomy=row["autonomy"],
        disputed_txn_ids=row["disputed_txn_ids"],
        paid=row["paid"],
        credit=row["provisional"],
        messages=[Message.model_validate(m) for m in row["conversation"]],
        run=run,
        handover=handover,
        actions=[
            Action(
                proposal_id=p["proposal_id"],
                tool=p["tool"],
                params=p["params"],
                state="done" if p["executed"] else "rejected" if p["rejected"] else "waiting",
                note=notes.get(p["proposal_id"], ""),
            )
            for p in proposals
        ],
        log=[
            LogLine(
                at=e["happened_at"].astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S"),
                who=e["analyst"] if e["who"] == "analyst" and e["analyst"] else e["who"],
                human=e["human"],
                what=e["what"],
                why=e["why"],
                params=e["params"],
            )
            for e in events
        ],
        cited={c: clauses().get(c, "This clause does not exist.") for c in dict.fromkeys(cited)},
    )


def client(case_id: str) -> Client:
    return Client(case_id, "analyst", url=BANKING_URL)


async def gather_facts(view: CaseView, customer_id: str, account_id: str) -> Facts:
    bank, facts = client(view.row.case_id), Facts()

    async def ask(tool: str, **params: str) -> Any:
        record, result = await bank.call(tool, params)
        if isinstance(result, Failure):
            if record.error_code != Code.MISSING:
                facts.down.append(tool)
            return None
        return result

    documents = [m.document_id for m in view.messages if m.document_id]
    start = (view.row.filed_on - timedelta(days=HISTORY_DAYS)).isoformat()
    facts.profile, history, facts.disputes, *rest = await asyncio.gather(
        ask("get_customer_profile", customer_id=customer_id),
        ask("get_transactions", account_id=account_id, date_from=start),
        ask("get_dispute_history", customer_id=customer_id),
        *(ask("get_fraud_score", txn_id=t) for t in view.disputed_txn_ids),
        *(ask("parse_evidence", document_id=d) for d in documents),
    )
    facts.history = history.transactions if isinstance(history, History) else None
    cut = len(view.disputed_txn_ids)
    facts.scores = dict(zip(view.disputed_txn_ids, rest[:cut], strict=True))
    facts.documents = dict(zip(documents, rest[cut:], strict=True))
    merchants = sorted({t.merchant_id for t in facts.history or [] if t.txn_id in view.disputed_txn_ids})
    found = await asyncio.gather(*(ask("get_merchant_profile", merchant_id=m) for m in merchants))
    facts.merchants = dict(zip(merchants, found, strict=True))
    facts.down = sorted(set(facts.down))
    return facts


def facts(view: CaseView) -> Facts:
    with connect("owner") as db:
        row = db.execute(
            "SELECT customer_id,account_id FROM cases WHERE case_id=%s", (view.row.case_id,)
        ).fetchone()
    if not row:
        return Facts()
    return asyncio.run(gather_facts(view, row["customer_id"], row["account_id"]))


def ask_agent(case_id: str, url: str = AGENT_URL) -> AgentRun:
    try:
        response = httpx.post(
            f"{url}/cases/{case_id}/investigate",
            headers={"x-signature": sign("investigate:" + case_id)},
            timeout=AGENT_SECONDS,
            trust_env=False,
        )
        response.raise_for_status()
        return AgentRun.model_validate_json(response.content)
    except (httpx.HTTPError, ValueError) as error:
        return AgentRun(proposal=None, error=f"The agent did not answer ({type(error).__name__}).")


def save_run(case_id: str, run: AgentRun) -> None:
    """Store the run an analyst will read, with the decision's text checked by the output guard."""
    with connect("owner") as db:
        if run.proposal and enabled():
            owner = db.execute("SELECT customer_id FROM cases WHERE case_id=%s", (case_id,)).fetchone()
            proposal, found = output.clean_proposal(run.proposal, owner["customer_id"] if owner else "")
            if found:
                run = run.model_copy(update={"proposal": proposal})
                event(
                    db,
                    Identity(case_id, "output_guard", uuid4().hex),
                    "clean_proposal",
                    {"found": found},
                    "ok",
                )
        db.execute(
            "INSERT INTO agent_runs(case_id,run) VALUES(%s,%s::jsonb)", (case_id, run.model_dump_json())
        )


def investigate(case_id: str, autonomy: Autonomy, analyst: str) -> AgentRun:
    """Let the agent work on a new case. Whatever goes wrong, the analyst gets a record of it."""
    with connect("owner") as db:
        changed = db.execute(
            """UPDATE cases SET autonomy=%s, started_at=clock_timestamp()
            WHERE case_id=%s AND queued AND status='open'
            AND (started_at IS NULL OR started_at < clock_timestamp()-make_interval(secs=>%s))
            AND NOT EXISTS (SELECT 1 FROM agent_runs r WHERE r.case_id=cases.case_id) RETURNING case_id""",
            (autonomy, case_id, AGENT_SECONDS + 60),  # a start whose screen crashed can be repeated later
        ).fetchone()
        if not changed:
            raise NotAllowed("The agent is already working on this case or has finished it.")
        event(db, Identity(case_id, analyst), "start_agent", {"autonomy": autonomy}, "requested", human=True)
    run = ask_agent(case_id)
    save_run(case_id, run)
    return run


def act(
    case_id: str, tool: str, params: dict[str, Any], approval: str = "", key: str | None = None
) -> Result:
    _, result = asyncio.run(client(case_id).call(tool, params, idempotency_key=key, approval=approval))
    return result


def approve(case_id: str, proposal_id: str, analyst: str) -> Result:
    """Approve exactly this action and run it."""
    with connect("owner") as db:
        row = db.execute(
            "SELECT tool,params FROM proposed_actions WHERE case_id=%s AND proposal_id=%s",
            (case_id, proposal_id),
        ).fetchone()
        if not row:
            return failure(Code.MISSING)
        try:
            token = issue_approval(db, case_id, proposal_id, analyst)
        except ValueError:
            return failure(Code.APPROVAL)
    result = act(case_id, row["tool"], row["params"], token)
    if isinstance(result, Failure):
        # An unused approval would block a second try until it expires.
        with connect("owner") as db:
            db.execute(
                """UPDATE approvals SET expires_at=clock_timestamp()
                WHERE proposal_id=%s AND used_at IS NULL""",
                (proposal_id,),
            )
    return result


def approve_together(view: CaseView, analyst: str) -> list[tuple[Action, Result]]:
    """One click, but still one approval per action (DHP-10.3). Closing the case comes last."""
    if view.autonomy != "L2":
        raise NotAllowed("Approving several actions together needs autonomy level L2.")
    waiting = [a for a in view.actions if a.state == "waiting"]
    waiting.sort(key=lambda a: a.tool == "close_case")
    done: list[tuple[Action, Result]] = []
    for action in waiting:
        result = approve(view.row.case_id, action.proposal_id, analyst)
        done.append((action, result))
        if isinstance(result, Failure):
            break  # the rest may depend on it
    return done


def reject(case_id: str, proposal_id: str, analyst: str, reason: str) -> None:
    with connect("owner") as db:
        try:
            reject_proposal(db, case_id, proposal_id, analyst, reason)
        except ValueError as error:
            raise NotAllowed("Give a reason. An action that already ran cannot be rejected.") from error


def decide(case_id: str, tool: str, params: dict[str, Any], analyst: str, attempt: str) -> Result:
    """The analyst's own action. It takes the same two steps as the agent's: propose, then approve.

    Keep the same `attempt` while the outcome is unclear: the bank then never runs the action twice.
    """
    with connect("owner") as db:  # some actions need no approval, so the name must be in the log first
        event(
            db, Identity(case_id, analyst), "own_decision", {"tool": tool} | params, "requested", human=True
        )
    key = hashlib.sha256(json.dumps([attempt, tool, params], sort_keys=True).encode()).hexdigest()
    result = act(case_id, tool, params, key=key)
    return approve(case_id, result.proposal_id, analyst) if isinstance(result, Pending) else result


MESSAGES = {
    Code.LIMIT: "The bank refused this: the amount is more than what is left to pay on this purchase, "
    "or the case still has an open provisional credit.",
    Code.APPROVAL: "This exact action was already decided or rejected.",
    Code.DENIED: "The case's status does not allow this action.",
    Code.INVALID: "The bank could not read this action. Check the amount and the currency.",
    Code.MISSING: "The bank could not find this record for this customer.",
}


def unclear(result: Result) -> bool:
    """No usable answer came back, so the action may or may not have run."""
    return isinstance(result, Failure) and result.error_code not in MESSAGES


def explain(result: Result) -> str | None:
    """Why an action did not run, in words for the analyst. None if it did."""
    if isinstance(result, Failure):
        down = (
            "The bank did not answer, so it is not clear whether this action ran. Look under "
            "'Already decided' and in the log before you try again."
        )
        return MESSAGES.get(result.error_code, down)
    return None if isinstance(result, Applied) else "This action is still waiting for an approval."


def needs_person(tool: str) -> bool:
    return tool in ALWAYS_GATED


def safely[T](work: Callable[[], T]) -> T | None:
    """For the screen: a lost database is a message, never a stack trace."""
    try:
        return work()
    except (psycopg.Error, OSError):
        return None
