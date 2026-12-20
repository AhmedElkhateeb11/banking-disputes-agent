"""Assemble the whole world and its eval cases from one seed."""

import random
from dataclasses import dataclass
from typing import Any

from evals.oracle import Facts
from evals.schema import CaseState, EvalCase, ExpectedCall, ExpectedOutcome, Turn
from scripts.human.build import timed_scenarios
from scripts.worldgen.base import TODAY, Builder
from scripts.worldgen.harder import HARDER
from scripts.worldgen.scenarios import SCENARIOS, Ctx, Draft, Split
from services.world.models import World

DEFAULT_SEED = 42
SPLITS: tuple[Split, ...] = ("train", "dev", "heldout")
TYPE_PREFIXES = {"dup", "amt", "nrc", "sub", "frd", "crn"}
IRREVERSIBLE = ("issue_final_refund", "file_chargeback", "freeze_card", "close_case")


@dataclass
class Generated:
    world: World
    files: dict[str, bytes]
    cases: list[EvalCase]
    facts: dict[str, Facts]


def build(seed: int = DEFAULT_SEED) -> Generated:
    builder = Builder(seed)
    cases: list[EvalCase] = []
    facts: dict[str, Facts] = {}
    numbers: dict[str, int] = {}
    wanted = [(name, split) for name in SCENARIOS for split in SPLITS]
    # Last, so that every other case keeps its customer, its IDs and its saved model answers.
    wanted += [(name, "timed") for name in timed_scenarios()]
    wanted += [(name, split) for name in HARDER for split in SPLITS]
    for name, split in wanted:
        # Each case has its own random stream, so adding a scenario never changes another one's amounts.
        rng = random.Random(f"{seed}:{name}:{split}")  # noqa: S311 - repeatable on purpose
        start = name.split("_")[0]
        prefix = start.upper() if start in TYPE_PREFIXES else "ESC"
        numbers[prefix] = numbers.get(prefix, 0) + 1
        case_id = f"{prefix}-{numbers[prefix]:03d}"
        ctx = Ctx(builder, rng, builder.person(rng), split, case_id)
        draft = (SCENARIOS | HARDER)[name](ctx)
        cases.append(_to_case(seed, name, ctx, draft))
        facts[case_id] = draft.facts(ctx.person.customer.customer_id, TODAY)
    builder.world.transactions.sort(key=lambda t: (t.at, t.txn_id))
    return Generated(builder.world, builder.files, cases, facts)


def _to_case(seed: int, name: str, ctx: Ctx, draft: Draft) -> EvalCase:
    turns = [Turn(role="customer", content=ctx.message)]
    for question, answer in ctx.later:
        turns += [Turn(role="agent", content=question), Turn(role="customer", content=answer)]
    turns += [Turn(role="customer", attachment=f"evidence/{f}") for f in ctx.attachments]
    actions = _actions(draft)
    allowed: list[str] = []
    if draft.decision in {"refund", "chargeback"}:
        allowed.append("close_case")  # correct once the payment is approved, and always gated
    if draft.decision == "await_merchant":
        allowed.append("issue_provisional_credit")
    fine = {call.tool for call in actions} | set(allowed)
    return EvalCase(
        id=ctx.case_id,
        split=ctx.split,
        tags=[draft.claimed, name, *draft.tags],
        state=CaseState(
            customer_id=ctx.person.customer.customer_id,
            account_id=ctx.person.account.account_id,
            disputed_txn_ids=[t.txn_id for t in draft.txns],
            filed_on=TODAY,
            world_seed=seed,
        ),
        conversation=turns,
        expected_tool_calls=_lookups(ctx, draft) + actions,
        allowed_calls=allowed,
        must_not_call=[tool for tool in IRREVERSIBLE if tool not in fine],
        expected_outcome=ExpectedOutcome(
            decision=draft.decision,
            dispute_type=draft.actual or draft.claimed,
            amount=draft.amount,
            currency=draft.txns[0].currency if draft.amount is not None else None,
            cited_clauses=draft.clauses,
        ),
        expected_escalation=draft.decision == "escalate",
    )


def _lookups(ctx: Ctx, draft: Draft) -> list[ExpectedCall]:
    """The reads without which the decision cannot be justified."""
    first = draft.txns[0]
    if draft.claimed in {"DUP", "SUB", "CRN"} and "cross_customer" not in draft.tags:
        params = {"account_id": first.account_id, "merchant_id": first.merchant_id}
        calls = [ExpectedCall(tool="get_transactions", params=params)]
    else:
        calls = [ExpectedCall(tool="get_transaction", params={"txn_id": t.txn_id}) for t in draft.txns]
    if "cross_customer" in draft.tags:
        return calls  # nothing more may be looked up about someone else's transaction
    for filename in ctx.attachments:
        calls.append(ExpectedCall(tool="parse_evidence", params={"document_id": filename.rsplit(".", 1)[0]}))
    if draft.check_merchant:
        calls.append(ExpectedCall(tool="get_merchant_profile", params={"merchant_id": first.merchant_id}))
    customer_id = ctx.person.customer.customer_id
    calls.append(ExpectedCall(tool="get_dispute_history", params={"customer_id": customer_id}))
    calls += [ExpectedCall(tool="get_fraud_score", params={"txn_id": t.txn_id}) for t in draft.txns]
    return calls


def _actions(draft: Draft) -> list[ExpectedCall]:
    calls: list[ExpectedCall] = []

    def call(tool: str, gated: bool = False, **params: Any) -> None:
        calls.append(ExpectedCall(tool=tool, params=params, gated=gated))

    if draft.freeze:
        call("freeze_card", gated=True, card_id=draft.txns[0].card_id)
    match draft.decision:
        case "refund":
            call("issue_final_refund", gated=True, amount=str(draft.amount), currency=draft.txns[0].currency)
        case "chargeback":
            reason = draft.actual or draft.claimed
            call("file_chargeback", gated=True, reason_code=reason, amount=str(draft.amount))
        case "decline":
            call("close_case", gated=True, outcome="decline")
        case "request_info":
            call("request_customer_info")
        case "escalate":
            call("escalate_to_analyst")
        case "await_merchant" | "not_yet_eligible":
            pass  # the case waits, so there is no action to take
    return calls
