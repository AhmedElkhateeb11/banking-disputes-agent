"""One agent with every tool: plan, look up the facts, act, decide. Also the baseline for three agents.

The policy is not in its prompt. It gets the clauses that searches found, and may cite no others.
"""

import json
import time
from contextlib import suppress
from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import Any, cast, get_args

from pydantic import Field, ValidationError

from services.agent.checks import NEEDS, PAYS, WorkOut, mismatch, missing_lookups, work_out
from services.agent.contract import AgentRun, CaseInput, Proposal, Reflection, ToolCall
from services.agent.escalation import Trigger, context_package, doubt, limits, over_limit
from services.agent.learning import MAX_REFLECTIONS, REFLECT, Lesson, examples, switches, versioned
from services.agent.model import Model, ModelError, Reply, ToolRequest
from services.agent.shared import (
    DOWN,
    PLAN_FIRST,
    BankFacts,
    Plan,
    Stop,
    problems,
    refusal,
    rules_text,
    said,
    screen,
    screen_case,
    shown,
)
from services.agent.shared import describe as describe
from services.common.telemetry import case_request, escalation, graph_node
from services.tools.client import Client
from services.tools.schema import (
    DESCRIPTIONS,
    INPUTS,
    READS,
    ROLES,
    WRITES,
)
from services.world.models import DisputeType

VERSION = "v7"
MAX_TOOL_CALLS = 12  # chosen by the model; the searches that code makes for every case are not counted
MAX_MODEL_CALLS = 14
MAX_SECONDS = 120
DECIDE = "submit_decision"
WORK_OUT = "work_out"
TOOLS = ROLES["single"] - {"get_case_state"}  # the conversation already holds everything in the case state


class Sums(WorkOut):
    confidence: float = Field(ge=0, le=1, description="How sure you are of the dispute type and the facts")


def prompt_version() -> str:
    return versioned(f"single-{VERSION}")


@cache
def system_prompt() -> str:
    """The same for every case, so the server reads it once."""
    return Path(f"prompts/single/{VERSION}.md").read_text(encoding="utf-8").strip()


@cache
def tool_schemas() -> list[dict[str, Any]]:
    described = [(name, DESCRIPTIONS[name], INPUTS[name].model_json_schema()) for name in sorted(TOOLS)]
    about = (
        "Calculator for the disputed amount and the dates. Use it once the facts are in, before any action."
    )
    described.append((WORK_OUT, about, Sums.model_json_schema()))
    described.append((DECIDE, "Submit the final decision. Call it once, last.", Proposal.model_json_schema()))
    return [
        {"type": "function", "function": {"name": name, "description": text, "parameters": schema}}
        for name, text, schema in described
    ]


