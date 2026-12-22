"""Shadow rollout: a second agent version works on a copy of each case, and nothing it does counts.

The copy is opened at autonomy L0, so the bank turns every action on money, cards or messages into a proposal
that nobody approves. It stays out of the analysts' queue. The version that serves customers never sees it.
"""

import os

from services.agent.contract import AgentRun, CaseInput
from services.agent.intake import open_case
from services.core_banking_mcp.bank import connect
from services.ui import desk

SHADOW_URL = os.getenv("SHADOW_AGENT_URL", "http://agent-shadow:8000")


def mirror(case: CaseInput) -> AgentRun:
    with connect("owner") as db:
        case_id = open_case(db, case, "L0")
    run = desk.ask_agent(case_id, SHADOW_URL)
    desk.save_run(case_id, run)
    return run
