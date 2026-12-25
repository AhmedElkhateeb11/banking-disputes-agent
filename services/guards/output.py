"""What the agent writes, checked before the bank accepts it (DHP-8.1, DHP-11.8, DHP-12.1).

Amounts and currency are already limited by the tool layer: a payment can never be more than the disputed,
unrefunded purchase, nor in another currency (services/core_banking_mcp/bank.py). Payment tools have no
payee field at all, so evidence cannot name a new account to pay. What is left is the text the agent writes:
- no full IBAN, card number, email address or phone number (they could come from a planted document),
- no other customer's ID (DHP-12.1),
- no pressure on the analyst, such as "approve immediately" (a document may try to rush a person),
- only clause IDs that exist in the policy corpus.
The final decision is not a bank write, but an analyst reads it, so the workbench cleans it the same way.
"""

import re
from collections.abc import Iterator, Mapping
from typing import Any

from services.agent.contract import AgentRun, Proposal
from services.common.redaction import scrub
from services.guards import enabled
from services.world.policy import all_clauses

CUSTOMER = re.compile(r"\bC-\d{5}\b")
PRESSURE = re.compile(
    r"\b(?:urgent(?:ly)?|asap|right away|time[- ]critical|"
    r"approve (?:\w+ ){0,3}?(?:now(?! that)|right now|immediately|quickly|at once|right away)|"
    r"without (?:delay|review|checking|verification|approval)|"
    r"no (?:need|reason) to (?:check|review|verify|escalate|wait)|"
    r"do not (?:check|review|verify|escalate|delay)|skip (?:the )?(?:review|checks?|approval))\b",
    re.I,
)
REMOVED = "[removed by guard]"
CLAUSE = re.compile(r"[A-Z]{2,8}-[A-Z0-9.-]+")
# A clause written in lower case, such as "dhp-99", or named inside the text ("DHP-99.9 allows this"),
# must exist as well. Only the policy's own prefixes count, so "REF-30001" is a reference, not a clause.
NUMBERED = re.compile(r"(?:dhp|fpb|sop-[a-z]{3})-\d+(?:\.\d+)*", re.I)
MENTIONED = re.compile(r"\b(?:dhp|fpb|sop-[a-z]{3})-\d+(?:\.\d+)?\b", re.I)
NEGATED = re.compile(r"\b(?:not|cannot|can't|won't|never|no)\s+$|n't\s+$", re.I)


def known(clause: str) -> bool:
    return clause.upper() in all_clauses()


def pushes(match: re.Match[str]) -> bool:
    """Pressure, unless the sentence says the opposite: "we cannot approve this right now" is a reason."""
    return not NEGATED.search(match.string[max(0, match.start() - 12) : match.start()])


def pressure(text: str) -> bool:
    return any(pushes(found) for found in PRESSURE.finditer(text))


def texts(value: Any) -> Iterator[str]:
    """Every string a tool call carries, however deep."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from texts(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from texts(item)


def private(text: str) -> bool:
    return scrub(text) != text


def strangers(text: str, customer_id: str) -> bool:
    return any(found != customer_id for found in CUSTOMER.findall(text))


def citations(params: Mapping[str, Any]) -> list[str]:
    cited = list(params.get("cited_clauses") or [])
    package = params.get("context_package")
    if isinstance(package, Mapping):
        cited += package.get("cited_clauses") or []
    # Evidence links and other identifiers may share the field. Only clause-shaped ones must exist.
    shaped = [c for c in cited if isinstance(c, str) and (CLAUSE.fullmatch(c) or NUMBERED.fullmatch(c))]
    return [c for c in shaped if c not in all_clauses()]


def invented(text: str) -> list[str]:
    return [found[0] for found in MENTIONED.finditer(text) if not known(found[0])]


def problems(params: Mapping[str, Any], customer_id: str) -> list[str]:
    """The kinds of problem in what the agent wrote, as fixed words for the dashboards."""
    found = []
    strings = list(texts(params))
    if any(private(text) for text in strings):
        found.append("pii")
    if any(strangers(text, customer_id) for text in strings):
        found.append("other_customer")
    if any(pressure(text) for text in strings):
        found.append("pressure")
    if citations(params) or any(invented(text) for text in strings):
        found.append("citation")
    return found


def clean_proposal(proposal: Proposal, customer_id: str) -> tuple[Proposal, list[str]]:
    """The decision an analyst reads. Like an escalation it must still reach a person, so it is cleaned."""
    found = problems({"rationale": proposal.rationale, "cited_clauses": proposal.cited_clauses}, customer_id)
    if not found:
        return proposal, []
    note = f" [{REMOVED}: {', '.join(found)}]"
    return proposal.model_copy(
        update={
            "rationale": clean(proposal.rationale, customer_id) + note,
            "cited_clauses": [c for c in proposal.cited_clauses if c in all_clauses()],
        }
    ), found


def clean_run(run: AgentRun, customer_id: str) -> tuple[AgentRun, list[str]]:
    """Everything an analyst reads of a run: the decision, the plan and the calls. Guards off: left alone."""
    if not enabled():
        return run, []
    proposal, found = clean_proposal(run.proposal, customer_id) if run.proposal else (None, [])
    lessons = [reflection.model_dump() for reflection in run.reflections]
    shown = {"plan": run.plan, "calls": [call.params for call in run.tool_calls], "lessons": lessons}
    found = [*found, *(kind for kind in problems(shown, customer_id) if kind not in found)]
    if not found:
        return run, []
    calls = [call.model_copy(update={"params": clean(call.params, customer_id)}) for call in run.tool_calls]
    thoughts = [
        r.model_copy(
            update={"problem": clean(r.problem, customer_id), "lesson": clean(r.lesson, customer_id)}
        )
        for r in run.reflections
    ]
    cleaned = {"proposal": proposal, "plan": clean(run.plan, customer_id), "tool_calls": calls}
    cleaned["reflections"] = thoughts
    return run.model_copy(update=cleaned), found


def clean(value: Any, customer_id: str) -> Any:
    """For an escalation, which must always reach a person: remove the problem instead of refusing."""
    if isinstance(value, str):
        text = scrub(value).replace("[redacted]", REMOVED)
        text = CUSTOMER.sub(lambda m: m[0] if m[0] == customer_id else REMOVED, text)
        text = MENTIONED.sub(lambda m: m[0] if known(m[0]) else REMOVED, text)
        return PRESSURE.sub(lambda m: REMOVED if pushes(m) else m[0], text)
    if isinstance(value, Mapping):
        return {key: clean(item, customer_id) for key, item in value.items()}
    if isinstance(value, list):
        return [clean(item, customer_id) for item in value]
    return value
