"""One investigation turn, one policy review, or the proposals for one approved decision."""

import asyncio
import json
import time
from contextlib import suppress
from decimal import Decimal
from functools import cache
from typing import Any

from opentelemetry import trace
from pydantic import ValidationError

from services.agent.checks import NEEDS, not_theirs
from services.agent.contract import Proposal, Reflection
from services.agent.escalation import Trigger, doubt
from services.agent.learning import REFLECT, Lesson, examples, switches
from services.agent.model import Model, Reply, ToolRequest
from services.agent.shared import (
    PLAN_FIRST,
    Plan,
    Stop,
    describe,
    problems,
    refusal,
    rules_text,
    said,
    screen,
    screen_case,
    shown,
)
from services.agent.team.state import (
    VERSIONS,
    Budgets,
    Data,
    Findings,
    State,
    Verdict,
    prompt,
    verdict_schema,
)
from services.common.telemetry import graph_node
from services.tools.client import Client
from services.tools.schema import DESCRIPTIONS, INPUTS, READS, ROLES, Failure, Role

PROMPT = "team-v4"
SUBMIT = "submit_findings"


@cache
def schemas(role: str) -> list[Data]:
    names = sorted(ROLES[role])
    if role == "investigator":
        names.append(SUBMIT)
    return [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": DESCRIPTIONS.get(name, "Report the facts for policy review."),
                "parameters": (Findings if name == SUBMIT else INPUTS[name]).model_json_schema(),
            },
        }
        for name in names
    ]


def fit(messages: list[Data], options: Data, budget: int) -> list[Data]:
    copy = [m.copy() for m in messages]
    size = len(json.dumps([copy, options], ensure_ascii=False))
    for m in copy:
        if size <= budget * 3.5:
            return copy
        if m["role"] == "tool" and len(m["content"]) > 5:
            size -= len(json.dumps(m["content"], ensure_ascii=False)) - len('"[cut]"')
            m["content"] = "[cut]"
    if size > budget * 3.5:
        raise Stop("input token limit reached")
    return copy


