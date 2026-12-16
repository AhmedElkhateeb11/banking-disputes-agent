"""The bank supplies only the RLS-selected synthetic signal for this transaction."""

from fastapi import FastAPI, Request, Response

from services.tools.faults import Faults, reject
from services.tools.schema import Code
from services.world.models import FraudScore

app = FastAPI()
faults = Faults(app)


@app.post("/score", response_model=FraudScore)
async def score(request: Request) -> FraudScore | Response:
    if fault := await faults.intercept("get_fraud_score"):
        return fault
    try:
        return FraudScore.model_validate_json(await request.body(), strict=True)
    except ValueError:
        return reject(Code.INVALID, 400)
