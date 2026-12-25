"""Connect an agent to the running bank, so the eval runner can score it.

python -m evals.run --split dev --agent evals.live:single
python -m evals.run --split dev --agent evals.live:rules

Each run gets a new bank case. Anything earlier runs left on this customer is undone first.
"""

import asyncio
import os

from services.agent import team as orchestration
from services.agent.contract import AgentRun, CaseInput
from services.agent.intake import open_case
from services.agent.model import Model
from services.agent.rules import VERSION, run_rules
from services.agent.single import investigate, prompt_version
from services.core_banking_mcp.bank import DB, connect
from services.tools.client import Client

URL = os.getenv("BANKING_URL", "http://127.0.0.1:8010/mcp/")
_models: dict[str, Model] = {}


def restore(db: DB, customer_id: str) -> None:
    """Reports need every run to start from the same bank."""
    db.execute("UPDATE transactions SET allocated=0 WHERE customer_id=%s", (customer_id,))
    db.execute("UPDATE cards SET frozen=false WHERE customer_id=%s", (customer_id,))


def rules(case: CaseInput, _run: int) -> AgentRun:
    """The fixed workflow. It needs the bank but no model."""
    with connect("owner") as db:
        restore(db, case.customer_id)
        case_id = open_case(db, case)
    return asyncio.run(run_rules(case, Client(case_id, "single", url=URL, prompt_version=VERSION)))


def single(case: CaseInput, run: int) -> AgentRun:
    name = os.getenv("MODEL_NAME", "qwen")
    model = _models.setdefault(name, Model(name, server_time=True))
    with connect("owner") as db:
        restore(db, case.customer_id)
        case_id = open_case(db, case)
    client = Client(case_id, "single", url=URL, model=name, prompt_version=prompt_version())
    return asyncio.run(investigate(case, client, model, run))


def team(case: CaseInput, run: int) -> AgentRun:
    name = os.getenv("MODEL_NAME", "qwen")
    model = _models.setdefault(name, Model(name, server_time=True))
    with connect("owner") as db:
        restore(db, case.customer_id)
        case_id = open_case(db, case)
    clients = orchestration.clients(case_id, model, URL)
    return asyncio.run(orchestration.investigate(case, clients, model, run))
