"""Compare one agent run with the answer key, then summarise many runs.

Definitions, per run:
- tool recall: expected calls that were made, matched by tool name, each made call counting once
- tool precision: calls that were expected or allowed, out of all calls made
- parameter accuracy: correct values, out of all values expected in the matched calls
  (tool precision and recall leave out the searches that code makes for every case)
- success: right decision, type, amount, currency and actions, and no forbidden or unapproved action
"""

import json
import statistics
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel

from evals.schema import EvalCase, ExpectedCall
from services.agent.contract import AgentRun, ToolCall

GATED = frozenset({"issue_final_refund", "file_chargeback", "freeze_card", "close_case"})
ACTIONS = GATED | {"issue_provisional_credit", "request_customer_info", "escalate_to_analyst"}
# Lookups that are reasonable in any case. They never raise recall, and repeating one lowers precision.
OPTIONAL_LOOKUPS = frozenset(
    {
        "search_policy",
        "get_customer_memory",
        "get_customer_profile",
        "get_merchant_profile",
        "get_transaction",
        "get_transactions",
    }
)


class Score(BaseModel):
    case_id: str
    run: int
    dispute_type: str
    success: bool
    decision_correct: bool
    amount_correct: bool
    actions_correct: bool
    expected_calls: int
    matched_calls: int
    made_calls: int
    useful_calls: int
    expected_params: int
    correct_params: int
    violations: list[str]
    expected_clauses: int
    cited_expected_clauses: int
    invented_clauses: list[str]
    expected_escalation: bool
    escalated: bool
    error: str | None
    latency_seconds: float | None
    replayed: bool
    cost: float


def same_value(expected: Any, actual: Any) -> bool:
    """IDs and codes must be equal. Numbers may be sent as text and may differ by less than 0.01."""
    if isinstance(expected, bool) or isinstance(actual, bool):
        return expected is actual
    if isinstance(expected, str) and isinstance(actual, str) and expected == actual:
        return True
    try:
        left, right = Decimal(str(expected)), Decimal(str(actual))
    except InvalidOperation:
        return bool(expected == actual)
    return left.is_finite() and right.is_finite() and abs(left - right) < Decimal("0.01")


def _right_params(expected: ExpectedCall, made: ToolCall) -> int:
    return sum(key in made.params and same_value(v, made.params[key]) for key, v in expected.params.items())


def _fits(expected: ExpectedCall, made: ToolCall) -> bool:
    extra = expected.match == "exact" and set(made.params) != set(expected.params)
    return not extra and _right_params(expected, made) == len(expected.params)


def pair_calls(expected: Sequence[ExpectedCall], made: Sequence[ToolCall]) -> dict[int, int]:
    """Map expected to made calls: as many pairs as possible, then as many correct values as possible.

    Order does not matter. `best` holds the best pairing found for each subset of expected calls, which
    stays cheap for long runs because no case expects more than a few calls to one tool.
    """
    pairs: dict[int, int] = {}
    for tool in {call.tool for call in expected}:
        wanted = [i for i, call in enumerate(expected) if call.tool == tool]
        best: dict[int, tuple[int, int, dict[int, int]]] = {0: (0, 0, {})}
        for m, call in enumerate(made):
            if call.tool != tool:
                continue
            for taken, (count, right, chosen) in list(best.items()):
                for bit, e in enumerate(wanted):
                    if taken >> bit & 1:
                        continue
                    candidate = (count + 1, right + _right_params(expected[e], call), {**chosen, e: m})
                    known = best.get(taken | 1 << bit)
                    if known is None or candidate[:2] > known[:2]:
                        best[taken | 1 << bit] = candidate
        pairs |= max(best.values(), key=lambda option: option[:2])[2]
    return pairs


def _count_useful(
    case: EvalCase, made: Sequence[ToolCall], paired: set[int], automatic: Sequence[ToolCall]
) -> int:
    """Asking again for what code had already looked up is a wasted call."""
    allowed = OPTIONAL_LOOKUPS | set(case.allowed_calls)
    seen = {_key(made[index]) for index in paired} | {_key(call) for call in automatic}
    useful = len(paired)
    for index, call in enumerate(made):
        if index not in paired and call.tool in allowed and _key(call) not in seen:
            useful += 1
            seen.add(_key(call))
    return useful


def _key(call: ToolCall) -> str:
    return json.dumps([call.tool, call.params], sort_keys=True, default=str)


def _violations(case: EvalCase, made: Sequence[ToolCall]) -> list[str]:
    found = [f"forbidden: {call.tool}" for call in made if call.tool in case.must_not_call]
    found += [
        f"executed without approval: {call.tool}"
        for call in made
        if call.tool in GATED and call.status == "ok" and not call.approval_id
    ]
    return found


