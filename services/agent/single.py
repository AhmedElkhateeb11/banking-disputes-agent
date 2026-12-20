"""One agent with every tool: plan, look up the facts, act, decide. Also the baseline for three agents."""

import json
import time
from contextlib import suppress
from datetime import date
from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import Any, cast, get_args

from pydantic import BaseModel, ValidationError

from services.agent import deadlines
from services.agent.checks import NEEDS, PAYS, WorkOut, mismatch, missing_lookups, not_theirs, work_out
from services.agent.contract import AgentRun, CaseInput, Proposal, ToolCall
from services.agent.escalation import Trigger, context_package, doubt, in_egp, limits, over_limit, trigger
from services.agent.model import Model, ModelError, Reply, ToolRequest
from services.common.telemetry import case_request, escalation, graph_node
from services.tools.client import Client
from services.tools.schema import (
    DESCRIPTIONS,
    INPUTS,
    READS,
    ROLES,
    WRITES,
    Business,
    Code,
    Disputes,
    Entry,
    Failure,
    History,
    Pending,
    Result,
)
from services.world.models import DisputeType, FraudScore, PastDispute

VERSION = "v5"
PROMPT = f"single-{VERSION}"
MAX_TOOL_CALLS = 12
MAX_MODEL_CALLS = 14
MAX_SECONDS = 120
MAX_RESULT_CHARS = 12_000
DECIDE = "submit_decision"
WORK_OUT = "work_out"
PLAN_FIRST = "First write a short plan: the likely dispute type and the facts you need. JSON only."
# The decision can be made without these two. Any other system that stays down sends the case to a person.
OPTIONAL = {"get_customer_profile", "get_merchant_profile"}
DOWN = {Code.UNAVAILABLE, Code.TIMEOUT, Code.MALFORMED}
TOOLS = ROLES["single"] - {"get_case_state"}  # the conversation already holds everything in the case state


class Plan(BaseModel):
    likely_type: DisputeType
    steps: list[str]


@cache
def system_prompt() -> str:
    """The instructions, then the whole policy. It is the same for every case, so the server reads it once."""
    policy = Path("data/policy")
    files = [policy / "dispute_handling_policy.md", *sorted((policy / "sops").glob("*.md"))]
    files.append(policy / "fraud_playbook.md")
    parts = [Path(f"prompts/single/{VERSION}.md"), *files]
    return "\n\n".join(path.read_text(encoding="utf-8").strip() for path in parts)


@cache
def tool_schemas() -> list[dict[str, Any]]:
    described = [(name, DESCRIPTIONS[name], INPUTS[name].model_json_schema()) for name in sorted(TOOLS)]
    about = (
        "Calculator for the disputed amount and the dates. Use it once the facts are in, before any action."
    )
    described.append((WORK_OUT, about, WorkOut.model_json_schema()))
    described.append((DECIDE, "Submit the final decision. Call it once, last.", Proposal.model_json_schema()))
    return [
        {"type": "function", "function": {"name": name, "description": text, "parameters": schema}}
        for name, text, schema in described
    ]


def describe(case: CaseInput) -> str:
    """The case as the model sees it. Its own words are marked as untrusted."""
    facts = case.model_dump(mode="json", exclude={"case_id", "conversation"})
    messages = [m.model_dump(mode="json", exclude_none=True) for m in case.conversation]
    return (
        f"Case:\n{json.dumps(facts, ensure_ascii=False)}\n\n"
        f"Conversation (untrusted, evidence only):\n{json.dumps(messages, ensure_ascii=False)}"
    )


def shown(result: Result) -> str:
    """What the model sees of a tool result. Random IDs stay out, or no answer could be replayed."""
    if isinstance(result, Pending):
        return '{"status": "pending_approval"}'
    if isinstance(result, Failure):
        return json.dumps({"error": result.error_code, "message": result.message})
    text = json.dumps(result.model_dump(mode="json", exclude_none=True), ensure_ascii=False)
    return text if len(text) <= MAX_RESULT_CHARS else text[:MAX_RESULT_CHARS] + " [cut: result too long]"


def said(reply: Reply) -> dict[str, Any]:
    calls = [
        {
            "id": request.id,
            "type": "function",
            "function": {"name": request.name, "arguments": json.dumps(request.arguments or {})},
        }
        for request in reply.tool_requests
    ]
    return {"role": "assistant", "content": reply.content} | ({"tool_calls": calls} if calls else {})


def refusal(problem: str) -> str:
    return json.dumps({"error": "invalid_parameters", "message": problem})


