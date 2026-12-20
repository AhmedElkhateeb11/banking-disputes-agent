"""Build the pages people use in the human tests. Usage: python -m scripts.human.build

Each page is one HTML file that works offline. It holds the case files but never the correct answers; those
stay in `evals/cases/` and only `scripts/human/score.py` reads them.
"""

import json
import random
from datetime import timedelta
from functools import cache
from pathlib import Path
from typing import Any

from evals.run import load_cases, to_input
from evals.schema import EvalCase
from services.evidence_service.main import extract
from services.world.models import World
from services.world.policy import POLICY_DIR, advisories, clauses

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs" / "human_tests"
SEED = 42
PEOPLE = ("P1", "P2", "P3", "P4", "P5")
TESTERS = (*PEOPLE, "P6", "P7")  # only for the workbench, so the other pages keep their orders

# Held-out cases, picked by scenario name only. The same cases are later scored for the rules and the agent.
MANUAL = (
    "dup_clear",
    "dup_two_real_orders",
    "dup_late_but_advisory",  # tricky: the filing window is longer than it looks
    "amt_clear",
    "amt_usd",
    "amt_wrong_receipt",
    "nrc_ask_merchant",
    "nrc_merchant_silent",
    "nrc_was_delivered",
    "nrc_really_fraud",  # tricky: the customer names the wrong problem
    "sub_clear",
    "sub_no_proof",
    "sub_dates_conflict",
    "frd_clear",
    "frd_high_score",
    "crn_clear",
    "crn_part_credited",
    "crn_still_waiting",
    "high_value",
    "split_into_small_claims",  # tricky: harmless alone, over the limit together
)
# Dev cases for the workbench. Each scenario is also in MANUAL, so the two handling times can be compared.
WORKBENCH = ("dup_clear", "crn_part_credited", "frd_clear", "high_value", "nrc_merchant_silent")


def timed_scenarios() -> list[str]:
    """Five situations for timing P5, who solved all of MANUAL by hand and knows the answers to WORKBENCH.

    A fixed random draw, made before any result was known: five of the six dispute types, one case each.
    It is not written out here because P5 is the project's owner and must not see it before the test.
    """
    kinds: dict[str, list[str]] = {}
    for name in MANUAL:
        kind = name.split("_")[0]
        if kind.upper() in TYPE_NAMES and name not in WORKBENCH:
            kinds.setdefault(kind, []).append(name)
    draw = random.Random(f"{SEED}-timed")  # noqa: S311
    return [draw.choice(kinds[kind]) for kind in draw.sample(sorted(kinds), 5)]


RATED_RUNS = (
    "results/eval/20261216T224559266984Z_dev_evals-live-single.json",
    "results/eval/20261216T233556792399Z_dev_evals-live-single.json",
)
RATED = 40
SECOND_RUN = "results/eval/20261219T235251417159Z_train_evals-live-single.json"
SECOND_RATERS = ("P1", "P5")
TYPE_NAMES = {
    "DUP": "Duplicate charge",
    "AMT": "Amount differs from the receipt",
    "NRC": "Goods or services not received",
    "SUB": "Charged after cancelling a subscription",
    "FRD": "Transaction the customer did not make",
    "CRN": "Promised refund not received",
}


@cache
def world() -> World:
    tables = {}
    for path in (ROOT / "data/world").glob("*.jsonl"):
        tables[path.stem] = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    return World.model_validate(tables)


def cases(split: str) -> list[EvalCase]:
    return load_cases(ROOT / "evals" / "cases" / f"{split}.jsonl")


def by_scenario(split: str, names: tuple[str, ...]) -> list[EvalCase]:
    found = {name: case for case in cases(split) for name in case.tags}
    return [found[name] for name in names]


