"""Write the eval cases with their correct answers. Usage: python -m scripts.generate_disputes [--seed 42]"""

import argparse
from pathlib import Path

from scripts.generate_world import ROOT, to_jsonl
from scripts.worldgen.build import DEFAULT_SEED, SPLITS, build


def write_disputes(seed: int, target: Path) -> None:
    cases = build(seed).cases
    target.mkdir(parents=True, exist_ok=True)
    for split in (*SPLITS, "timed"):
        text = to_jsonl([case for case in cases if case.split == split])
        (target / f"{split}.jsonl").write_text(text, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    write_disputes(parser.parse_args().seed, ROOT / "evals" / "cases")
