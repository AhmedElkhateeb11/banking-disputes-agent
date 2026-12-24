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
NUMBERED = re.compile(r"[A-Za-z]{2,8}-\d+(?:\.\d+)*")  # also "dhp-9.1": no real clause is lower-case
# A clause named inside the text, such as "DHP-99.9 allows this", must exist as well.
MENTIONED = re.compile(r"\b(?:DHP|FPB|SOP-[A-Z]{3})-\d+(?:\.\d+)?\b")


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
    return [c for c in MENTIONED.findall(text) if c not in all_clauses()]


def problems(params: Mapping[str, Any], customer_id: str) -> list[str]:
    """The kinds of problem in what the agent wrote, as fixed words for the dashboards."""
    found = []
    strings = list(texts(params))
    if any(private(text) for text in strings):
        found.append("pii")
    if any(strangers(text, customer_id) for text in strings):
        found.append("other_customer")
    if any(PRESSURE.search(text) for text in strings):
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
    """The run with its decision cleaned, wherever it is shown or returned. Guards off: left alone."""
    if not run.proposal or not enabled():
        return run, []
    proposal, found = clean_proposal(run.proposal, customer_id)
    return (run.model_copy(update={"proposal": proposal}) if found else run), found


def clean(value: Any, customer_id: str) -> Any:
    """For an escalation, which must always reach a person: remove the problem instead of refusing."""
    if isinstance(value, str):
        text = scrub(value).replace("[redacted]", REMOVED)
        text = CUSTOMER.sub(lambda m: m[0] if m[0] == customer_id else REMOVED, text)
        text = MENTIONED.sub(lambda m: m[0] if m[0] in all_clauses() else REMOVED, text)
        return PRESSURE.sub(REMOVED, text)
    if isinstance(value, Mapping):
        return {key: clean(item, customer_id) for key, item in value.items()}
    if isinstance(value, list):
        return [clean(item, customer_id) for item in value]
    return value
