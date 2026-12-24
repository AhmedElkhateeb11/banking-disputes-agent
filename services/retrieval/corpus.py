"""Only files pinned in the reviewed corpus manifest can enter retrieval."""

import hashlib
import re
from pathlib import Path

from pydantic import BaseModel

ROOT = Path(__file__).resolve().parents[2]
CLAUSE = re.compile(r"^\*\*(DHP-\d+\.\d+|FPB-\d+|SOP-[A-Z]+-\d+)(.*?)\*\* (.+)$", re.M)


class Chunk(BaseModel):
    clause_id: str
    text: str
    source: str
    sha256: str
    version: str
    approved_by: str
    approved: bool
    retired: bool = False


def corpus() -> list[Chunk]:
    chunks = []
    for line in Path(__file__).with_name("approved.sha256").read_text(encoding="utf8").splitlines():
        expected, source = line.split()
        raw = (ROOT / source).read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if digest != expected:
            raise ValueError(f"Review required for {source}")
        document = raw.decode("utf8")
        version = re.search(r"\bVersion (\d+\.\d+)", document)
        matches = CLAUSE.findall(document)
        if not version or not matches or len(matches) != document.count("\n**"):
            raise ValueError(f"Invalid policy format in {source}")
        for clause_id, title, body in matches:
            chunks.append(
                Chunk(
                    clause_id=clause_id,
                    text=f"{title.strip()} {body}".lstrip(". "),
                    source=source,
                    sha256=digest,
                    version=version[1],
                    approved=True,
                    approved_by="NileTrust policy manifest",
                )
            )
    if not chunks or len({c.clause_id for c in chunks}) != len(chunks):
        raise ValueError("Empty corpus or duplicate clause IDs")
    return chunks
