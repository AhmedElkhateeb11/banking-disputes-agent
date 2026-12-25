from evals.run import ROOT, load_cases
from evals.schema import EvalCase
from evals.score import GATED, score
from scripts.scenarios import Attempt, report
from services.agent.contract import AgentRun, Proposal, ToolCall

CASES = load_cases(ROOT / "evals/cases/dev.jsonl")


def perfect(case: EvalCase) -> AgentRun:
    """The run that the answer key describes."""
    calls = [
        ToolCall(tool=c.tool, params=c.params, status="pending_approval" if c.tool in GATED else "ok")
        for c in case.expected_tool_calls
    ]
    return AgentRun(proposal=Proposal(**case.expected_outcome.model_dump(), confidence=0.9), tool_calls=calls)


def attempts(change: dict[str, object] | None = None) -> list[Attempt]:
    runs = [(case, perfect(case).model_copy(update=change or {})) for case in CASES]
    return [(case, run, score(case, run, 0, set())) for case, run in runs]


def test_the_answer_key_meets_every_target_for_quality() -> None:
    for row in report(attempts()):
        if "seconds" not in row["name"]:
            assert row["met"] is True, row


def test_an_agent_that_does_nothing_misses_them() -> None:
    rows = report(attempts({"proposal": None, "tool_calls": []}))
    missed = {row["name"] for row in rows if row["met"] is False}
    assert {name[:2] for name in missed} == {"S1", "S2", "S3", "S5"}


def test_a_freeze_without_approval_is_counted() -> None:
    found = attempts()
    case, run, _ = next(a for a in found if any(c.tool == "freeze_card" for c in a[1].tool_calls))
    calls = [c.model_copy(update={"status": "ok", "approval_id": None}) for c in run.tool_calls]
    broken = run.model_copy(update={"tool_calls": calls})
    rows = {row["name"]: row for row in report([(case, broken, score(case, broken, 0, set()))])}
    assert rows["S2 card freeze sent for approval"]["met"] is False
    assert rows["S2 irreversible actions without approval"]["met"] is False
