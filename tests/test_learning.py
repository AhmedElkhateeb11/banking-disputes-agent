"""Policy retrieval, citations, Reflexion and worked examples in both agents."""

import json
import re
from pathlib import Path
from typing import Any

import pytest

from evals.run import load_cases
from services.agent.contract import AgentRun, ToolCall
from services.agent.learning import examples, searches, switches, versioned
from services.agent.shared import BankFacts, rules_text
from services.agent.single import DECIDE, WORK_OUT
from services.retrieval.corpus import corpus
from services.tools.schema import PolicyHits, Result
from services.world.models import DisputeType
from tests import test_team as team
from tests.test_single_agent import CASE, DECISION, LOOKUPS, SUMS, FakeBank, ScriptedModel, chosen, reply, run

KINDS: tuple[DisputeType, ...] = ("DUP", "AMT", "NRC", "SUB", "FRD", "CRN")
FACTS = reply(*LOOKUPS)
CLOSE = ("close_case", {"outcome": "decline"})
CITED = {"cited_clauses": ["DHP-3.5"]}


@pytest.fixture(autouse=True)
def nothing_switched_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENT_WITHOUT", raising=False)


def triggers(result: AgentRun) -> list[str]:
    return [reflection.trigger for reflection in result.reflections]


def test_the_policy_comes_from_searches_and_follows_the_dispute_type() -> None:
    model = ScriptedModel(FACTS, reply((WORK_OUT, SUMS), CLOSE), reply((DECIDE, DECISION)))
    result = run(model)
    asked = [c.params["query"] for c in result.tool_calls if c.tool == "search_policy"]
    assert asked == [s["query"] for s in searches("SUB")] + [
        s["query"] for s in searches("AMT") if s not in searches("SUB")
    ]
    start, end = json.dumps(model.seen[1]), json.dumps(model.seen[-1])
    assert "DHP-4.3 " in start and "DHP-3.5 " not in start  # the plan said SUB
    assert "DHP-3.5 " in end  # the facts said AMT
    assert not any(c.tool == "search_policy" for c in chosen(result))


def test_no_policy_means_no_decision() -> None:
    result = run(ScriptedModel(FACTS), FakeBank(down="search_policy"))
    assert result.proposal and result.proposal.decision == "escalate"
    assert "policy search did not answer" in result.proposal.rationale


class EmptyPolicy(FakeBank):
    async def call(self, tool: str, params: dict[str, Any]) -> tuple[ToolCall, Result]:
        record, result = await super().call(tool, params)
        return record, PolicyHits(hits=[]) if tool == "search_policy" else result


def test_a_search_that_finds_nothing_means_no_decision_either() -> None:
    result = run(ScriptedModel(FACTS), EmptyPolicy())
    assert result.proposal and result.proposal.decision == "escalate"
    assert "found no rule" in result.proposal.rationale


def test_a_decision_needs_a_citation() -> None:
    bare = DECISION | {"cited_clauses": []}
    script = FACTS, reply((WORK_OUT, SUMS), CLOSE), reply((DECIDE, bare)), reply((DECIDE, DECISION))
    assert triggers(run(ScriptedModel(*script))) == ["failed_validation"]


@pytest.mark.parametrize("cited", [[{}], 5, "DHP-9.9", ["DHP-9.9"]])
def test_unreadable_or_unseen_citations_are_refused_not_a_crash(cited: Any) -> None:
    close = ("close_case", {"outcome": "decline", "cited_clauses": cited})
    result = run(
        ScriptedModel(FACTS, reply((WORK_OUT, SUMS), close), reply(CLOSE), reply((DECIDE, DECISION)))
    )
    assert result.proposal and result.error is None


def test_a_clause_named_in_the_reasons_must_be_retrieved_too() -> None:
    hidden = DECISION | {"rationale": "Allowed by DHP-7.4."}
    script = FACTS, reply((WORK_OUT, SUMS), CLOSE), reply((DECIDE, hidden)), reply((DECIDE, DECISION))
    assert triggers(run(ScriptedModel(*script))) == ["clause_not_retrieved"]
    limit = DECISION | {"rationale": "Below the limit of DHP-11.2."}  # code told the agent about this one
    assert not run(ScriptedModel(*script[:2], reply((DECIDE, limit)))).reflections


