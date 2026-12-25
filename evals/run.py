"""Run an agent on eval cases and write a results file.

python -m evals.run --split dev --agent always-escalate
python -m evals.run --case path/to/new_case.json --agent package.module:function
"""

import argparse
import hashlib
import importlib
import json
import re
import subprocess
import sys
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from evals.schema import EvalCase
from evals.score import score, summarise
from services.agent.contract import Agent, AgentRun, CaseInput, Message, Proposal, ToolCall
from services.world.policy import all_clauses

ROOT = Path(__file__).resolve().parent.parent


def load_cases(path: Path) -> list[EvalCase]:
    """Read one JSON case, a JSON list of cases, or one case per line."""
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".jsonl":
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    else:
        data = json.loads(text)
        rows = data if isinstance(data, list) else [data]
    cases = [EvalCase.model_validate(row) for row in rows]
    if not cases or len({case.id for case in cases}) != len(cases):
        raise ValueError(f"{path} has no cases or repeats a case ID")
    return cases


def to_input(case: EvalCase) -> CaseInput:
    """Give the agent only what a real intake would contain. Case IDs hint at the answer, so hide them."""
    return CaseInput(
        case_id="CASE-" + hashlib.sha256(case.id.encode()).hexdigest()[:10],
        customer_id=case.state.customer_id,
        account_id=case.state.account_id,
        disputed_txn_ids=case.state.disputed_txn_ids,
        filed_on=case.state.filed_on,
        conversation=[
            Message(
                role=turn.role,
                content=turn.content,
                document_id=Path(turn.attachment).stem if turn.attachment else None,
            )
            for turn in case.conversation
        ],
    )


def always_escalate(case: CaseInput, _run: int) -> AgentRun:
    """The floor: an agent that does nothing useful. Any real agent has to beat this."""
    return AgentRun(
        proposal=Proposal(decision="escalate", dispute_type="DUP", confidence=0),
        tool_calls=[ToolCall(tool="escalate_to_analyst", params={"case_id": case.case_id})],
    )


def find_agent(name: str) -> Agent:
    if name == "always-escalate":
        return always_escalate
    module, _, function = name.partition(":")
    return cast(Agent, getattr(importlib.import_module(module), function))


def run_once(agent: Agent, case: EvalCase, index: int) -> AgentRun:
    """A crash counts as a failed run. It must not stop the evaluation or disappear from the average."""
    start = time.perf_counter()
    try:
        run = agent(to_input(case), index)
    except Exception as exc:
        run = AgentRun(proposal=None, error=f"{type(exc).__name__}: {exc}")
    if run.latency_seconds is None and not run.replayed:
        run = run.model_copy(update={"latency_seconds": time.perf_counter() - start})
    return run


def known_clauses() -> set[str]:
    """The policy, the procedures and the fraud playbook: the agent can find and cite all of them."""
    return set(all_clauses())


def _git(*args: str) -> str:
    command = ["git", *args]
    done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=False)  # noqa: S603
    return done.stdout.strip() if done.returncode == 0 else "unknown"


def evaluate(
    agent: Agent, name: str, cases: Sequence[EvalCase], runs: int, workers: int = 1
) -> dict[str, Any]:
    # Read before the run starts: it is this code that gets measured, even if files change meanwhile.
    # New files under results/ are output, so they do not count as changes to the code.
    git_sha = _git("rev-parse", "HEAD")
    changed = bool(_git("status", "--porcelain", "--", ".", ":(exclude)results"))
    clauses = known_clauses()
    records = []
    scores = []
    for index in range(runs):
        with ThreadPoolExecutor(workers) as pool:
            done = list(pool.map(lambda case: run_once(agent, case, index), cases))  # noqa: B023
        for case, run in zip(cases, done, strict=True):
            result = score(case, run, index, clauses)
            scores.append(result)
            records.append({"score": result.model_dump(), "run": run.model_dump(mode="json")})
    content = "".join(case.model_dump_json() for case in cases)
    return {
        "agent": name,
        "models": sorted({r["run"]["model"] for r in records}),
        "prompt_versions": sorted({r["run"]["prompt_version"] for r in records}),
        "git_sha": git_sha,
        "uncommitted_changes": changed,
        "seeds": sorted({case.state.world_seed for case in cases}),
        "splits": sorted({case.split for case in cases}),
        "cases_sha256": hashlib.sha256(content.encode()).hexdigest(),
        "workers": workers,
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "summary": summarise(scores),
        "records": records,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--split", choices=["train", "dev", "heldout"], default="dev")
    source.add_argument("--case", type=Path, help="a file with one or more new cases")
    parser.add_argument("--agent", default="always-escalate", help="always-escalate or module:function")
    parser.add_argument("--runs", type=int, default=1, choices=range(1, 21), metavar="1-20")
    # Cases that share a customer would disturb each other, so keep 1 for such a file.
    parser.add_argument("--workers", type=int, default=1, choices=range(1, 5), metavar="1-4")
    parser.add_argument("--out", type=Path, default=ROOT / "results" / "eval")
    args = parser.parse_args(argv)

    path = args.case or ROOT / "evals" / "cases" / f"{args.split}.jsonl"
    try:
        cases = load_cases(path)
        agent = find_agent(args.agent)
    except (OSError, ValueError, ImportError, AttributeError) as exc:
        print(f"Cannot start the evaluation: {exc}", file=sys.stderr)
        return 2
    report = evaluate(agent, args.agent, cases, args.runs, args.workers)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    label = re.sub(r"[^a-z0-9]+", "-", args.agent.lower())
    args.out.mkdir(parents=True, exist_ok=True)
    target = args.out / f"{stamp}_{path.stem}_{label}.json"
    target.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps(report["summary"], indent=2))
    print(f"Saved to {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
