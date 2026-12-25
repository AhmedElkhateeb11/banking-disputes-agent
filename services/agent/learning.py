"""What the agent gets before it decides: policy clauses it searched for, and solved cases of the same type.

Reflexion is here too: when a check refuses the agent's work, the agent first writes down what went wrong.
Both ways of learning can be switched off, so that an eval can measure what each one adds.
"""

import os
from functools import cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

from services.world.models import DisputeType

REFLECT = (
    "This was refused: {problem}\n\nBefore you try again, reflect. Say what you got wrong, naming the fact "
    "or the clause that shows it, and what you will do differently. JSON only."
)
MAX_REFLECTIONS = 3


class Lesson(BaseModel):
    """What the model writes about its own mistake."""

    mistake: str = Field(max_length=400)
    next_step: str = Field(max_length=300)


def switches() -> dict[str, bool]:
    """config/learning.yaml, minus what AGENT_WITHOUT names. Read at each use, so one process can compare."""
    chosen: dict[str, bool] = yaml.safe_load(Path("config/learning.yaml").read_text(encoding="utf-8"))
    without = {name.strip() for name in os.getenv("AGENT_WITHOUT", "").split(",") if name.strip()}
    if unknown := without - chosen.keys():
        raise ValueError(f"AGENT_WITHOUT names unknown parts: {', '.join(sorted(unknown))}")
    return {name: on and name not in without for name, on in chosen.items()}


def versioned(prompt: str) -> str:
    """The prompt version for results and spans. A run without a part must never look like the full agent."""
    return prompt + "".join(f"-no-{name}" for name, on in sorted(switches().items()) if not on)


@cache
def _questions() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(Path("config/policy_questions.yaml").read_text(encoding="utf-8"))
    return loaded


def searches(kind: DisputeType) -> list[dict[str, Any]]:
    """The searches that code makes for every case of this type."""
    known = _questions()
    return [{"query": text, "k": known["clauses_per_question"]} for text in known[kind] + known["always"]]


@cache
def _examples(kind: DisputeType) -> str:
    return Path(f"data/exemplars/{kind.lower()}.md").read_text(encoding="utf-8").strip()


def examples(kind: DisputeType) -> str:
    """Solved train cases of this type, or nothing when exemplars are switched off."""
    if not switches()["exemplars"]:
        return ""
    about = "Other customers' cases. Learn how they were decided. Their facts are not yours."
    return f"# Solved cases\n\n{about}\n\n{_examples(kind)}"
