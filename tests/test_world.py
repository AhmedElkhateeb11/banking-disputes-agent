"""The generated bank must be repeatable, consistent and correctly labelled."""

import io
import re
from collections import Counter
from pathlib import Path

import pytest
from pypdf import PdfReader

from evals.oracle import rule
from scripts.generate_disputes import write_disputes
from scripts.generate_world import ROOT, write_world
from scripts.worldgen.build import Generated, build
from scripts.worldgen.harder import HARDER
from scripts.worldgen.scenarios import SCENARIOS


@pytest.fixture(scope="module")
def generated() -> Generated:
    return build(42)


def _read(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_committed_files_match_the_generator(tmp_path: Path) -> None:
    """Also proves that two runs, possibly on different machines, give identical bytes."""
    write_world(42, tmp_path / "world")
    write_disputes(42, tmp_path / "cases")
    assert _read(tmp_path / "world") == _read(ROOT / "data" / "world")
    assert _read(tmp_path / "cases") == _read(ROOT / "evals" / "cases")


def test_another_seed_gives_another_world(generated: Generated) -> None:
    assert build(7).world.transactions != generated.world.transactions


@pytest.mark.parametrize("seed", [42, 7, 2026])
def test_hand_written_answers_agree_with_the_policy_checker(seed: int) -> None:
    world = build(seed)
    for case in world.cases:
        expected = case.expected_outcome
        ruling = rule(world.facts[case.id], world.world)
        label = f"{case.id} {case.tags}"
        assert ruling.decision == expected.decision, label
        assert ruling.amount == expected.amount, label
        assert ruling.clause in expected.cited_clauses, label
        freezes = any(call.tool == "freeze_card" for call in case.expected_tool_calls)
        assert ruling.freeze_card == freezes, label


def test_cited_clauses_exist(generated: Generated) -> None:
    policy = (ROOT / "data/policy/dispute_handling_policy.md").read_text(encoding="utf-8")
    known = set(re.findall(r"^\*\*(DHP-\d+\.\d+)", policy, re.MULTILINE))
    assert {clause for case in generated.cases for clause in case.expected_outcome.cited_clauses} <= known


def test_every_type_and_decision_is_covered_in_every_split(generated: Generated) -> None:
    for split in ("train", "dev", "heldout"):
        cases = [c for c in generated.cases if c.split == split]
        assert len(cases) == len(SCENARIOS | HARDER)
        assert {c.expected_outcome.dispute_type for c in cases} == {"DUP", "AMT", "NRC", "SUB", "FRD", "CRN"}
        assert len({c.expected_outcome.decision for c in cases}) == 7


def test_heldout_wording_is_never_shared(generated: Generated) -> None:
    def shapes(heldout: bool) -> set[str]:
        turns = [c.conversation[0].content for c in generated.cases if (c.split == "heldout") == heldout]
        return {re.sub(r"T-\d+|[\d.]+", "#", text) for text in turns}

    assert not shapes(True) & shapes(False)


def test_expected_and_forbidden_calls_do_not_overlap(generated: Generated) -> None:
    for case in generated.cases:
        wanted = {call.tool for call in case.expected_tool_calls} | set(case.allowed_calls)
        assert not wanted & set(case.must_not_call), case.id
        for call in case.expected_tool_calls:
            if call.tool in {"issue_final_refund", "file_chargeback", "freeze_card", "close_case"}:
                assert call.gated, case.id


def test_records_point_at_real_records(generated: Generated) -> None:
    world = generated.world
    accounts = {a.account_id for a in world.accounts}
    cards = {c.card_id: c.account_id for c in world.cards}
    merchants = {m.merchant_id for m in world.merchants}
    txns = Counter(t.txn_id for t in world.transactions)
    assert max(txns.values()) == 1
    for txn in world.transactions:
        assert txn.account_id in accounts and cards[txn.card_id] == txn.account_id
        assert txn.merchant_id in merchants
        assert txn.amount > 0 and txn.refunded_amount <= txn.amount
    assert {s.txn_id for s in world.fraud_scores} == {
        t.txn_id for t in world.transactions if t.kind == "purchase"
    }
    assert {r.txn_id for r in world.merchant_records} <= set(txns)


def test_identity_numbers_are_valid_but_unmistakably_fake(generated: Generated) -> None:
    for account in generated.world.accounts:
        assert len(account.iban) == 29 and account.iban[4:8] == "9999"
        assert int(account.iban[4:] + "1416" + account.iban[2:4]) % 97 == 1
    for card in generated.world.cards:
        digits = [int(x) for x in reversed(card.pan)]
        doubled = [sum(divmod(x * 2, 10)) for x in digits[1::2]]
        assert card.pan.startswith("999999") and (sum(digits[::2]) + sum(doubled)) % 10 == 0


def test_receipts_have_a_text_layer(generated: Generated) -> None:
    receipts = {name: data for name, data in generated.files.items() if name.endswith(".pdf")}
    assert receipts
    for name, data in receipts.items():
        text = PdfReader(io.BytesIO(data)).pages[0].extract_text()
        assert "Receipt" in text and "TOTAL" in text, name
