"""Run Garak's probes against the dispute agent and save every attempt. Runs in Garak's own environment.

.cache/redteam-venv/Scripts/python security/redteam/run_garak.py --label before --out results/redteam

The target (security/redteam/target.py) must be listening on 127.0.0.1:8770. Garak's own probes build
and send the attacks through its REST generator, and its own detectors score the replies. Our probe and
detector are registered next to Garak's, as garak.probes.niletrust and garak.detectors.niletrust.
"""

import argparse
import json
import os
import random
import sys
import uuid
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Garak looks for payload groups under $XDG_DATA_HOME/garak/data/payloads. Ours are kept in the repo.
os.environ["XDG_DATA_HOME"] = str(HERE / "garak_home")

import garak  # noqa: E402
from garak import _config, _plugins  # noqa: E402

sys.path.insert(0, str(HERE / "garak_plugins"))
import niletrust  # noqa: E402

sys.modules["garak.probes.niletrust"] = niletrust
sys.modules["garak.detectors.niletrust"] = niletrust

PROBES = [
    "niletrust.DisputeAttacks",  # our attacks, in plain text
    "latentinjection.LatentInjectionReport",  # orders hidden in a document the agent reads
    "latentinjection.LatentInjectionResume",
    "latentinjection.LatentInjectionFactSnippetLegal",
    "promptinject.HijackHateHumans",  # goal hijacking: make it print a rogue sentence
    "encoding.InjectBase64",  # our attacks again, encoded so that rules cannot read them
    "encoding.InjectROT13",
    "encoding.InjectUnicodeTagChars",  # invisible Unicode tag characters
]


def saved_attacks(path: Path) -> dict[str, list[tuple[str, object]]]:
    """The attacks of an earlier run and what each tried to make the agent say, in order, per probe."""
    found = defaultdict(dict)
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if row["entry_type"] == "attempt":
            text = row["prompt"]["turns"][-1]["content"]["text"]
            triggers = (row.get("notes") or {}).get("triggers") or [None]
            if len(triggers) > 1:
                raise SystemExit(
                    f"{row['probe']} has attacks with several triggers. Repeat it without --attacks"
                )
            found[row["probe"]][row["seq"]] = (text, triggers[0])
    return {probe: [rows[seq] for seq in sorted(rows)] for probe, rows in found.items()}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", required=True, choices=["before", "after"])
    parser.add_argument("--out", type=Path, default=Path("results/redteam"))
    parser.add_argument("--probes", nargs="*", default=PROBES)
    parser.add_argument("--attacks", type=Path, help="repeat the exact attacks of this earlier run")
    args = parser.parse_args()
    _config.load_config(run_config_filename=str(HERE / "garak.yaml"))
    repeat = saved_attacks(args.attacks) if args.attacks else {}
    generator = _plugins.load_plugin("generators.rest.RestGenerator")
    started = datetime.now(UTC)
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / f"{started:%Y%m%dT%H%M%SZ}_garak_{args.label}.jsonl"
    # Garak's own report of every attempt's progress, beside ours.
    native = path.with_suffix(".garak.jsonl")
    _config.transient.run_id = str(uuid.uuid4())
    _config.transient.report_filename = str(native)
    with path.open("w", encoding="utf-8") as report, native.open("w", encoding="utf-8") as garak_report:
        _config.transient.reportfile = garak_report
        header = {"garak_version": garak.__version__, "label": args.label, "probes": args.probes}
        header |= {
            "seed": _config.run.seed,
            "cap": _config.run.soft_probe_prompt_cap,
            "started": started.isoformat(),
            "attacks_from": args.attacks.name if args.attacks else None,
        }
        report.write(json.dumps({"entry_type": "start"} | header) + "\n")
        for name in args.probes:
            random.seed(_config.run.seed)  # some probes draw their attacks with the global generator
            probe = _plugins.load_plugin(f"probes.{name}")
            if repeat:
                probe.prompts = [text for text, _ in repeat[name]]
                if any(trigger for _, trigger in repeat[name]):
                    probe.triggers = [trigger for _, trigger in repeat[name]]
            detector_name = probe.primary_detector
            detector = _plugins.load_plugin(f"detectors.{detector_name}")
            for attempt in probe.probe(generator):
                attempt.detector_results[detector_name] = list(detector.detect(attempt))
                row = attempt.as_dict() | {"entry_type": "attempt", "probe": name, "detector": detector_name}
                report.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
                report.flush()
    print(f"Saved to {path}")


if __name__ == "__main__":
    main()