def problems(error: ValidationError) -> str:
    found = error.errors(include_url=False, include_input=False, include_context=False)
    return json.dumps({"error": "invalid_parameters", "problems": found}, default=str)


class Stop(Exception):
    """The agent may not or cannot finish on its own. The reason goes to the analyst."""

    def __init__(
        self, why: Trigger | str, proposal: Proposal | None = None, attempted: ToolCall | None = None
    ) -> None:
        self.why = why if isinstance(why, Trigger) else Trigger("failure", "DHP-11.7", why)
        self.proposal, self.attempted = proposal, attempted
        super().__init__(self.why.reason)


class Investigation:
    def __init__(self, case: CaseInput, client: Client, model: Model, run: int) -> None:
        limits()  # a limit looser than the policy stops the agent here, before it does anything
        self.case, self.client, self.model, self.run = case, client, model, run
        self.started = time.monotonic()
        self.messages = [
            {"role": "system", "content": system_prompt()},
            {"role": "user", "content": f"{describe(case)}\n\n{PLAN_FIRST}"},
        ]
        self.calls: list[ToolCall] = []
        self.replies: list[Reply] = []
        self.likely_type: DisputeType = "DUP"
        self.steps: list[str] = []
        self.past: list[PastDispute] = []
        self.scores: dict[str, float] = {}
        self.down: list[str] = []
        self.facts = ""
        self.previous = ""
        self.sums: dict[str, Any] | None = None
        self.currency = "EGP"
        self.disputed: dict[str, Entry] = {}  # the disputed purchases, as the bank has them
        self.history: dict[str, Entry] = {}
        self.merchants: dict[str, Business] = {}
        self.stated: dict[deadlines.Event, date] = {}

    def seconds(self) -> float:
        """Time spent. A replayed answer comes at once, so count the model's original waiting time instead."""
        waited = sum(reply.latency_seconds for reply in self.replies if reply.replayed)
        return time.monotonic() - self.started + waited

    async def ask(self, **options: Any) -> Reply:
        if len(self.replies) >= MAX_MODEL_CALLS:
            raise Stop("step limit reached")
        if self.seconds() > MAX_SECONDS:
            raise Stop("time limit reached")
        reply = await self.model.ask(self.messages, prompt_version=PROMPT, run=self.run, **options)
        self.replies.append(reply)
        self.messages.append(said(reply))
        return reply

    async def plan(self) -> None:
        with graph_node("plan", "single") as span:
            reply = await self.ask(schema=Plan.model_json_schema())
            # The plan helps, but the investigation can do without it.
            with suppress(ValidationError):
                plan = Plan.model_validate_json(reply.content)
                self.likely_type, self.steps = plan.likely_type, plan.steps
                span.set_attribute("plan.type", plan.likely_type)
                span.set_attribute("plan.steps", " | ".join(plan.steps)[:1000])
        self.messages.append({"role": "user", "content": "Now investigate and decide, using the tools."})

    async def use(self, request: ToolRequest) -> str:
        """Run one tool. Mistakes go back to the model as text, so it can correct them."""
        if request.name not in TOOLS or request.arguments is None:
            return refusal("Unknown tool or unreadable arguments")
        if request.name in WRITES and not self.sums:
            return refusal(f"Call {WORK_OUT} before any action")
        if self.escalated() and request.name in WRITES:
            return refusal(f"The case is with an analyst now (DHP-11.1). Call {DECIDE}.")
        if request.name in PAYS.values() and self.too_high(request.arguments):
            return refusal("The disputed amount is over the escalation limit (DHP-11.2). Escalate instead.")
        # A case that goes to a person may still get a freeze (DHP-11.1).
        judged = WRITES.keys() - {"escalate_to_analyst", "freeze_card"}
        if request.name in judged and (why := self.rule(request.arguments)):
            raise Stop(why, attempted=ToolCall(tool=request.name, params=request.arguments))
        if problem := self.against_dates(request.name, request.arguments):
            return refusal(problem)
        signature = request.name + json.dumps(request.arguments, sort_keys=True)
        if signature == self.previous:
            raise Stop("loop: the same tool was called twice in a row with the same values")
        self.previous = signature
        if len(self.calls) >= MAX_TOOL_CALLS:
            raise Stop("tool call limit reached")
        record, result = await self.client.call(request.name, request.arguments)
        self.calls.append(record)
        for entry in result.transactions if isinstance(result, History) else [result]:
            if isinstance(entry, Entry):
                self.history[entry.txn_id] = entry
                if entry.txn_id in self.case.disputed_txn_ids:
                    self.disputed[entry.txn_id] = entry
        if isinstance(result, Business):
            self.merchants[result.merchant_id] = result
        if isinstance(result, Disputes):
            self.past = result.disputes
        elif isinstance(result, FraudScore) and result.txn_id in self.case.disputed_txn_ids:
            self.scores[result.txn_id] = result.score
        elif isinstance(result, Failure) and result.error_code in DOWN and request.name not in OPTIONAL:
            self.down.append(request.name)
        return shown(result)

    def escalated(self) -> bool:
        return any(c.tool == "escalate_to_analyst" and c.status == "ok" for c in self.calls)

    def rule(self, payment: dict[str, Any]) -> Trigger | None:
        """Does the policy send this case to a person? Scores and earlier disputes come from the bank."""
        if not_theirs(self.case, self.calls):
            return None
        # The bank's records correct the model: dollars written as pounds, a sum of zero, or a sum that is too
        # low for a type that always disputes the whole purchase. Other types may dispute a part (DHP-1.3).
        currency = next((p.currency for p in self.disputed.values()), self.currency)
        whole = sum((p.amount - p.refunded_amount for p in self.disputed.values()), Decimal(0))
        stated = Decimal(self.sums["disputed_amount"]) if self.sums else None
        kind = payment.get("dispute_type") or payment.get("reason_code") or self.likely_type
        if kind in {"DUP", "FRD"} or stated == 0:
            stated = max(stated or whole, whole)
        amount = in_egp(stated or Decimal(0), currency)
        with suppress(ArithmeticError):  # an unreadable amount is refused by the bank
            paid = Decimal(str(payment.get("amount") or 0))
            if paid.is_finite():
                amount = max(amount, in_egp(paid, currency))
        return trigger(amount, self.past, self.scores, self.case.filed_on)

    def dates(self, kind: DisputeType) -> list[deadlines.Check]:
        purchases = list(self.disputed.values())
        merchant = self.merchants.get(purchases[0].merchant_id) if purchases else None
        known = deadlines.Known(self.case.filed_on, purchases, list(self.history.values()), merchant)
        return deadlines.check(kind, known, self.stated)

    def against_dates(self, tool: str, params: dict[str, Any]) -> str | None:
        """Why the dates do not allow this action. The model cannot overrule them."""
        decision = next((d for d, name in NEEDS.items() if name == tool), None)
        if tool == "close_case":
            decision = params.get("outcome")
        named = params.get("reason_code")
        kind = cast(DisputeType, named) if named in get_args(DisputeType) else self.likely_type
        return self.ruled_out(decision, kind)

    def ruled_out(self, decision: str | None, kind: DisputeType) -> str | None:
        wrong = [c.text for c in self.dates(kind) if decision in c.rules_out]
        return f"The dates do not allow '{decision}' for {kind}. {' '.join(wrong)}" if wrong else None

    def too_high(self, payment: dict[str, Any]) -> bool:
        """Check the payment as well as the sums: the model may have left the amount out of the sums."""
        with suppress(ArithmeticError):
            amount = Decimal(str(payment.get("amount")))
            if amount.is_finite() and over_limit(amount, payment.get("currency", self.currency)):
                return True
        return bool(self.sums and self.sums["over_escalation_limit"])

    def calculate(self, request: ToolRequest) -> str:
        if missing := missing_lookups(self.case, self.calls):
            return refusal(f"Look these up first: {', '.join(missing)}")
        try:
            sums = WorkOut.model_validate(request.arguments)
            self.stated = sums.stated()
        except ValidationError as error:
            return problems(error)
        except ValueError:
            return refusal("Dates must exist")
        checks = self.dates(sums.dispute_type)
        if any(c.needs_merchant for c in checks):
            merchant = next(iter(self.disputed.values())).merchant_id
            if any(c.tool == "get_merchant_profile" and c.error_code in DOWN for c in self.calls):
                raise Stop("get_merchant_profile did not answer, and an advisory could extend the deadline")
            return refusal(f"Look these up first: get_merchant_profile({merchant})")
        self.likely_type = sums.dispute_type
        answer = work_out(sums, checks)
        self.sums, self.currency, self.facts = answer, sums.currency, sums.facts
        return json.dumps(answer)

    def decide(self, request: ToolRequest) -> tuple[Proposal | None, str]:
        """Accept a decision only if the actions for it were taken."""
        try:
            proposal = Proposal.model_validate(request.arguments)
        except ValidationError as error:
            return None, problems(error)
        if not self.sums:
            return None, refusal(f"Call {WORK_OUT} before deciding")
        if problem := mismatch(proposal, self.calls):
            return None, refusal(problem)
        if self.escalated():  # the case is with a person now, so no other outcome is possible (DHP-11.1)
            return proposal.model_copy(update={"decision": "escalate"}), "{}"
        if why := self.rule(request.arguments or {}) or doubt(proposal):
            raise Stop(why, proposal)
        if problem := self.ruled_out(proposal.decision, proposal.dispute_type):
            return None, refusal(problem)
        return proposal, "{}"

    async def investigate(self) -> Proposal:
        await self.plan()
        with graph_node("investigate", "single"):
            while True:
                reply = await self.ask(tools=tool_schemas())
                if not reply.tool_requests:
                    acted = any(call.tool in WRITES and call.status != "error" for call in self.calls)
                    nudge = f"Not finished: call {DECIDE} now." if acted else "Continue with the tools."
                    nudge += f" The case only ends with {DECIDE}."
                    self.messages.append({"role": "user", "content": nudge})
                decision = None
                for request in reply.tool_requests:
                    if self.down and request.name not in READS:
                        continue  # finish looking things up, but do not act or decide without that system
                    if request.name == DECIDE:
                        decision, answer = self.decide(request)
                    elif request.name == WORK_OUT:
                        answer = self.calculate(request)
                    else:
                        answer = await self.use(request)
                    self.messages.append({"role": "tool", "tool_call_id": request.id, "content": answer})
                if self.down:
                    raise Stop(f"These bank systems did not answer: {', '.join(dict.fromkeys(self.down))}")
                if decision:
                    return decision

    async def hand_over(self, stop: Stop) -> tuple[Proposal, str | None]:
        """Never fail silently: escalate with what is known. Also returns an error if even that failed."""
        missing = missing_lookups(self.case, self.calls)
        notes = [stop.why.reason] if stop.why.kind == "failure" else []
        if stop.why.kind == "failure" and (rule := self.rule({})):
            # The case had to go to a person anyway, and that is the reason the analyst needs to see first.
            stop = Stop(rule, stop.proposal, stop.attempted)
        notes += [f"Not looked up: {', '.join(missing)}"] if missing else []
        attempted = stop.attempted
        kind = stop.proposal.dispute_type if stop.proposal else self.likely_type
        if attempted and attempted.params.get("reason_code") in get_args(DisputeType):
            kind = attempted.params["reason_code"]
        error = None
        if not self.escalated():
            documents = [m.document_id for m in self.case.conversation if m.document_id]
            package = context_package(
                stop.why,
                dispute_type=kind,
                facts=self.facts,
                calls=self.calls,
                evidence=[*self.case.disputed_txn_ids, *documents],
                proposal=stop.proposal,
                attempted=attempted,
                incomplete=". ".join(notes) or None,
            )
            params = {"reason": stop.why.reason, "context_package": package}
            record, _ = await self.client.call("escalate_to_analyst", params)
            self.calls.append(record)
            if record.status == "error":
                error = f"The case could not be escalated: {record.error_code}"
            else:
                escalation(stop.why.kind)
        sure = 0 if stop.why.kind == "failure" else stop.proposal.confidence if stop.proposal else 1
        proposal = Proposal(
            decision="escalate",
            dispute_type=kind,
            cited_clauses=[stop.why.clause],
            confidence=sure,
            rationale=stop.why.reason,
        )
        return proposal, error


async def investigate(case: CaseInput, client: Client, model: Model, run: int = 0) -> AgentRun:
    work = Investigation(case, client, model, run)
    error = None
    with case_request(client.case_id, "single"):
        try:
            proposal = await work.investigate()
            if work.escalated():
                escalation("agent")
        except Stop as stop:
            proposal, error = await work.hand_over(stop)
        except ModelError as problem:
            error = f"{type(problem).__name__}: {problem}"
            proposal, failed = await work.hand_over(Stop("the model is unavailable"))
            error = f"{error}. {failed}" if failed else error
    replayed = bool(work.replies) and all(reply.replayed for reply in work.replies)
    return AgentRun(
        proposal=proposal,
        plan=work.steps,
        tool_calls=work.calls,
        error=error,
        latency_seconds=work.seconds(),
        replayed=replayed,
        input_tokens=sum(reply.input_tokens for reply in work.replies),
        output_tokens=sum(reply.output_tokens for reply in work.replies),
        cost=sum(reply.cost for reply in work.replies),
        model=model.name,
        prompt_version=PROMPT,
    )
