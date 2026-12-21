"""Search the stored traces, logs and metric labels for personal data.

docker compose --profile sim run --rm ops scripts.scan_telemetry --minutes 60

Two searches: every name, email, phone number, IBAN and card number of the synthetic customers, and the
general patterns the services redact. A finding shows only the kind of data and where it is, never the value.
Exits with 1 if anything is found, or if there was no telemetry to search.
"""

import argparse
import json
import os
import re
from collections import Counter
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

from scripts.stack import LOKI, MOST, PROMETHEUS, find_traces, get, trace, window
from services.common.redaction import scrub

ROOT = Path(__file__).resolve().parent.parent
# Times and random IDs written by the monitoring tools. By chance some look like a card or phone number, so
# they are searched for the known customer values only.
MACHINE = {"startTimeUnixNano", "endTimeUnixNano", "timeUnixNano", "observed_timestamp"}
MACHINE |= {"traceId", "spanId", "parentSpanId", "trace_id", "span_id"}
FIELDS = {"customers": ("name", "email", "phone"), "accounts": ("iban",), "cards": ("pan",)}


def private_values(world: Path = ROOT / "data" / "world") -> dict[str, str]:
    """Each private value in small letters, and what kind it is."""
    found: dict[str, str] = {}
    for file, fields in FIELDS.items():
        for line in (world / f"{file}.jsonl").read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            found |= {row[field].casefold(): field for field in fields}
    return found


def strings(value: Any, field: str = "") -> Iterator[tuple[str, str]]:
    """Every text, with the name of the field it is in."""
    if isinstance(value, dict):
        # A span attribute is {"key": name, "value": {...}}: the name says more than "stringValue".
        name = str(value["key"]) if set(value) == {"key", "value"} else ""
        for key, item in value.items():
            yield "", str(key)
            yield from strings(item, name or (field if key.endswith("Value") else str(key)))
    elif isinstance(value, list):
        for item in value:
            yield from strings(item, field)
    elif isinstance(value, str):
        yield field, value


class Scanner:
    def __init__(self, private: dict[str, str]) -> None:
        self.private = private
        # One search for all values at once. Longest first, so a full value wins over a part of it.
        choices = "|".join(re.escape(v) for v in sorted(private, key=len, reverse=True))
        self.pattern = re.compile(rf"(?<!\w)(?:{choices})(?!\w)")
        self.seen: dict[str, bool] = {}

    def kinds(self, field: str, text: str) -> set[str]:
        found = {self.private[hit] for hit in self.pattern.findall(text.casefold())}
        if field in MACHINE:
            return found
        if text not in self.seen:  # most strings repeat thousands of times
            self.seen[text] = scrub(text) != text
        return found | ({"pattern"} if self.seen[text] else set())


def scan(scanner: Scanner, place: str, data: Any) -> tuple[int, list[dict[str, str]]]:
    texts = list(strings(data))
    return len(texts), [
        {"where": place, "field": field, "kind": kind}
        for field, text in texts
        for kind in sorted(scanner.kinds(field, text))
    ]


def stored(minutes: int) -> Iterator[tuple[str, str, Any]]:
    """Every trace, log line and metric label set, as (source, place, content)."""
    ids = [t["traceID"] for t in find_traces("{}", minutes)]
    with ThreadPoolExecutor(2) as pool:  # more at once can push Tempo over its memory limit
        for trace_id, data in zip(ids, pool.map(partial(trace, minutes=minutes), ids), strict=True):
            yield "traces", f"trace {trace_id}", data
    logs = get(f"{LOKI}/loki/api/v1/query_range", query='{service_name=~".+"}', limit=MOST, **window(minutes))
    for stream in logs["data"]["result"]:
        for at, line in stream["values"]:
            yield "log lines", f"log at {at}", [line, stream["stream"]]
    series = get(f"{PROMETHEUS}/api/v1/series", **{"match[]": '{__name__=~"nile_.*"}'}, **window(minutes))
    for labels in series["data"]:
        yield "metric series", f"metric {labels['__name__']}", labels


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--minutes", type=int, default=60)
    parser.add_argument("--out", type=Path, default=ROOT / "results" / "monitoring")
    args = parser.parse_args(argv)
    private = private_values()
    scanner = Scanner(private)
    searched: Counter[str] = Counter()
    findings = []
    for source, place, data in stored(args.minutes):
        count, hits = scan(scanner, place, data)
        searched[source] += 1
        searched["text fields"] += count
        findings += hits
    now = datetime.now(UTC)
    clean = not findings and searched["traces"] > 0
    report = {
        "git_sha": os.getenv("GIT_SHA", "unknown"),
        "created_at": now.isoformat(timespec="seconds"),
        "minutes": args.minutes,
        "private_values_searched_for": len(private),
        "searched": dict(searched),
        "found": len(findings),
        "by_kind": dict(Counter(f["kind"] for f in findings)),
        "examples": findings[:20],
        "clean": clean,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / f"{now.strftime('%Y%m%dT%H%M%SZ')}_pii_scan.json"
    path.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("searched", "found", "by_kind", "clean")}))
    print(f"Saved to {path}")
    return 0 if clean else 1


if __name__ == "__main__":
    raise SystemExit(main())
