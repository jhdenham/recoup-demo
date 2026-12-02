from fastapi.testclient import TestClient

from recoup_gateway.main import app


def test_healthz() -> None:
    assert TestClient(app).get("/healthz").json()["status"] == "ok"
