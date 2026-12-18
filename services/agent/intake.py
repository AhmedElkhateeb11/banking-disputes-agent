"""Open a case in the bank. Trusted code with owner access; the agent never runs it."""

from uuid import uuid4

from psycopg.types.json import Jsonb

from services.agent.contract import Autonomy, CaseInput
from services.core_banking_mcp.bank import DB


def open_case(db: DB, case: CaseInput, autonomy: Autonomy = "L1", *, queued: bool = False) -> str:
    """Return the bank's own case ID. It is new every time, so the model must never see it."""
    case_id = f"{case.case_id}-{uuid4().hex[:8]}"
    # Count only purchases this customer owns. A request about anyone else's purchase must not reveal its
    # amount, so such a case opens with the smallest sum. The tools refuse every payment on it.
    db.execute(
        """INSERT INTO cases(case_id,customer_id,account_id,disputed_txn_ids,disputed_amount,filed_on,
            autonomy,conversation,queued)
        SELECT %(case)s,%(customer)s,%(account)s,%(txns)s,
               coalesce(sum((data->>'amount')::numeric),0.01),%(filed)s,%(autonomy)s,%(conversation)s,%(queued)s
        FROM transactions WHERE id=ANY(%(txns)s) AND customer_id=%(customer)s""",
        {
            "case": case_id,
            "customer": case.customer_id,
            "account": case.account_id,
            "txns": case.disputed_txn_ids,
            "filed": case.filed_on,
            "autonomy": autonomy,
            "queued": queued,
            "conversation": Jsonb([m.model_dump(mode="json") for m in case.conversation]),
        },
    )
    return case_id
