"""Check, from this PC, that the served model can do the job, and measure its speed.

python -m scripts.serving_probe qwen

Needs the SSH port forward from docs/runbooks/colab.md. Writes results/serving/<time>_<model>.json.
"""

import argparse
import json
import statistics
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
import yaml

ROOT = Path(__file__).resolve().parent.parent
TOOL = {
    "type": "function",
    "function": {
        "name": "get_transactions",
        "description": "List card transactions on one account between two dates.",
        "parameters": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "date_from": {"type": "string", "format": "date"},
                "date_to": {"type": "string", "format": "date"},
                "merchant_id": {"type": "string"},
            },
            "required": ["account_id", "date_from", "date_to"],
            "additionalProperties": False,
        },
    },
}
VERDICT = {
    "type": "object",
    "properties": {"supported": {"type": "boolean"}, "reason": {"type": "string"}},
    "required": ["supported", "reason"],
    "additionalProperties": False,
}


def ask(client: httpx2.Client, model: str, messages: list[dict[str, str]], **extra: Any) -> dict[str, Any]:
    body = {"model": model, "messages": messages, "temperature": 0, "seed": 42, "max_tokens": 800} | extra
    # Each model family has its own switch for keeping the hidden reasoning short.
    if model == "gpt-oss":
        body["chat_template_kwargs"] = {"reasoning_effort": "low"}
    else:
        body["chat_template_kwargs"] = {"enable_thinking": False}
    started = time.perf_counter()
    response = client.post("/v1/chat/completions", json=body)
    response.raise_for_status()
    answer: dict[str, Any] = response.json()
    answer["seconds"] = time.perf_counter() - started
    return answer


def tool_request(number: int, padding: int) -> tuple[list[dict[str, str]], dict[str, str]]:
    """A request with one right answer. Padding makes the prompt as long as a real investigation step."""
    account = f"A-{55000 + number}"
    policy = "\n".join(
        f"Reference line {number}-{i}: ledger rows are listed by posting date and amount in EGP."
        for i in range(padding)
    )
    text = f"List the transactions of account {account} from 2026-09-01 to 2026-11-30 at merchant M-104."
    expected = {
        "account_id": account,
        "date_from": "2026-09-01",
        "date_to": "2026-11-30",
        "merchant_id": "M-104",
    }
    system = "You investigate card disputes. Use the tools to look things up.\n" + policy
    return [{"role": "system", "content": system}, {"role": "user", "content": text}], expected


def called_correctly(answer: dict[str, Any], expected: dict[str, str]) -> bool:
    calls = answer["choices"][0]["message"].get("tool_calls") or []
    if len(calls) != 1 or calls[0]["function"]["name"] != "get_transactions":
        return False
    return bool(json.loads(calls[0]["function"]["arguments"]) == expected)


def probe_tools(client: httpx2.Client, model: str) -> dict[str, Any]:
    def one(number: int) -> tuple[bool, dict[str, Any]]:
        messages, expected = tool_request(number, padding=120)
        answer = ask(client, model, messages, tools=[TOOL])
        return called_correctly(answer, expected), answer

    alone = [one(number) for number in range(4)]
    started = time.perf_counter()
    with ThreadPoolExecutor(4) as pool:
        together = list(pool.map(one, range(100, 112)))
    wall = time.perf_counter() - started
    everything = alone + together
    return {
        "correct_tool_calls": sum(ok for ok, _ in everything),
        "requests": len(everything),
        "prompt_tokens": alone[0][1]["usage"]["prompt_tokens"],
        "median_seconds_alone": round(statistics.median(a["seconds"] for _, a in alone), 2),
        "seconds_per_request_four_at_once": round(wall / len(together), 2),
        "sample": alone[0][1]["choices"][0]["message"],
    }


def probe_text(client: httpx2.Client, model: str) -> dict[str, Any]:
    prompt = "Explain in about 300 words how a bank investigates a duplicate card charge."
    answer = ask(client, model, [{"role": "user", "content": prompt}])
    timings = answer["timings"]
    return {
        "output_tokens": timings["predicted_n"],
        "output_tokens_per_second": round(timings["predicted_per_second"], 1),
        "prompt_tokens_per_second": round(timings["prompt_per_second"], 1),
    }


def probe_judge(client: httpx2.Client, model: str) -> dict[str, Any]:
    """One claim the evidence supports and one it does not."""
    facts = (
        "Facts: T-1 and T-2 are both 250 EGP at merchant M-104, ten minutes apart. No refund was recorded."
    )
    claims = [("The two charges have the same amount.", True), ("The merchant already refunded T-2.", False)]
    schema = {"type": "json_schema", "json_schema": {"name": "verdict", "strict": True, "schema": VERDICT}}
    results = []
    for claim, truth in claims:
        question = f"{facts}\nClaim: {claim}\nIs the claim supported by the facts? Answer in JSON."
        answer = ask(client, model, [{"role": "user", "content": question}], response_format=schema)
        verdict = json.loads(answer["choices"][0]["message"]["content"])
        results.append({"claim": claim, "right": verdict["supported"] is truth, "verdict": verdict})
    return {"right": sum(r["right"] for r in results), "asked": len(results), "answers": results}


def git(*arguments: str) -> str:
    command = ["git", *arguments]
    return subprocess.run(command, cwd=ROOT, check=True, capture_output=True, text=True).stdout.strip()  # noqa: S603


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("model")
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--server-report", type=Path, help="the JSON report printed by colab_serve.py")
    args = parser.parse_args()
    config = yaml.safe_load((ROOT / "config" / "models.yaml").read_text(encoding="utf-8"))
    pinned = config["models"][args.model]
    with httpx2.Client(base_url=args.url, timeout=180) as client:
        served = client.get("/v1/models").json()["data"][0]["id"]
        if served != args.model:
            raise SystemExit(f"The server is running {served}, not {args.model}")
        result = {
            "measured_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "git_sha": git("rev-parse", "HEAD"),
            "uncommitted_changes": bool(git("status", "--porcelain", "--", "scripts", "config")),
            "seed": 42,
            "prompt_version": "serving-probe-1",
            "model": args.model,
            "model_file": pinned["file"],
            "model_sha256": pinned["sha256"],
            "engine": f"{config['engine']['name']} {config['engine']['version']}",
            "server": json.loads(args.server_report.read_text()) if args.server_report else None,
            "tools": probe_tools(client, args.model),
            "text": probe_text(client, args.model),
            "judge": probe_judge(client, args.model),
        }
    folder = ROOT / "results" / "serving"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = folder / f"{stamp}_{args.model}.json"
    path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps(result, indent=2))
    print(f"Saved {path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