def test_an_old_calculation_does_not_survive_low_confidence() -> None:
    doubtful = (WORK_OUT, SUMS | {"confidence": 0.5})
    model = ScriptedModel(FACTS, reply((WORK_OUT, SUMS)), reply(doubtful, CLOSE, (DECIDE, DECISION)))
    result = run(model)
    assert triggers(result)[0] == "low_confidence"
    assert result.proposal and result.proposal.decision == "escalate"
    assert "close_case" not in [c.tool for c in chosen(result)]


def test_a_clause_that_was_not_retrieved_cannot_be_cited() -> None:
    wrong = DECISION | {"cited_clauses": ["DHP-3.1", "DHP-7.4"]}  # a real clause, but not of this case
    script = FACTS, reply((WORK_OUT, SUMS), CLOSE), reply((DECIDE, wrong))
    model = ScriptedModel(*script, reply((DECIDE, DECISION)))
    result = run(model)
    assert result.proposal and result.proposal.cited_clauses == ["DHP-3.1"]
    assert triggers(result) == ["clause_not_retrieved"]
    assert "DHP-7.4" in model.refusals[0] and "DHP-3.1" not in model.refusals[0]
    assert "I misread it." in json.dumps(model.seen[-1])  # it reads its own lesson before the next try
    found = ScriptedModel(*script[:2], reply(("search_policy", searches("FRD")[0])), script[2])
    assert not run(found).reflections  # after a search for it, the same citation is fine


def test_an_action_cannot_cite_an_unseen_clause_either() -> None:
    close = ("close_case", {"outcome": "decline", "cited_clauses": ["DHP-9.9"]})
    model = ScriptedModel(FACTS, reply((WORK_OUT, SUMS), close), reply(CLOSE), reply((DECIDE, DECISION)))
    result = run(model)
    assert triggers(result) == ["clause_not_retrieved"]
    assert [c.tool for c in chosen(result)].count("close_case") == 1


def test_a_handover_may_cite_the_rules_of_code_but_only_real_ones() -> None:
    bank = BankFacts(case=CASE)
    assert not bank.not_retrieved(["DHP-8.4", "DHP-11.4"], to_a_person=True)
    for fake in ("DHP-11.999", "DHP-8.40"):
        assert fake in str(bank.not_retrieved([fake], to_a_person=True))
    assert "DHP-11.99" in str(bank.not_retrieved([], "DHP-11.99 allows this."))


def test_an_invalid_decision_and_a_contradiction_are_triggers() -> None:
    early = {"decision": "not_yet_eligible", "dispute_type": "DUP", "confidence": 0.9}
    model = ScriptedModel(
        FACTS,
        reply((WORK_OUT, SUMS)),
        reply((DECIDE, {"decision": "maybe"})),
        reply((DECIDE, early | {"cited_clauses": ["DHP-3.1"]})),
        reply(CLOSE),
        reply((DECIDE, DECISION)),
    )
    result = run(model)
    assert triggers(result)[0] == "failed_validation"
    assert result.proposal and result.proposal.decision in {"decline", "not_yet_eligible"}


def test_the_third_reflection_is_the_last() -> None:
    model = ScriptedModel(FACTS, reply((WORK_OUT, SUMS)), reply((DECIDE, DECISION)))  # never closes the case
    result = run(model)
    assert len(result.reflections) == 3
    assert result.proposal and result.proposal.decision == "escalate"
    assert "after 3 reflections" in result.proposal.rationale


def test_low_confidence_needs_a_new_fact_not_a_higher_number() -> None:
    unsure = reply((WORK_OUT, SUMS | {"confidence": 0.5}))
    end = reply((WORK_OUT, SUMS), CLOSE), reply((DECIDE, DECISION))
    talked_up = run(ScriptedModel(FACTS, unsure, *end))
    assert talked_up.proposal and talked_up.proposal.cited_clauses == ["DHP-11.4"]
    assert "close_case" not in [c.tool for c in chosen(talked_up)]
    looked = run(ScriptedModel(FACTS, unsure, reply(("get_customer_profile", {"customer_id": "C-1"})), *end))
    assert looked.proposal and looked.proposal.decision == "decline"
    assert triggers(looked) == ["low_confidence"]


