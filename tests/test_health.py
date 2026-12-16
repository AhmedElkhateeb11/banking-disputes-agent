import pytest
from fastapi.testclient import TestClient

from services.agent import main

client = TestClient(main.app)


@pytest.mark.parametrize(
    ("state", "code", "status"),
    [((True, True), 200, "ok"), ((True, False), 503, "degraded"), ((False, False), 503, "degraded")],
)
def test_health_reflects_dependencies(
    monkeypatch: pytest.MonkeyPatch, state: tuple[bool, bool], code: int, status: str
) -> None:
    monkeypatch.setattr(main, "check_database", lambda: state)
    response = client.get("/healthz")
    assert response.status_code == code
    assert response.json()["status"] == status


def test_unreachable_database_is_reported_not_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PGHOST", "127.0.0.1")
    monkeypatch.setenv("PGPORT", "1")
    assert main.check_database() == (False, False)
