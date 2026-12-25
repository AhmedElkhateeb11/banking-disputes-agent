import asyncio
import secrets
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from services.core_banking_mcp import main
from services.core_banking_mcp.bank import requires_approval
from services.evidence_service.main import extract
from services.fraud_service.main import app as fraud
from services.tools.auth import Identity
from services.tools.client import TIMEOUTS, Client, decode
from services.tools.schema import (
    INPUTS,
    ROLES,
    WRITES,
    Code,
    Credit,
    Failure,
    Pending,
    Question,
    Role,
    failure,
)
from services.world.models import Document
from services.world.policy import policy_values


@pytest.mark.parametrize("amount", [True, 0, 1.0, "0.00", "-1", "1.002", "NaN", "1e3", "1 " * 500])
def test_amount(amount: object) -> None:
    with pytest.raises(ValidationError):
        Credit.model_validate({"amount": amount, "currency": "EGP"})


def test_credentials_and_malformed_success(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BANK_ENV", "production")
    monkeypatch.setenv("BANK_HMAC_KEY", "local-" + secrets.token_hex())
    with pytest.raises(RuntimeError):
        Identity("case", "router").headers()
    record, result = asyncio.run(Client("case", "router").call("escalate_to_analyst", {}))
    assert result == failure(Code.DENIED) and record.attempts == 1
    payload = {"content": [], "structuredContent": {"status": "ok"}}
    assert decode("issue_final_refund", payload) == failure(Code.MALFORMED)
    assert decode("request_customer_info", payload) == failure(Code.MALFORMED)


def test_permissions_and_inputs() -> None:
    assert set(TIMEOUTS) == set(INPUTS) == ROLES["single"]
    assert ROLES["router"] == {"escalate_to_analyst"}
    assert ROLES["auditor"] == {"get_case_state", "search_policy"}
    assert "search_policy" not in ROLES["investigator"]  # it reads what customers write
    assert ROLES["investigator"] & WRITES.keys() == {"request_customer_info"}
    assert ROLES["executor"] == {
        "freeze_card",
        "issue_final_refund",
        "issue_provisional_credit",
        "file_chargeback",
        "close_case",
    }
    for schema in INPUTS.values():
        assert not {"case_id", "role", "approval", "idempotency_key"} & schema.model_fields.keys()
        with pytest.raises(ValidationError):
            schema.model_validate({"case_id": "other"})
    with pytest.raises(ValidationError):
        Question.model_validate({"question_template_id": "receipt", "params": {"message": "arbitrary"}})
    for field, value in [("account_id", "a' OR true"), ("date_from", "2026-02-31")]:
        with pytest.raises(ValidationError):
            INPUTS["get_transactions"].model_validate({"account_id": "A-1", field: value})


def test_policy_gate() -> None:
    values = policy_values()
    for currency, rate in [("EGP", Decimal(1)), ("USD", values["usd_to_egp_threshold_rate"])]:
        limit = values["provisional_credit_auto_max_egp"] / rate
        assert not requires_approval("issue_provisional_credit", limit, currency)
        assert requires_approval("issue_provisional_credit", limit + Decimal("0.01"), currency)
    for tool in ROLES["executor"] - {"issue_provisional_credit"}:
        assert requires_approval(tool, Decimal(0), "EGP")


def test_documents() -> None:
    formats = set()
    for line in Path("data/world/documents.jsonl").read_text(encoding="utf8").splitlines():
        doc = Document.model_validate_json(line)
        if doc.media_type in formats:
            continue
        formats.add(doc.media_type)
        evidence = extract(doc)
        assert evidence.kind and evidence.untrusted_content and evidence.dates
        assert evidence.merchant_name
        with pytest.raises(ValueError):
            extract(doc.model_copy(update={"filename": "../anything.txt"}))
    assert len(formats) == 3


def test_mcp(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BANK_HMAC_KEY", secrets.token_hex())
    monkeypatch.setenv("FAULTS_ENABLED", "0")

    async def exercise() -> None:
        transport = httpx.ASGITransport(app=main.app)
        original = httpx.AsyncClient

        def local(**kwargs: Any) -> httpx.AsyncClient:
            return original(transport=transport, **kwargs)

        monkeypatch.setattr(httpx, "AsyncClient", local)
        async with main.lifespan(main.app):
            for role, tools in ROLES.items():
                assert await Client("case", cast(Role, role)).list_tools() == sorted(tools)
            auditor = Client("case", "auditor")
            _, bad = await auditor.call("get_case_state", {"case_id": "forged"})
            assert bad == failure(Code.INVALID)
            _, bad = await auditor.call("get_transaction", {"txn_id": "T-1"})
            assert bad == failure(Code.DENIED)

            def propose(*args: Any) -> Pending:
                return Pending(proposal_id="p")

            monkeypatch.setattr(main, "action", propose)
            record, result = await Client("case", "executor").call(
                "freeze_card", {"card_id": "K", "reason": "test"}
            )
            assert record.status == "pending_approval" and result == Pending(proposal_id="p")
            async with local() as client:
                for headers in [
                    {},
                    Identity("case", "single").headers() | {"x-case": "other"},
                    Identity("case", "single").headers() | {"x-role": "executor"},
                ]:
                    assert (await client.post(auditor.url, headers=headers, json={})).status_code == 403

    asyncio.run(exercise())


@pytest.mark.parametrize("mode", ["timeout", "slow", "empty", "error_500", "malformed_json", "wrong_schema"])
def test_faults(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    key = secrets.token_hex()
    monkeypatch.setenv("FAULT_ADMIN_KEY", key)
    monkeypatch.setenv("FAULTS_ENABLED", "0")
    path = "/admin/fault"
    headers = {"x-admin-key": key}
    delays = []

    async def delay(seconds: float) -> None:
        delays.append(seconds)

    with TestClient(fraud) as client:
        assert client.post(path, headers=headers).status_code == 404
        monkeypatch.setenv("FAULTS_ENABLED", "1")
        assert client.post(path).status_code == 403
        monkeypatch.setattr(asyncio, "sleep", delay)
        config = {"mode": mode, "count": 1, "tool": "get_fraud_score", "delay": 3.5}
        assert client.post(path, headers=headers, json=config).status_code == 204
        data = {"txn_id": "T-1", "score": 0.1, "signals": []}
        response = client.post("/score", json=data)
        if mode in {"slow", "timeout"}:
            assert delays == [3.5 if mode == "slow" else 20]
            assert response.status_code == (504 if mode == "timeout" else 200)
        elif mode == "error_500":
            assert response.status_code == 500
        elif mode == "wrong_schema":
            assert "score" not in response.json()
        else:
            with pytest.raises(ValueError):
                response.json()
        assert client.post("/score", json=data).json() == data
        client.post(path, headers=headers, json={"mode": "error_500"})
        client.post(path, headers=headers, json={"mode": "clear"})
        assert client.post("/score", json=data).json() == data


def test_retry_and_bad_response(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BANK_HMAC_KEY", secrets.token_hex())
    keys = []

    async def post(client: httpx.AsyncClient, url: str, **kwargs: Any) -> httpx.Response:
        keys.append(kwargs["headers"]["x-idempotency-key"])
        if len(keys) == 1:
            raise httpx.ConnectError("offline")
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": kwargs["json"]["id"],
                "result": {"content": [], "structuredContent": {"unrelated": "data"}},
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    record, error = asyncio.run(Client("case", "executor").call("close_case", {}))
    assert isinstance(error, Failure) and error.error_code == Code.MALFORMED
    assert record.attempts == 2 and len(set(keys)) == 1 and keys[0]