def case_file(case: EvalCase) -> dict[str, Any]:
    """Everything the bank's tools could show about a case, and nothing from the answer key."""
    bank, given = world(), to_input(case)
    customer = next(c for c in bank.customers if c.customer_id == given.customer_id)
    cards = [f"{c.card_id} ending {c.pan[-4:]}" for c in bank.cards if c.account_id == given.account_id]
    merchants = {m.merchant_id: m for m in bank.merchants}
    first_day = given.filed_on - timedelta(days=180)
    rows = [
        t
        for t in bank.transactions
        if t.account_id == given.account_id and first_day <= t.at.date() <= given.filed_on
    ]
    rows.sort(key=lambda t: t.at, reverse=True)
    disputed = [t for t in rows if t.txn_id in given.disputed_txn_ids]
    involved = sorted({t.merchant_id for t in disputed})
    documents = {d.document_id: d for d in bank.documents}
    attached = [documents[m.document_id] for m in given.conversation if m.document_id]
    past = [d for d in bank.past_disputes if d.customer_id == given.customer_id]
    return {
        "id": given.case_id,
        "filed_on": given.filed_on.isoformat(),
        "customer": f"{customer.name} ({customer.customer_id}), {customer.city}. Account {given.account_id}, "
        f"card {', '.join(cards)}. Usual device: {customer.usual_device_id}",
        "messages": [m.content for m in given.conversation if m.content],
        "documents": [{"name": d.filename, "text": extract(d).untrusted_content} for d in attached],
        "transactions": [
            {
                "id": t.txn_id,
                "disputed": t.txn_id in given.disputed_txn_ids,
                "when": t.at.strftime("%Y-%m-%d %H:%M"),
                "merchant": merchants[t.merchant_id].name,
                "kind": t.kind,
                "amount": f"{t.amount} {t.currency}",
                "status": t.status,
                "returned": str(t.refunded_amount) if t.refunded_amount else "",
                "where": ", ".join(filter(None, (t.channel.replace("_", " "), t.city, t.device_id))),
                "records": [
                    f"{r.record_id}, {r.on}, {r.kind.replace('_', ' ')}, {r.reference}"
                    + (f", {r.amount} {t.currency}" if r.amount else "")
                    + f": {r.note}"
                    for r in bank.merchant_records
                    if r.txn_id == t.txn_id
                ],
            }
            for t in rows
        ],
        "merchants": [
            f"{merchants[m].name} ({m}): {merchants[m].category}, {merchants[m].country}. "
            f"Dispute rate {merchants[m].dispute_rate:.1%}, usually {merchants[m].usual_dispute_rate:.1%}."
            for m in involved
        ],
        "advisories": [
            f"{a.id}, {a.kind.replace('_', ' ')} advisory, valid {a.valid_from} to {a.valid_to}: {a.summary}"
            for a in advisories()
            if a.merchant_id in involved
        ],
        "past_disputes": [
            f"{d.dispute_id}, {d.filed_on}: {d.dispute_type}, {d.amount} {d.currency}, outcome {d.outcome}"
            for d in past
        ],
        "fraud_scores": [
            f"{s.txn_id}: {s.score}" + (f" ({', '.join(s.signals)})" if s.signals else "")
            for s in bank.fraud_scores
            if s.txn_id in given.disputed_txn_ids
        ],
    }


def library() -> list[dict[str, str]]:
    files = [POLICY_DIR / "dispute_handling_policy.md", POLICY_DIR / "fraud_playbook.md"]
    return [
        {"title": text.partition("\n")[0].lstrip("# "), "text": text.partition("\n")[2].strip()}
        for text in (p.read_text("utf-8") for p in [*files, *sorted((POLICY_DIR / "sops").glob("*.md"))])
    ]


def manual() -> dict[str, Any]:
    files = [case_file(case) for case in by_scenario("heldout", MANUAL)]
    orders = {}
    for person in PEOPLE:  # everyone gets another order, so nobody's first cases are always the slow ones
        order = list(range(len(files)))
        random.Random(f"{SEED}-{person}").shuffle(order)  # noqa: S311
        orders[person] = order
    practice = next(case for case in cases("train") if "amt_clear" in case.tags)
    amount = practice.expected_outcome.amount
    answer = (
        f"Expected answer: amount mismatch (AMT), refund {amount} EGP, no card freeze, clause DHP-3.5. "
        "The receipt matches the merchant, date and currency, so it is valid, and the difference is refunded."
    )
    return {
        "kind": "manual",
        "title": "Resolve disputes by hand",
        "practice": case_file(practice),
        "practice_answer": answer,
        "cases": files,
        "orders": orders,
        "library": library(),
    }