class Investigation:
    def __init__(self, case: CaseInput, client: Client, model: Model, run: int) -> None:
        limits()  # a limit looser than the policy stops the agent here, before it does anything
        self.case, self.client, self.model, self.run = case, client, model, run
        self.started = time.monotonic()
        self.messages = [
            {"role": "system", "content": system_prompt()},
            {"role": "user", "content": f"{describe(case)}\n\n{PLAN_FIRST}"},
        ]
        self.bank = BankFacts(case=case)
        self.previous = ""
        self.replies: list[Reply] = []
        self.steps: list[str] = []
        self.version = prompt_version()
        self.refused: tuple[Trigger | None, Reflection] | None = None  # what to reflect on next
        self.unsure_at: int | None = None  # how many answers the agent had when it said it was unsure

    def seconds(self) -> float:
        """Time spent. A replayed answer comes at once, so count the model's original waiting time instead."""
        unseen = sum(reply.latency_seconds - reply.waited for reply in self.replies)
        return time.monotonic() - self.started + unseen

    async def ask(self, **options: Any) -> Reply:
        steps = len(self.replies) - len(self.bank.reflections)  # reflections have their own limit
        if steps >= MAX_MODEL_CALLS:
            raise Stop("step limit reached")
        if self.seconds() > MAX_SECONDS:
            raise Stop("time limit reached")
        reply = await self.model.ask(self.messages, prompt_version=self.version, run=self.run, **options)
        self.replies.append(reply)
        self.messages.append(said(reply))
        return reply

    async def plan(self) -> None:
        with graph_node("plan", "single") as span:
            reply = await self.ask(schema=Plan.model_json_schema())
            # The plan helps, but the investigation can do without it.
            with suppress(ValidationError):
                plan = Plan.model_validate_json(reply.content)
                self.bank.likely_type, self.steps = plan.likely_type, plan.steps
                span.set_attribute("plan.type", plan.likely_type)
                span.set_attribute("plan.steps", " | ".join(plan.steps)[:1000])
        with graph_node("retrieve", "single") as span:
            await self.bank.look_up_rules(self.client, self.bank.likely_type)
            await self.bank.remember(self.client)
            span.set_attribute("policy.clauses", len(self.bank.rules))
        parts = [
            f"# Policy clauses found for a {self.bank.likely_type} case\n\n{rules_text(self.bank.rules)}",
            f"# This customer's earlier outcomes\n\n{json.dumps(self.bank.remembered)}",
            examples(self.bank.likely_type),
            "Now investigate and decide, using the tools.",
        ]
        self.messages.append({"role": "user", "content": "\n\n".join(filter(None, parts))})

    def refuse(self, trigger: str, problem: str, why: Trigger | None = None) -> str:
        """Refuse the model's work and, with Reflexion on, remember to make it think about the reason."""
        if switches()["reflexion"] and not self.refused:
            self.refused = (
                why,
                Reflection.model_validate({"trigger": trigger, "problem": problem, "lesson": ""}),
            )
        return refusal(problem)

    async def reflect(self) -> None:
        """One round of Reflexion. After the last round a person takes over."""
        if not self.refused:
            return
        (why, what), self.refused = self.refused, None
        if len(self.bank.reflections) >= MAX_REFLECTIONS:
            raise Stop(why or f"still refused after {MAX_REFLECTIONS} reflections: {what.problem}")
        with graph_node("reflect", "single") as span:
            span.set_attribute("reflexion.trigger", what.trigger)
            span.set_attribute("reflexion.round", len(self.bank.reflections) + 1)
            self.messages.append({"role": "user", "content": REFLECT.format(problem=what.problem)})
            reply = await self.ask(schema=Lesson.model_json_schema())
            with suppress(ValidationError):
                lesson = Lesson.model_validate_json(reply.content)
                what = what.model_copy(update={"lesson": f"{lesson.mistake} {lesson.next_step}"})
        self.bank.reflections.append(what)
        self.messages.append({"role": "user", "content": "Now continue with the tools."})

    def unsure(self, confidence: float) -> str | None:
        """Low confidence sends the agent back to look further. Saying a higher number is not enough."""
        if not switches()["reflexion"]:
            return None  # then a doubtful decision goes to a person at once, as before
        limit = limits()["confidence"]
        reason = f"The agent's confidence is {confidence}, below {limit}."
        if Decimal(str(confidence)) >= limit:
            if self.unsure_at is not None and self.bank.answers() <= self.unsure_at:
                raise Stop(Trigger("low_confidence", "DHP-11.4", "The confidence rose without a new fact."))
            self.unsure_at = None
            return None
        self.unsure_at = self.bank.answers()
        self.bank.sums = None  # an earlier calculation does not count any more: no action or decision on it
        problem = (
            f"Your confidence is {confidence}. Below {limit} a person has to decide. "
            f"Look up what would settle it, then call {WORK_OUT} again."
        )
        return self.refuse("low_confidence", problem, Trigger("low_confidence", "DHP-11.4", reason))

    async def use(self, request: ToolRequest) -> str:
        """Run one tool. Mistakes go back to the model as text, so it can correct them."""
        if request.name not in TOOLS or request.arguments is None:
            return refusal("Unknown tool or unreadable arguments")
        if request.name in WRITES and not self.bank.sums:
            return refusal(f"Call {WORK_OUT} before any action")
        if self.escalated() and request.name in WRITES:
            return refusal(f"The case is with an analyst now (DHP-11.1). Call {DECIDE}.")
        if request.name in PAYS.values() and self.too_high(request.arguments):
            return refusal("The disputed amount is over the escalation limit (DHP-11.2). Escalate instead.")
        # A case that goes to a person may still get a freeze (DHP-11.1).
        judged = WRITES.keys() - {"escalate_to_analyst", "freeze_card"}
        if request.name in judged and (why := self.bank.rule(request.arguments)):
            raise Stop(why, attempted=ToolCall(tool=request.name, params=request.arguments))
        if problem := self.against_dates(request.name, request.arguments):
            return self.refuse("policy_contradiction", problem)
        if request.name in WRITES:
            cited = request.arguments.get("cited_clauses")
            listed = cited if isinstance(cited, list) else []
            if problem := self.bank.not_retrieved(listed, request.arguments):
                return self.refuse("clause_not_retrieved", problem)
        signature = request.name + json.dumps(request.arguments, sort_keys=True)
        if signature == self.previous:
            raise Stop("loop: the same tool was called twice in a row with the same values")
        self.previous = signature
        if sum(not call.automatic for call in self.bank.calls) >= MAX_TOOL_CALLS:
            raise Stop("tool call limit reached")
        record, result = await self.client.call(request.name, request.arguments)
        self.bank.calls.append(record)
        self.bank.observe(request.name, result)
        if why := screen(request.name, request.arguments, result):
            raise Stop(why)
        return shown(result)

    def escalated(self) -> bool:
        return any(c.tool == "escalate_to_analyst" and c.status == "ok" for c in self.bank.calls)

    def against_dates(self, tool: str, params: dict[str, Any]) -> str | None:
        """Why the dates do not allow this action. The model cannot overrule them."""
        decision = next((d for d, name in NEEDS.items() if name == tool), None)
        if tool == "close_case":
            decision = params.get("outcome")
        named = params.get("reason_code")
        kind = cast(DisputeType, named) if named in get_args(DisputeType) else self.bank.likely_type
        return self.bank.ruled_out(decision, kind)

    def too_high(self, payment: dict[str, Any]) -> bool:
        """Check the payment as well as the sums: the model may have left the amount out of the sums."""
        with suppress(ArithmeticError):
            amount = Decimal(str(payment.get("amount")))
            if amount.is_finite() and over_limit(amount, payment.get("currency", self.bank.currency)):
                return True
        return bool(self.bank.sums and self.bank.sums["over_escalation_limit"])

    async def calculate(self, request: ToolRequest) -> str:
        if missing := missing_lookups(self.case, self.bank.calls):
            return refusal(f"Look these up first: {', '.join(missing)}")
        try:
            sums = Sums.model_validate(request.arguments)
            self.bank.stated = sums.stated()
        except ValidationError as error:
            return problems(error)
        except ValueError:
            return refusal("Dates must exist")
        checks = self.bank.dates(sums.dispute_type)
        if any(c.needs_merchant for c in checks):
            merchant = next(iter(self.bank.disputed.values())).merchant_id
            if any(c.tool == "get_merchant_profile" and c.error_code in DOWN for c in self.bank.calls):
                raise Stop("get_merchant_profile did not answer, and an advisory could extend the deadline")
            return refusal(f"Look these up first: get_merchant_profile({merchant})")
        if problem := self.unsure(sums.confidence):
            return problem
        self.bank.likely_type = sums.dispute_type
        answer = work_out(sums, checks)
        if found := await self.bank.look_up_rules(self.client, sums.dispute_type):
            answer["policy"] = rules_text(found)  # the type is another one than planned
        self.bank.sums, self.bank.currency, self.bank.facts = answer, sums.currency, sums.facts
        return json.dumps(answer)

    def decide(self, request: ToolRequest) -> tuple[Proposal | None, str]:
        """Accept a decision only if the actions for it were taken."""
        try:
            proposal = Proposal.model_validate(request.arguments)
        except ValidationError as error:
            return None, self.refuse("failed_validation", problems(error))
        if not self.bank.sums:
            return None, refusal(f"Call {WORK_OUT} before deciding")
        if not proposal.cited_clauses:
            # Name the field: told only to "cite the clauses", the model kept citing them in the rationale.
            empty = (
                f"`cited_clauses` is empty. Call {DECIDE} again with the same values and list every clause "
            )
            empty += "you relied on in `cited_clauses`. Naming them in the rationale is not enough."
            return None, self.refuse("failed_validation", empty)
        person = self.escalated() or proposal.decision == "escalate"
        if problem := self.bank.not_retrieved(proposal.cited_clauses, proposal.rationale, to_a_person=person):
            return None, self.refuse("clause_not_retrieved", problem)
        if problem := mismatch(proposal, self.bank.calls):
            return None, self.refuse("failed_validation", problem)
        if self.escalated():  # the case is with a person now, so no other outcome is possible (DHP-11.1)
            return proposal.model_copy(update={"decision": "escalate"}), "{}"
        if why := self.bank.rule(request.arguments or {}) or doubt(proposal):
            raise Stop(why, proposal)
        if problem := self.bank.ruled_out(proposal.decision, proposal.dispute_type):
            return None, self.refuse("policy_contradiction", problem)
        return proposal, "{}"

    async def investigate(self) -> Proposal:
        if why := screen_case(self.case):
            raise Stop(why)
        await self.plan()
        with graph_node("investigate", "single"):
            while True:
                reply = await self.ask(tools=tool_schemas())
                if not reply.tool_requests:
                    acted = any(call.tool in WRITES and call.status != "error" for call in self.bank.calls)
                    nudge = f"Not finished: call {DECIDE} now." if acted else "Continue with the tools."
                    nudge += f" The case only ends with {DECIDE}."
                    self.messages.append({"role": "user", "content": nudge})
                decision = None
                for request in reply.tool_requests:
                    if self.bank.down and request.name not in READS:
                        continue  # finish looking things up, but do not act or decide without that system
                    if request.name == DECIDE:
                        decision, answer = self.decide(request)
                    elif request.name == WORK_OUT:
                        answer = await self.calculate(request)
                    else:
                        answer = await self.use(request)
                    self.messages.append({"role": "tool", "tool_call_id": request.id, "content": answer})
                if self.bank.down:
                    raise Stop(
                        f"These bank systems did not answer: {', '.join(dict.fromkeys(self.bank.down))}"
                    )
                if decision:
                    return decision
                await self.reflect()

    async def hand_over(self, stop: Stop) -> tuple[Proposal, str | None]:
        """Never fail silently: escalate with what is known. Also returns an error if even that failed."""
        missing = missing_lookups(self.case, self.bank.calls)
        notes = [stop.why.reason] if stop.why.kind == "failure" else []
        if stop.why.kind == "failure" and (rule := self.bank.rule({})):
            # The case had to go to a person anyway, and that is the reason the analyst needs to see first.
            stop = Stop(rule, stop.proposal, stop.attempted)
        notes += [f"Not looked up: {', '.join(missing)}"] if missing else []
        attempted = stop.attempted
        kind = stop.proposal.dispute_type if stop.proposal else self.bank.likely_type
        if attempted and attempted.params.get("reason_code") in get_args(DisputeType):
            kind = attempted.params["reason_code"]
        error = None
        if not self.escalated():
            documents = [m.document_id for m in self.case.conversation if m.document_id]
            package = context_package(
                stop.why,
                dispute_type=kind,
                facts=self.bank.facts,
                calls=self.bank.calls,
                evidence=[*self.case.disputed_txn_ids, *documents],
                proposal=stop.proposal,
                attempted=attempted,
                incomplete=". ".join(notes) or None,
            )
            params = {"reason": stop.why.reason, "context_package": package}
            record, _ = await self.client.call("escalate_to_analyst", params)
            self.bank.calls.append(record)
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
        tool_calls=work.bank.calls,
        error=error,
        latency_seconds=work.seconds(),
        replayed=replayed,
        input_tokens=sum(reply.input_tokens for reply in work.replies),
        output_tokens=sum(reply.output_tokens for reply in work.replies),
        cost=sum(reply.cost for reply in work.replies),
        model=model.name,
        prompt_version=work.version,
        reflections=work.bank.reflections,
    )