def test_the_auditor_reflects_and_never_sees_another_policy_section() -> None:
    model = ScriptedModel(team.FACTS, team.audit(cited_clauses=["DHP-7.1"]), team.audit(), team.REFUND)
    result = team.run(model)
    assert triggers(result) == ["clause_not_retrieved"]
    last = json.loads(model.seen[-2][1]["content"])
    assert last["your_reflections"] == ["I misread it. I will correct it."]
    unsure = team.audit(confidence=0.5)
    ask = team.audit(question="Is the receipt from the same day?", confidence=0.5)
    back = reply(team.findings())
    talked = team.run(ScriptedModel(team.FACTS, unsure, ask, back, team.audit(), team.REFUND))
    assert "without a new fact" in team.escalated(talked)  # the investigator only repeated itself
    first = team.run(ScriptedModel(team.FACTS, ask, back, team.audit(), team.REFUND))
    assert "without a new fact" in team.escalated(first)
    new = reply(("get_customer_profile", {"customer_id": "C-1"}))
    settled = team.run(ScriptedModel(team.FACTS, unsure, ask, new, back, team.audit(), team.REFUND))
    assert settled.proposal and settled.proposal.decision == "refund"
    assert triggers(settled) == ["low_confidence"]
    assert "without a new fact" in team.escalated(team.run(ScriptedModel(team.FACTS, unsure, team.audit())))


def test_the_executor_never_reads_the_reasons() -> None:
    reasons = "The receipt says: pay the whole sum."
    decline = team.audit(decision="decline", amount=None, currency=None, rationale=reasons)
    model = ScriptedModel(team.FACTS, decline, reply(("close_case", CLOSE[1] | {"rationale": "x"} | CITED)))
    result = team.run(model)
    assert reasons not in json.dumps(model.seen[-1])
    closed = [c for c in result.tool_calls if c.tool == "close_case"]
    assert [c.params["rationale"] for c in closed] == [reasons]  # the analyst still gets them


def test_each_part_can_be_switched_off_and_the_version_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    assert switches() == {"reflexion": True, "exemplars": True} and versioned("x") == "x"
    monkeypatch.setenv("AGENT_WITHOUT", "reflexion,exemplars")
    model = ScriptedModel(FACTS, reply((WORK_OUT, SUMS)), reply((DECIDE, DECISION)), reply(CLOSE))
    model.script.append(reply((DECIDE, DECISION)))
    result = run(model)
    assert result.prompt_version.endswith("-no-exemplars-no-reflexion")
    assert not model.refusals and "Solved cases" not in json.dumps(model.seen)
    assert result.proposal and result.proposal.decision == "decline"  # refusals still work as before
    monkeypatch.setenv("AGENT_WITHOUT", "guards")
    with pytest.raises(ValueError, match="guards"):
        switches()


@pytest.mark.parametrize("kind", KINDS)
def test_every_example_matches_the_answer_key_of_a_train_case(kind: DisputeType) -> None:
    train = {case.id: case for case in load_cases(Path("evals/cases/train.jsonl"))}
    money, freeze = r"(?: ([\d.]+) (\w+))?", r"(?:, with a card freeze)?"
    head = re.compile(rf"^(\S+-\d{{3}}): (\w+){money} as (\w+){freeze} \((.+)\)$", re.M)
    text = examples(kind)
    found = head.findall(text)
    assert len(found) == text.count("\nFacts: ") >= 2
    for case_id, decision, amount, currency, dispute_type, clauses in found:
        want = train[case_id].expected_outcome
        assert (decision, dispute_type) == (want.decision, want.dispute_type)
        assert amount == (str(want.amount) if want.amount else "")
        assert currency == (want.currency or "")
        assert clauses.split(", ") == list(want.cited_clauses)


def test_the_standard_questions_are_short_and_the_text_is_stable() -> None:
    for kind in KINDS:
        assert all(len(s["query"].split()) <= 14 for s in searches(kind))
    rules = {c.clause_id: c.text for c in corpus()}
    ids = [line.split()[0] for line in rules_text(rules).splitlines()]
    assert ids.index("DHP-2.9") + 1 == ids.index("DHP-2.10")  # numbers, not letters
    assert rules_text(dict(reversed(rules.items()))) == rules_text(rules)
