import json
import random
import re
from pathlib import Path

import pytest
import yaml

from scripts.telemetry_smoke import MASKED_PROBE, PROBE
from services.common.redaction import clean, names, scrub


@pytest.mark.parametrize(
    "value",
    [
        "4222222222222",
        "4111-1111-1111-1111",
        "4000000000000000006",
        "GB82 WEST 1234 5698 7654 32",
        "EG380019000500000000263180002",
        "01012345678",
        "011 1234 5678",
        "+20 12 1234 5678",
        "+1 (202) 555-0100",
        "0044 20 7946 0958",
        "user+alias@example.invalid",
    ],
)
def test_private(value: str) -> None:
    assert scrub(value) == "[redacted]"


def test_preserve_evidence() -> None:
    public = "4111111111111112 | 2026-12-16 | 10,001.75 EGP | DHP-4.3 | T-889120"
    assert scrub(public) == public
    assert clean({"a": [4111111111111111, 345.25, {"x@example.org": b"01012345678"}]}) == {
        "a": ["[redacted]", 345.25, {"[redacted]": "[redacted]"}]
    }


@pytest.mark.parametrize(
    "private", ["GB82 WEST 1234 5698 7654 32", "4111111111111111", "4111 1111 1111 1111"]
)
def test_adjacent_evidence(private: str) -> None:
    assert scrub(f"2026-12-16 {private} 99.75 DHP-4.3") == "2026-12-16 [redacted] 99.75 DHP-4.3"


HARMLESS = [
    "T-882394 2026-06-13 279.00 EGP",
    "T-880155 2026-06-13 315.45 EGP",
    "2026-12-16 1000.50",
    "2026-12-16 10001.75",
    "C-10001 A-55001 K-70001 R-30001 D-4001 M-LOTUSHOME REF-30001 DHP-4.3",
    "2026-06-13T14:05:00+03:00 1536.19 10,001.75 10000.00",
]


def test_name_parts_and_evidence() -> None:
    token = names.set(("Layla Darwish", "Lotushome DHP", "Al Ali"))
    try:
        assert scrub("Layla Darwish. Layla says Mrs DARWISH") == "[redacted]. [redacted] says Mrs [redacted]"
        assert scrub("Al Aliyah Laylan M-LOTUSHOME DHP-4.3") == "Al Aliyah Laylan M-LOTUSHOME DHP-4.3"
        for line in HARMLESS:
            assert scrub(line) == line
    finally:
        names.reset(token)


def test_iban_checksum() -> None:
    assert scrub("GB81 WEST 1234 5698 7654 32") == "GB81 WEST 1234 5698 7654 32"
    assert scrub("GB82 WEST 1234 5698 7654 32 EGP") == "[redacted] EGP"


def ledger(rng: random.Random) -> list[str]:
    fields = [
        f"{rng.choice(['T', 'C', 'A', 'K', 'R', 'D', 'REF'])}-{rng.randrange(1000, 999999)}",
        "M-LOTUSHOME",
        "DHP-4.3",
        "EGP",
        f"2026-{rng.randint(1, 12):02}-{rng.randint(1, 28):02}" + rng.choice(["", "T14:05:00+03:00"]),
        rng.choice(["1536.19", "10001.75", "10,001.75", "10000.00", f"{rng.randrange(99999)}.45"]),
        rng.randbytes(16).hex(),
        rng.randbytes(20).hex(),
    ]
    rng.shuffle(fields)
    return fields


def random_private(rng: random.Random) -> tuple[str, str, str]:
    # Generate the final Luhn digit independently of the production validator.
    prefix = "4" + "".join(rng.choices("0123456789", k=rng.randint(11, 17)))
    total = sum(
        int(c) if i % 2 else int(c) * 2 % 10 + int(c) * 2 // 10 for i, c in enumerate(reversed(prefix))
    )
    card = prefix + str(-total % 10)
    separator = rng.choice(["", " ", "-"])
    card = separator.join(card[i : i + 4] for i in range(0, len(card), 4))
    bban = f"{rng.randrange(10**25):025}"
    iban = f"EG{98 - int(bban + '141600') % 97:02}" + bban
    if rng.choice([True, False]):
        iban = " ".join(iban[i : i + 4] for i in range(0, len(iban), 4))
    phone = rng.choice(["010", "011", "012", "015", "+2010", "002012"]) + f"{rng.randrange(10**8):08}"
    return card, iban, phone


def test_seeded_ledger_and_private_mirror() -> None:
    rng = random.Random(1042)  # noqa: S311
    for _ in range(5000):
        fields = ledger(rng)
        line = " ".join(fields)
        assert scrub(line) == line
        for index, private in zip(rng.sample(range(len(fields) + 1), 3), random_private(rng), strict=True):
            marked = fields.copy()
            marked.insert(index, private)
            expected = fields.copy()
            expected.insert(index, "[redacted]")
            assert scrub(" ".join(marked)) == " ".join(expected)


def test_collector_patterns() -> None:
    root = Path("monitoring")
    transform = yaml.safe_load((root / "collector.yaml").read_text())["processors"]["transform/privacy"]
    patterns = set()
    for group in transform["trace_statements"] + transform["log_statements"]:
        for statement in group["statements"]:
            ref = re.search(r'"\$\{file:/etc/([^}]+)\}"', statement)
            assert ref
            literal = (root / ref[1]).read_text().strip()
            patterns.add(json.loads('"' + literal + '"'))
    assert len(patterns) == 1
    regex = re.compile(patterns.pop())
    assert regex.sub("[redacted]", PROBE) == MASKED_PROBE
    for value in [
        "4111111111111111",
        "4111-1111-1111-1111",
        "4111 1111 1111 1111",
        "GB82 WEST 1234 5698 7654 32",
        "EG380019000500000000263180002",
        "01012345678",
        "+20 12 1234 5678",
        "+1 (202) 555-0100",
        "0044 20 7946 0958",
        "user+alias@example.invalid",
    ]:
        assert regex.fullmatch(value), value
    rng = random.Random(100)  # noqa: S311
    for line in HARMLESS + [" ".join(ledger(rng)) for _ in range(5000)]:
        assert regex.search(line) is None, line


def test_collector_pattern_has_no_trailing_newline() -> None:
    """The collector pastes the file in unchanged, so a final newline would stop every match."""
    raw = Path("monitoring/privacy.regex").read_bytes()
    assert raw == raw.strip()
