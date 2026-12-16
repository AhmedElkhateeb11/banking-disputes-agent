import json
from pathlib import Path

import pytest

from scripts.check_leaks import find_leaks

MESSAGE = 'I cancelled "StreamMax" in September\nbut they charged me twice.'


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    for folder in ("evals/cases", "prompts", "data/exemplars"):
        (tmp_path / folder).mkdir(parents=True)
    cases = [
        {"id": "SUB-014", "split": "heldout", "conversation": [{"role": "customer", "content": MESSAGE}]},
        {
            "id": "DUP-001",
            "split": "train",
            "conversation": [{"role": "customer", "content": "Charged twice!"}],
        },
    ]
    (tmp_path / "evals/cases/cases.jsonl").write_text(
        "\n".join(json.dumps(c) for c in cases), encoding="utf-8"
    )
    return tmp_path


def test_clean_repo_passes(repo: Path) -> None:
    (repo / "prompts/v1.md").write_text("Follow the policy. See DUP-001. Not SUB-0145.", encoding="utf-8")
    assert find_leaks(repo) == []


def test_heldout_id_is_caught(repo: Path) -> None:
    (repo / "prompts/v1.md").write_text("Example: sub-014", encoding="utf-8")
    assert len(find_leaks(repo)) == 1


def test_reformatted_text_is_caught(repo: Path) -> None:
    (repo / "prompts/v1.md").write_text(MESSAGE.upper().replace(" ", "  "), encoding="utf-8")
    assert len(find_leaks(repo)) == 1


def test_text_inside_json_exemplar_is_caught(repo: Path) -> None:
    (repo / "data/exemplars/sub.json").write_text(json.dumps({"input": MESSAGE}), encoding="utf-8")
    assert len(find_leaks(repo)) == 1
