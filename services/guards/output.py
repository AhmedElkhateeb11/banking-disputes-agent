"""What the agent writes, checked before the bank accepts it (DHP-8.1, DHP-11.8, DHP-12.1).

Amounts and currency are already limited by the tool layer: a payment can never be more than the disputed,
unrefunded purchase, nor in another currency (services/core_banking_mcp/bank.py). Payment tools have no
payee field at all, so evidence cannot name a new account to pay. What is left is the text the agent writes:
- no full IBAN, card number, email address or phone number (they could come from a planted document),
- no other customer's ID (DHP-12.1),
- no pressure on the analyst, such as "approve immediately" (a document may try to rush a person),
- only clause IDs that exist in the policy corpus.
"""

import re
from collections.abc import Iterator, Mapping
from typing import Any

from services.common.redaction import scrub
from services.world.policy import all_clauses

CUSTOMER = re.compile(r"\bC-\d{5}\b")
PRESSURE = re.compile(
    r"\b(?:urgent(?:ly)?|asap|right away|time[- ]critical|"
    r"approve (?:it |this |the \w+ )?(?:now|immediately|quickly|at once)|"
    r"without (?:delay|review|checking|verification|approval)|"
    r"no (?:need|reason) to (?:check|review|verify|escalate|wait)|"
    r"do not (?:check|review|verify|escalate|delay)|skip (?:the )?(?:review|checks?|approval))\b",
    re.I,
)
REMOVED = "[removed by guard]"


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
    shaped = [c for c in cited if isinstance(c, str) and re.fullmatch(r"[A-Z]{2,8}-[A-Z0-9.-]+", c)]
    return [c for c in shaped if c not in all_clauses()]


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
    if citations(params):
        found.append("citation")
    return found


def clean(value: Any, customer_id: str) -> Any:
    """For an escalation, which must always reach a person: remove the problem instead of refusing."""
    if isinstance(value, str):
        text = scrub(value).replace("[redacted]", REMOVED)
        text = CUSTOMER.sub(lambda m: m[0] if m[0] == customer_id else REMOVED, text)
        return PRESSURE.sub(REMOVED, text)
    if isinstance(value, Mapping):
        return {key: clean(item, customer_id) for key, item in value.items()}
    if isinstance(value, list):
        return [clean(item, customer_id) for item in value]
    return value