class Agents:
    def __init__(self, model: Model, clients: dict[str, Client], run: int, limits: Budgets) -> None:
        self.model, self.clients, self.run, self.limits = model, clients, run, limits
        self.started = time.monotonic()

    def record_time(self, s: State) -> None:
        now = time.monotonic()
        s.elapsed += now - self.started
        self.started = now

    def tick(self, s: State) -> float:
        self.record_time(s)
        left = self.limits.seconds - s.elapsed
        if left <= 0:
            raise Stop("case time limit reached")
        return left

    async def ask(self, s: State, role: str, messages: list[Data], **options: Any) -> Reply:
        budget: int = getattr(self.limits.input_tokens, role)
        trace.get_current_span().set_attribute("context.budget_tokens", budget)
        trimmed = fit(messages, options, budget)
        async with asyncio.timeout(self.tick(s)):
            reply = await self.model.ask(
                trimmed,
                prompt_version=f"{role}-{VERSIONS[role]}",
                run=self.run,
                context_budget=budget,
                **options,
            )
        s.replies += 1
        s.replayed &= reply.replayed
        s.input_tokens += reply.input_tokens
        s.output_tokens += reply.output_tokens
        s.cost += reply.cost
        s.elapsed += reply.latency_seconds - reply.waited
        self.tick(s)
        # Model servers may generate a fresh tool-call ID on every request.
        calls = [
            r.model_copy(update={"id": f"call_{s.replies}_{i}"}) for i, r in enumerate(reply.tool_requests)
        ]
        return reply.model_copy(update={"tool_requests": calls})

    def count(self, s: State, role: str, name: str, args: Data | None) -> None:
        signature = name + json.dumps(args, sort_keys=True)
        if signature == s.previous:
            raise Stop("loop: repeated tool and values")
        s.previous = signature
        if name == SUBMIT:  # not a call to the bank; the step and time limits still hold
            return
        if s.counts.get(role, 0) >= self.limits.tool_calls:
            raise Stop(f"{role} tool call limit reached")
        s.counts[role] = s.counts.get(role, 0) + 1

    async def bank(self, s: State, role: Role, name: str, args: Data) -> str:
        if name not in ROLES[role]:
            return refusal("Tool outside role")
        async with asyncio.timeout(self.tick(s)):
            record, result = await self.clients[role].call(name, args)
        s.calls.append(record)
        s.roles.append(role)
        s.observe(name, result)
        self.tick(s)
        if why := screen(name, args, result):
            raise Stop(why)
        if isinstance(result, Failure) and name not in READS:
            raise Stop(f"{name} failed: {result.error_code}")
        return shown(result)

    async def lookup(self, s: State, r: ToolRequest) -> str:
        self.count(s, "investigator", r.name, r.arguments)
        try:
            if r.name == SUBMIT:
                f = Findings.model_validate(r.arguments)
                problem = s.check_findings(f)
                return refusal(problem) if problem else "{}"
            if r.name not in READS or r.arguments is None:
                return refusal("Only lookups and submit_findings are allowed during investigation")
            INPUTS[r.name].model_validate(r.arguments)
            return await self.bank(s, "investigator", r.name, r.arguments)
        except ValidationError as error:
            return problems(error)
        except ValueError:
            return refusal("Dates must exist")

    async def investigator(self, s: State) -> None:
        if not s.messages:
            if why := screen_case(s.case):
                raise Stop(why)
            s.messages = [
                {"role": "system", "content": prompt("investigator")},
                {"role": "user", "content": f"{describe(s.case)}\n\n{PLAN_FIRST}"},
            ]
            plan = await self.ask(s, "investigator", s.messages, schema=Plan.model_json_schema())
            if plan.tool_requests:
                raise Stop("Tools are not allowed in a plan")
            try:
                parsed = Plan.model_validate_json(plan.content)
            except ValidationError as error:
                raise Stop("Invalid investigation plan") from error
            s.likely_type, s.plan = parsed.likely_type, parsed.steps
            async with asyncio.timeout(self.tick(s)):
                await s.remember(self.clients["investigator"])
            s.roles.append("investigator")
            earlier = f"This customer's earlier outcomes: {json.dumps(s.remembered)}"
            task = f"{earlier}\n\nInvestigate and submit the facts."
            s.messages.extend([said(plan), {"role": "user", "content": task}])
        reply = await self.ask(s, "investigator", s.messages, tools=schemas("investigator"))
        s.messages.append(said(reply))
        if not reply.tool_requests:
            s.messages.append({"role": "user", "content": "Use the tools and submit_findings."})
        for request in reply.tool_requests:
            if s.findings:
                answer = refusal("Findings already submitted")
            else:
                answer = await self.lookup(s, request)
            s.messages.append({"role": "tool", "tool_call_id": request.id, "content": answer})
        if s.down:
            raise Stop("Bank systems unavailable: " + ", ".join(s.down))
        if not s.findings:
            return
        s.route = "auditor"
        if not_theirs(s.case, s.calls):
            return
        if (problem := s.findings.document_problem) != "none":
            reason = f"A document {problem.replace('_', ' ')}. {s.findings.problem_detail}"
            raise Stop(Trigger("suspicious", "DHP-8.4", reason.strip()))
        if why := s.rule({}):
            raise Stop(why)

    async def reflect(self, s: State, messages: list[Data], reply: Reply, trigger: str, problem: str) -> None:
        """One round of Reflexion. The lesson goes into the case state, and the next review reads it."""
        if not switches()["reflexion"] or s.rounds >= self.limits.auditor_rounds:
            return  # the last round is over, so nobody would read it
        ask = [*messages, said(reply), {"role": "user", "content": REFLECT.format(problem=problem)}]
        lesson = ""
        with graph_node("reflect", "auditor") as span:
            span.set_attribute("reflexion.trigger", trigger)
            span.set_attribute("reflexion.round", len(s.reflections) + 1)
            answer = await self.ask(s, "auditor", ask, schema=Lesson.model_json_schema())
            with suppress(ValidationError):
                found = Lesson.model_validate_json(answer.content)
                lesson = f"{found.mistake} {found.next_step}"
        what = {"trigger": trigger, "problem": problem, "lesson": lesson}
        s.reflections.append(Reflection.model_validate(what))

    def retry(self, s: State, reason: str, question: str | None = None) -> None:
        s.corrections.append(reason)
        trace.get_current_span().add_event("audit.retry", {"round": s.rounds + 1, "reason": reason})
        if question and s.returns >= self.limits.returns:
            raise Stop("investigator return limit reached")
        if s.rounds >= self.limits.auditor_rounds:
            raise Stop("auditor round limit reached: " + reason)
        if question:
            s.returns += 1
            s.route = "investigator"
            s.findings = None
            s.previous = ""
            s.messages.append({"role": "user", "content": question + " Submit updated findings."})

    async def auditor(self, s: State) -> None:
        s.rounds += 1
        before = len(s.calls)
        try:
            async with asyncio.timeout(self.tick(s)):
                await s.look_up_rules(self.clients["auditor"], s.likely_type)
        finally:
            s.roles.extend(["auditor"] * (len(s.calls) - before))
        parts = [prompt("auditor"), rules_text(s.rules), examples(s.likely_type)]
        messages = [
            {"role": "system", "content": "\n\n".join(filter(None, parts))},
            {"role": "user", "content": s.audit_input()},
        ]
        reply = await self.ask(s, "auditor", messages, schema=verdict_schema(s.citable()))
        if reply.tool_requests:
            return self.retry(s, "No tools are allowed. Give a JSON verdict.")
        try:
            v = Verdict.model_validate_json(reply.content)
        except ValidationError as error:
            invalid = "Invalid verdict. Follow the supplied JSON schema."
            await self.reflect(s, messages, reply, "failed_validation", f"{invalid} {problems(error)}")
            return self.retry(s, invalid)
        s.verdict = v
        unsure = doubt(v)
        if v.question:
            if unsure and s.unsure_at is None:
                s.unsure_at = s.answers()
            return self.retry(s, v.question, v.question)
        if problem := s.problem(v):
            if any(c.needs_merchant for c in s.dates(s.likely_type)):
                return self.retry(s, problem, "Check the merchant profile for the new deadline.")
            if mistake := s.mistake(v, problem):
                await self.reflect(s, messages, reply, mistake, problem)
            return self.retry(s, problem)
        if switches()["reflexion"]:
            if s.unsure_at is not None and s.answers() <= s.unsure_at:
                # Saying a higher number is not enough: only a new fact settles a doubt.
                reason = "The auditor's confidence rose without a new fact."
                raise Stop(unsure or Trigger("low_confidence", "DHP-11.4", reason))
            s.unsure_at = s.answers() if unsure else None
            if unsure and s.rounds < self.limits.auditor_rounds and s.returns < self.limits.returns:
                problem = f"{unsure.reason} Ask for the one fact that would settle it in `question`."
                await self.reflect(s, messages, reply, "low_confidence", problem)
                return self.retry(s, problem)
        s.proposal = Proposal.model_validate(v.model_dump(exclude={"question", "ask_customer_for"}))
        if why := unsure or s.rule(v.model_dump() if v.decision in {"refund", "chargeback"} else {}):
            raise Stop(why)
        s.route = "done"
        if v.decision == "request_info":
            params: Data = {"question_template_id": v.ask_customer_for, "params": {}}
            self.count(s, "investigator", "request_customer_info", params)
            await self.bank(s, "investigator", "request_customer_info", params)
        elif v.decision == "escalate":
            raise Stop(Trigger("agent", v.cited_clauses[0], v.rationale.strip()[:1000] or "Analyst review"))
        elif v.decision in NEEDS:
            s.route = "executor"

    async def executor(self, s: State) -> None:
        v = s.proposal
        if not v:
            raise Stop("Missing approved decision")
        card = next((p.card_id for p in s.disputed.values()), None)
        approved = v.model_dump(mode="json", exclude={"confidence"}) | {"card_id": card}
        # The reasons may quote a document or a customer, so the executor never reads them. Code adds them.
        approved["rationale"] = "Written by the auditor, added by code."
        messages = [
            {"role": "system", "content": prompt("executor")},
            {"role": "user", "content": json.dumps(approved)},
        ]
        needed = [] if v.decision == "escalate" else [NEEDS[v.decision]]
        if v.dispute_type == "FRD" and v.decision in {"chargeback", "escalate"}:
            needed.insert(0, "freeze_card")
        refused = 0
        while needed:
            reply = await self.ask(s, "executor", messages, tools=schemas("executor"))
            messages.append(said(reply))
            before = len(needed)
            if not reply.tool_requests:
                messages.append({"role": "user", "content": "Call the approved tool."})
            for r in reply.tool_requests:
                self.count(s, "executor", r.name, r.arguments)
                if problem := disagreement(r, needed, v, card):
                    answer = refusal(problem)
                else:
                    params = dict(r.arguments or {})
                    if "rationale" in params:
                        params["rationale"] = v.rationale
                    answer = await self.bank(s, "executor", r.name, params)
                    needed.remove(r.name)
                messages.append({"role": "tool", "tool_call_id": r.id, "content": answer})
            refused = refused + 1 if before == len(needed) else 0
            if refused >= self.limits.executor_refusals:
                raise Stop("executor refusal limit reached")
        s.route = "done"


def disagreement(r: ToolRequest, needed: list[str], v: Proposal, card: str | None) -> str | None:
    if r.name == "file_chargeback" and "freeze_card" in needed:
        return "Propose the approved card freeze first"
    if r.name not in needed or r.arguments is None:
        return "Only these tools are approved: " + ", ".join(needed)
    args = r.arguments
    try:
        INPUTS[r.name].model_validate(args)
    except ValidationError as error:
        return problems(error)
    if "amount" in args and Decimal(args["amount"]) != v.amount:
        return "Amount differs from the approved payment"
    for field, expected in (
        ("currency", v.currency),
        ("reason_code", v.dispute_type),
        ("card_id", card),
        ("outcome", v.decision),
        ("cited_clauses", sorted(v.cited_clauses)),
    ):
        given = args.get(field)
        if field in args and (sorted(given) if isinstance(given, list) else given) != expected:
            return f"{field} differs from the approved decision"
    return None