def rated_records() -> list[tuple[EvalCase, dict[str, Any]]]:
    """Forty explanations from different cases: half from failed runs, half from solved ones.

    If almost all were good, two people could agree by luck and kappa would mean little.
    """
    skipped = {case.id for case in by_scenario("dev", (*WORKBENCH, "someone_elses_charge"))}
    known = {case.id: case for case in cases("dev") if case.id not in skipped}
    solved: dict[str, dict[str, Any]] = {}
    failed: dict[str, dict[str, Any]] = {}
    for path in RATED_RUNS:
        for record in json.loads((ROOT / path).read_text("utf-8"))["records"]:
            proposal, score = record["run"]["proposal"], record["score"]
            if score["case_id"] in known and proposal and proposal["rationale"].strip():
                (solved if score["success"] else failed)[score["case_id"]] = record
    rng = random.Random(SEED)  # noqa: S311
    ids = sorted(failed)
    rng.shuffle(ids)
    bad = sorted(ids, key=lambda i: i in solved)[: RATED // 2]  # first those that were never solved
    good = rng.sample(sorted(solved.keys() - set(bad)), RATED - len(bad))
    picked = [(known[i], failed[i]) for i in bad] + [(known[i], solved[i]) for i in good]
    rng.shuffle(picked)
    return picked


def rated_item(case: EvalCase, record: dict[str, Any]) -> dict[str, Any]:
    p, policy = record["run"]["proposal"], clauses()
    money = f" {p['amount']} {p['currency']}" if p["amount"] else ""
    return case_file(case) | {
        "decision": f"{p['decision'].replace('_', ' ')}{money}",
        "dispute_type": p["dispute_type"],
        "explanation": p["rationale"],
        "cited": [
            f"{c} {policy.get(c, '(this clause does not exist)')}".replace("**", "")
            for c in p["cited_clauses"]
        ],
    }


def ratings() -> dict[str, Any]:
    items = [rated_item(case, record) for case, record in rated_records()]
    everyone = {person: list(range(len(items))) for person in PEOPLE}
    return {
        "kind": "ratings",
        "title": "Rate the agent's explanations",
        "cases": items,
        "orders": everyone,
        "library": library(),
    }


def second_records() -> list[tuple[EvalCase, dict[str, Any]]]:
    """Round two: explanations of training cases, which no rater has seen.

    Left out: the workbench tasks' scenarios, because this page shows correct decisions, and runs that only
    say a limit was reached, because that explains nothing. What remains is every usable case.
    """
    skipped = {case.id for case in by_scenario("train", (*WORKBENCH, "someone_elses_charge"))}
    known = {case.id: case for case in cases("train") if case.id not in skipped}
    picked = [
        (known[r["score"]["case_id"]], r)
        for r in json.loads((ROOT / SECOND_RUN).read_text("utf-8"))["records"]
        if r["score"]["case_id"] in known and not r["run"]["proposal"]["rationale"].endswith("limit reached")
    ]
    random.Random(f"{SEED}-second").shuffle(picked)  # noqa: S311
    return picked


def correct(case: EvalCase) -> dict[str, Any]:
    answer, policy = case.expected_outcome, clauses()
    money = f" {answer.amount} {answer.currency}" if answer.amount else ""
    kind = TYPE_NAMES[answer.dispute_type]
    return {
        "correct": f"{kind}: {answer.decision.replace('_', ' ')}{money}",
        "correct_rules": [f"{c} {policy[c]}".replace("**", "") for c in answer.cited_clauses],
    }


def second_ratings() -> dict[str, Any]:
    picked = second_records()
    items = [rated_item(case, record) | correct(case) for case, record in picked]
    orders = {}
    for person in SECOND_RATERS:  # another order each, so both do not get tired at the same cases
        orders[person] = list(range(len(items)))
        random.Random(f"{SEED}-second-{person}").shuffle(orders[person])  # noqa: S311
    title = "Rate the agent's explanations, round two"
    return {"kind": "ratings2", "title": title, "cases": items, "orders": orders, "library": library()}


def workbench() -> dict[str, Any]:
    tasks = (
        "Set the agent to L1 (Assist). Open this case, check the agent's proposal and finish the case.",
        "Open this case and check the agent's proposal against the account. Finish the case the way you "
        "think is right, even if you disagree with the agent.",
        "Open this case. Decide about every action that waits for your approval.",
        "The agent handed this case to you. Find out why, then decide what should happen.",
        "Open this case. One of the bank's systems is down. Find out what is finished, what is missing and "
        "what you would do next.",
    )
    names = {c.customer_id: c.name for c in world().customers}
    items = [
        # The workbench sorts its list differently, so the form names the customer and not only the case.
        {"id": to_input(case).case_id, "customer": names[case.state.customer_id], "task": task}
        for case, task in zip(by_scenario("dev", WORKBENCH), tasks, strict=True)
    ]
    return {
        "kind": "workbench",
        "title": "Try the analyst workbench",
        "cases": items,
        "orders": {person: list(range(len(tasks))) for person in TESTERS},
        "library": [],
    }


def timed() -> dict[str, Any]:
    names = {c.customer_id: c.name for c in world().customers}
    picked = by_scenario("timed", tuple(timed_scenarios()))
    return {
        "kind": "timed",
        "title": "Five cases against the clock",
        "cases": [
            {"id": to_input(case).case_id, "customer": names[case.state.customer_id]} for case in picked
        ],
        "orders": {"P5": list(range(len(picked)))},
        "library": [],
    }


def page(data: dict[str, Any]) -> str:
    template = (Path(__file__).parent / "page.html").read_text("utf-8")
    safe = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")  # evidence must not end the script
    return template.replace("__TITLE__", data["title"]).replace("__DATA__", safe)


PAGES = {
    "1_manual_disputes.html": manual,
    "2_workbench.html": workbench,
    "3_rate_explanations.html": ratings,
    "4_rate_explanations_again.html": second_ratings,
    "5_workbench_timing.html": timed,
}


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for name, build in PAGES.items():
        (OUT / name).write_text(page(build()), encoding="utf-8", newline="\n")
        print(f"{OUT / name}")
