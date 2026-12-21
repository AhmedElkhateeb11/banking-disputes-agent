"""Turn traces of failed and escalated cases into draft eval cases, for a person to review.

docker compose --profile sim run --rm ops scripts.export_candidates --minutes 60

Tempo says which cases went wrong, but shows only a hash of each case. The bank's database has the rest.
A draft has everything except the answer key: the reviewer fills in the expected fields, removes "review" and
moves the case to evals/cases. What the agent decided stays in "review", so nobody takes it for the answer.

Left out: cases already in the eval set, repeats, and runs that stopped because no saved answer existed.
Customer names and contact details are redacted, because drafts are committed.
"""

import argparse
import hashlib
import json
from collections import Counter
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from evals.run import load_cases, to_input
from scripts.stack import find_traces
from services.agent.contract import AgentRun, Message
from services.common.redaction import names, scrub
from services.common.telemetry import SERVICE_ERRORS, case_hash
from services.core_banking_mcp.bank import Row, connect

ROOT = Path(__file__).resolve().parent.parent
QUERY = (
    '{ name = "case.request" && resource.service.name = "agent" && span.case.outcome != "success" }'
    " | select(span.case.hash)"
)
CASES = """SELECT c.*, p.data->>'name' AS customer, r.run,
  (SELECT coalesce(jsonb_object_agg(d.id, d.data->>'filename'), '{}') FROM documents d
    WHERE d.customer_id=c.customer_id) AS files
  FROM cases c JOIN customers p ON p.id=c.customer_id
  JOIN LATERAL (SELECT run FROM agent_runs a WHERE a.case_id=c.case_id ORDER BY run_id DESC LIMIT 1) r ON true
  WHERE c.queued ORDER BY c.case_id"""


def failed_cases(minutes: int) -> dict[str, str]:
    """Case hash to trace ID."""
    found = {}
    for item in find_traces(QUERY, minutes):
        for spans in item.get("spanSets") or [item["spanSet"]]:
            for span in spans["spans"]:
                values = {a["key"]: a["value"].get("stringValue") for a in span.get("attributes", [])}
                if digest := values.get("case.hash"):
                    found[digest] = item["traceID"]
    return found


def broken_tools(run: AgentRun) -> list[str]:
    return sorted({f"{c.tool}:{c.error_code}" for c in run.tool_calls if c.error_code in SERVICE_ERRORS})


def fingerprint(
    customer: str, txns: Sequence[str], messages: Iterable[Message], broken: Sequence[str]
) -> str:
    said = [(m.role, m.content, m.document_id) for m in messages]
    return hashlib.sha256(json.dumps([customer, sorted(txns), said, sorted(broken)]).encode()).hexdigest()


def known_cases() -> set[str]:
    """The whole eval set, held-out included, so that no held-out case comes back as a draft."""
    inputs = [to_input(c) for f in (ROOT / "evals" / "cases").glob("*.jsonl") for c in load_cases(f)]
    return {fingerprint(i.customer_id, i.disputed_txn_ids, i.conversation, []) for i in inputs}


def draft(row: Row, run: AgentRun, trace_id: str, broken: Sequence[str], mark: str) -> dict[str, Any]:
    proposal = run.proposal
    token = names.set((row["customer"],))
    try:
        messages = [Message.model_validate(m) for m in row["conversation"]]
        turns = []
        for m in messages:
            turn: dict[str, Any] = {"role": m.role, "content": scrub(m.content)}
            if m.document_id:
                turn["attachment"] = "evidence/" + row["files"].get(m.document_id, m.document_id)
            turns.append(turn)
        review = {
            "status": "pending",
            "trace_id": trace_id,
            "agent_decided": proposal.decision if proposal else None,
            "agent_said": scrub(proposal.rationale) if proposal else None,
            "error": scrub(run.error) if run.error else None,
            "prompt_version": run.prompt_version,
        }
    finally:
        names.reset(token)
    return {
        "id": f"CAND-{mark[:8]}",
        "split": None,
        "tags": ["from_trace", *(["tool_failure"] if broken else [])],
        "state": {
            "customer_id": row["customer_id"],
            "account_id": row["account_id"],
            "disputed_txn_ids": row["disputed_txn_ids"],
            "filed_on": row["filed_on"].isoformat(),
            "world_seed": 42,
            "fixtures": [f"fault:{b}" for b in broken],
        },
        "conversation": turns,
        "expected_tool_calls": None,
        "allowed_calls": [],
        "must_not_call": None,
        "expected_outcome": None,
        "expected_escalation": None,
        "review": review,
    }


def drafts(
    rows: Iterable[Row], failed: dict[str, str], known: set[str]
) -> tuple[list[dict[str, Any]], Counter[str]]:
    kept: dict[str, dict[str, Any]] = {}
    left_out: Counter[str] = Counter()
    for row in rows:
        trace_id = failed.get(case_hash(row["case_id"]))
        if not trace_id:
            continue
        run = AgentRun.model_validate(row["run"])
        messages = [Message.model_validate(m) for m in row["conversation"]]
        broken = broken_tools(run)
        mark = fingerprint(row["customer_id"], row["disputed_txn_ids"], messages, broken)
        if "CacheMiss" in (run.error or ""):
            left_out["no saved answer"] += 1
        elif mark in known:
            left_out["already in the eval set"] += 1
        elif mark in kept:
            left_out["repeat"] += 1
        else:
            kept[mark] = draft(row, run, trace_id, broken, mark)
    return list(kept.values()), left_out


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--minutes", type=int, default=60)
    parser.add_argument("--most", type=int, default=20, help="write at most this many drafts")
    parser.add_argument("--out", type=Path, default=ROOT / "evals" / "candidates")
    args = parser.parse_args(argv)
    failed = failed_cases(args.minutes)
    with connect("owner") as db:
        rows = db.execute(CASES).fetchall()
    found, left_out = drafts(rows, failed, known_cases())
    args.out.mkdir(parents=True, exist_ok=True)
    new = [d for d in found if not (args.out / f"{d['id']}.json").exists()][: args.most]
    for item in new:
        text = json.dumps(item, indent=1, ensure_ascii=False) + "\n"
        (args.out / f"{item['id']}.json").write_text(text, encoding="utf-8")
    print(f"{len(failed)} failed or escalated traces, {len(found)} usable drafts, {len(new)} new files")
    print("Left out:", dict(left_out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
