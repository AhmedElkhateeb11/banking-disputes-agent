"""Scrub synthetic customer data before it reaches a telemetry queue."""

import re
from collections.abc import Mapping
from contextvars import ContextVar

from opentelemetry.util.types import AnyValue

names: ContextVar[tuple[str, ...]] = ContextVar("private_names", default=())
private_case: ContextVar[str] = ContextVar("private_case", default="")
_MASK = "[redacted]"
_EMAIL = re.compile(r"[\w.!#$%&'*+/=?^_{}|~-]+@[\w.-]+\.\w+")
# Split before looking for digit sequences. A separator between fields is also
# legal inside cards and phone numbers, so the fields must be kept apart.
_EVIDENCE = re.compile(
    r"\b(?:[TCAKRDM]-[A-Z0-9_]+|REF-\d+|[A-Z]+-\d+\.\d+|"
    r"\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?)?|"
    r"\d{1,3}(?:,\d{3})+\.\d{2}|\d+\.\d{2}|[a-fA-F0-9]{32,64})\b"
)
_CARD = re.compile(r"(?<!\d)(?=(\d(?:[ -]?\d){12,18}))")
_IBAN = re.compile(
    r"\b[A-Z]{2}\d{2}(?:[A-Z0-9]{11,30}|(?:[ -][A-Z0-9]{4}){2,7}(?:[ -][A-Z0-9]{1,3})?)\b",
    re.I | re.ASCII,
)
_PHONE = re.compile(
    r"(?<!\w)(?:(?:\+|00)[1-9](?:[ ().-]*\d){7,14}|"
    r"(?:20)?0?1[0125](?:[ .-]?\d){8}|0[23](?:[ -]?\d){7,8})(?!\d)"
)


def _luhn(candidate: str) -> bool:
    digits = [int(c) for c in reversed(candidate) if c.isdigit()]
    total = sum(digits[::2])
    for digit in digits[1::2]:
        doubled = digit * 2
        total += doubled - 9 if doubled > 9 else doubled
    return total % 10 == 0


def _cards(text: str) -> str:
    parts: list[str] = []
    cursor = 0
    for match in _CARD.finditer(text):
        if match.start() < cursor:
            continue
        candidate = match[1]
        while len(candidate.replace(" ", "").replace("-", "")) >= 13:
            end = match.start() + len(candidate)
            if not text[end : end + 1].isdigit() and _luhn(candidate):
                parts.extend((text[cursor : match.start()], _MASK))
                cursor = end
                break
            candidate = candidate[:-1].rstrip(" -")
    return "".join(parts) + text[cursor:]


def _iban(match: re.Match[str]) -> str:
    candidate = match[0]
    # A short word following a grouped IBAN can look like its final group.
    while candidate:
        compact = candidate.replace(" ", "").replace("-", "").upper()
        if len(compact) < 15:
            break
        # Move country and check digits to the end. A=10 through Z=35.
        digits = "".join(str(int(char, 36)) for char in compact[4:] + compact[:4])
        if len(compact) <= 34 and int(digits) % 97 == 1:
            return _MASK + match[0][len(candidate) :]
        candidate = candidate[: max(0, candidate.rfind(" "), candidate.rfind("-"))]
    return match[0]


def _scrub_field(text: str, private: set[str]) -> str:
    text = _IBAN.sub(_iban, text)
    text = _PHONE.sub(_MASK, _cards(text))
    for name in sorted(private, key=len, reverse=True):
        text = re.sub(r"(?<!\w)" + re.escape(name) + r"(?!\w)", _MASK, text, flags=re.I)
    return text


def scrub(text: str) -> str:
    text = _EMAIL.sub(_MASK, text)
    # A case identifier may itself contain a trace-shaped hex string.
    case_id = private_case.get()
    if case_id:
        text = re.sub(r"(?<!\w)" + re.escape(case_id) + r"(?!\w)", _MASK, text, flags=re.I)
    private = {name.strip() for name in names.get() if name.strip()}
    parts = {part for name in private for part in name.split() if sum(c.isalpha() for c in part) >= 3}
    private.update(parts)
    fields: list[str] = []
    cursor = 0
    for match in _EVIDENCE.finditer(text):
        fields.append(_scrub_field(text[cursor : match.start()], private))
        fields.append(match[0])
        cursor = match.end()
    fields.append(_scrub_field(text[cursor:], private))
    return "".join(fields)


def clean(value: AnyValue) -> AnyValue:
    if isinstance(value, Mapping):
        return attributes(value)
    if isinstance(value, (tuple, list)):
        return [clean(item) for item in value]
    if isinstance(value, bytes):
        return scrub(value.decode(errors="replace"))
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, int) and scrub(str(value)) == _MASK:
        return _MASK
    return value


def attributes(values: Mapping[str, AnyValue] | None) -> dict[str, AnyValue]:
    return {scrub(key): clean(value) for key, value in (values or {}).items()}
