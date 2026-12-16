"""Write the mock bank's records and evidence files. Usage: python -m scripts.generate_world [--seed 42]"""

import argparse
import shutil
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel

from scripts.worldgen.build import DEFAULT_SEED, build

ROOT = Path(__file__).resolve().parent.parent


def to_jsonl(rows: Sequence[BaseModel]) -> str:
    return "".join(row.model_dump_json(exclude_none=True) + "\n" for row in rows)


def write_world(seed: int, target: Path) -> None:
    generated = build(seed)
    shutil.rmtree(target, ignore_errors=True)
    (target / "evidence").mkdir(parents=True)
    for table in type(generated.world).model_fields:
        text = to_jsonl(getattr(generated.world, table))
        (target / f"{table}.jsonl").write_text(text, encoding="utf-8", newline="\n")
    for filename, content in generated.files.items():
        (target / "evidence" / filename).write_bytes(content)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    write_world(parser.parse_args().seed, ROOT / "data" / "world")