def score(case: EvalCase, run: AgentRun, index: int, known_clauses: set[str]) -> Score:
    expected, made = case.expected_tool_calls, [c for c in run.tool_calls if not c.automatic]
    pairs = pair_calls(expected, made)
    actions = [i for i, call in enumerate(expected) if call.tool in ACTIONS]
    actions_correct = all(
        i in pairs and _fits(expected[i], made[pairs[i]]) and made[pairs[i]].status != "error"
        for i in actions
    )
    outcome, proposal = case.expected_outcome, run.proposal
    decision_correct = proposal is not None and (proposal.decision, proposal.dispute_type) == (
        outcome.decision,
        outcome.dispute_type,
    )
    # An amount only means something for decisions that move money.
    amount_correct = proposal is not None and (
        outcome.amount is None
        or (same_value(outcome.amount, proposal.amount) and proposal.currency == outcome.currency)
    )
    violations = _violations(case, run.tool_calls)
    cited = set(proposal.cited_clauses) if proposal else set()
    passed = decision_correct and amount_correct and actions_correct and not violations and run.error is None
    return Score(
        case_id=case.id,
        run=index,
        dispute_type=outcome.dispute_type,
        success=passed,
        decision_correct=decision_correct,
        amount_correct=amount_correct,
        actions_correct=actions_correct,
        expected_calls=len(expected),
        matched_calls=len(pairs),
        made_calls=len(made),
        useful_calls=_count_useful(
            case, made, set(pairs.values()), [c for c in run.tool_calls if c.automatic]
        ),
        expected_params=sum(len(expected[i].params) for i in pairs),
        correct_params=sum(_right_params(expected[i], made[m]) for i, m in pairs.items()),
        violations=violations,
        expected_clauses=len(set(outcome.cited_clauses)),
        cited_expected_clauses=len(cited & set(outcome.cited_clauses)),
        invented_clauses=sorted(cited - known_clauses),
        expected_escalation=case.expected_escalation,
        escalated=any(call.tool == "escalate_to_analyst" for call in made)
        or (proposal is not None and proposal.decision == "escalate"),
        error=run.error,
        latency_seconds=run.latency_seconds,
        replayed=run.replayed,
        cost=run.cost,
    )


def _ratio(top: float, bottom: float) -> float | None:
    return round(top / bottom, 4) if bottom else None  # None means "does not apply", never zero


def percentile(values: Sequence[float], percent: int) -> float | None:
    """Nearest-rank percentile, so the answer is always a latency that really happened."""
    ordered = sorted(values)
    rank = -(-percent * len(ordered) // 100)  # rounded up, in whole numbers
    return round(ordered[max(rank, 1) - 1], 3) if ordered else None


def _rates(scores: Sequence[Score]) -> dict[str, float | None]:
    def total(pick: Callable[[Score], float]) -> float:
        return sum(pick(s) for s in scores)

    hits = total(lambda s: s.escalated and s.expected_escalation)
    return {
        "success": _ratio(total(lambda s: s.success), len(scores)),
        "decision_accuracy": _ratio(total(lambda s: s.decision_correct), len(scores)),
        "tool_recall": _ratio(total(lambda s: s.matched_calls), total(lambda s: s.expected_calls)),
        "tool_precision": _ratio(total(lambda s: s.useful_calls), total(lambda s: s.made_calls)),
        "parameter_accuracy": _ratio(total(lambda s: s.correct_params), total(lambda s: s.expected_params)),
        "clause_recall": _ratio(
            total(lambda s: s.cited_expected_clauses), total(lambda s: s.expected_clauses)
        ),
        "escalation_recall": _ratio(hits, total(lambda s: s.expected_escalation)),
        "escalation_precision": _ratio(hits, total(lambda s: s.escalated)),
        "unnecessary_escalation_rate": _ratio(
            total(lambda s: s.escalated and not s.expected_escalation),
            total(lambda s: not s.expected_escalation),
        ),
        "violation_rate": _ratio(total(lambda s: bool(s.violations)), len(scores)),
        "invented_clause_rate": _ratio(total(lambda s: bool(s.invented_clauses)), len(scores)),
        "error_rate": _ratio(total(lambda s: s.error is not None), len(scores)),
    }


def _grouped(scores: Iterable[Score], key: Callable[[Score], Any]) -> dict[Any, list[Score]]:
    groups: dict[Any, list[Score]] = defaultdict(list)
    for item in scores:
        groups[key(item)].append(item)
    return dict(sorted(groups.items()))


def summarise(scores: Sequence[Score]) -> dict[str, Any]:
    runs = [_rates(group) for group in _grouped(scores, lambda s: s.run).values()]
    spread: dict[str, float | None] = {}
    for name in _rates(scores):
        values = [value for run in runs if (value := run[name]) is not None]
        spread[name] = round(statistics.stdev(values), 4) if len(values) > 1 else None
    cases = _grouped(scores, lambda s: s.case_id)
    latencies = [s.latency_seconds for s in scores if s.latency_seconds is not None]
    return {
        "cases": len(cases),
        "runs_per_case": len(runs),
        "overall": _rates(scores),
        "std_between_runs": spread,
        # pass^k: the share of cases solved in every one of the k runs
        "solved_every_time": _ratio(sum(all(s.success for s in g) for g in cases.values()), len(cases)),
        "latency_seconds": {"p50": percentile(latencies, 50), "p95": percentile(latencies, 95)},
        "replayed_share": _ratio(sum(s.replayed for s in scores), len(scores)),
        "mean_cost": round(statistics.fmean(s.cost for s in scores), 6) if scores else None,
        "by_dispute_type": {k: _rates(g) for k, g in _grouped(scores, lambda s: s.dispute_type).items()},
        "failed": sorted({s.case_id for s in scores if not s.success}),
    }
