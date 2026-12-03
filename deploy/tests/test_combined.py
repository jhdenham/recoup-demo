"""The combined app: a signed Stripe webhook to /gateway reaches the Case API in-process."""

import hashlib
import hmac
import json
import time
import uuid
from collections.abc import Iterator

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select

import combined
from recoup_cases import seed_data as data
from recoup_cases.models import Case
from recoup_gateway.main import app as gateway_app
from recoup_gateway.main import get_settings
from recoup_shared.settings import Settings

from .conftest import FakeTemporal

SECRET = "whsec_test_combined"


@pytest.fixture
def client(seeded: Engine) -> Iterator[TestClient]:
    # Nothing listens on this port: if the gateway used the network, the post would fail.
    gateway_app.dependency_overrides[get_settings] = lambda: Settings(
        stripe_webhook_secret=SECRET, case_api_base_url="http://127.0.0.1:9"
    )
    gateway_app.state.seen_events.clear()
    try:
        # No `with`: the Case API lifespan would create tables in the real schema.
        yield TestClient(combined.app)
    finally:
        gateway_app.dependency_overrides.pop(get_settings, None)
        gateway_app.state.seen_events.clear()


def _payment_failed(invoice_id: str) -> dict:
    return {
        "id": f"evt_{uuid.uuid4().hex[:24]}",
        "object": "event",
        "created": int(time.time()),
        "livemode": False,
        "type": "invoice.payment_failed",
        "data": {
            "object": {
                "id": invoice_id,
                "object": "invoice",
                "customer": data.HERO_STRIPE_CUSTOMER_ID,
                "amount_due": 1_200_000,
                "currency": "usd",
                "attempt_count": 1,
            }
        },
    }


def _send(client: TestClient, payload: dict) -> httpx.Response:
    raw = json.dumps(payload).encode()
    t = int(time.time())
    sig = hmac.new(SECRET.encode(), f"{t}.".encode() + raw, hashlib.sha256).hexdigest()
    return client.post(
        "/gateway/webhooks/stripe", content=raw, headers={"Stripe-Signature": f"t={t},v1={sig}"}
    )


def _cases(engine: Engine, invoice_id: str) -> int:
    with engine.connect() as conn:
        return conn.scalar(select(func.count()).where(Case.invoice_id == invoice_id)) or 0


def test_gateway_uses_the_in_process_transport() -> None:
    client = gateway_app.state.case_api_client
    assert client is combined.case_api_client
    assert isinstance(client._transport, httpx.ASGITransport)


def test_signed_payload_creates_a_case(
    client: TestClient, seeded: Engine, temporal: FakeTemporal
) -> None:
    invoice_id = f"in_{uuid.uuid4().hex[:16]}"
    response = _send(client, _payment_failed(invoice_id))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "accepted"
    assert body["result"]["case_created"] is True
    assert _cases(seeded, invoice_id) == 1
    assert temporal.workflow_ids == [f"recovery-stripe-{invoice_id}"]


def test_same_event_twice_creates_one_case(
    client: TestClient, seeded: Engine, temporal: FakeTemporal
) -> None:
    invoice_id = f"in_{uuid.uuid4().hex[:16]}"
    payload = _payment_failed(invoice_id)
    assert _send(client, payload).json()["status"] == "accepted"
    assert _send(client, payload).json()["status"] == "duplicate"
    assert _cases(seeded, invoice_id) == 1

    # Even with the gateway's cache gone (a restart), the Case API's idempotency holds.
    gateway_app.state.seen_events.clear()
    assert _send(client, payload).json()["status"] == "accepted"
    assert _cases(seeded, invoice_id) == 1


def test_bad_signature_creates_nothing(
    client: TestClient, seeded: Engine, temporal: FakeTemporal
) -> None:
    invoice_id = f"in_{uuid.uuid4().hex[:16]}"
    raw = json.dumps(_payment_failed(invoice_id)).encode()
    response = client.post(
        "/gateway/webhooks/stripe",
        content=raw,
        headers={"Stripe-Signature": f"t={int(time.time())},v1={'0' * 64}"},
    )
    assert response.status_code == 400
    assert _cases(seeded, invoice_id) == 0


def test_docs_are_the_case_apis_and_the_gateways() -> None:
    # No `with`: the docs don't need the lifespan (or a database).
    client = TestClient(combined.app)
    spec = client.get("/openapi.json").json()
    assert "/v1/cases" in spec["paths"]  # the Case API's, not the empty combined app's
    assert client.get("/docs").status_code == 200
    gateway = client.get("/gateway/openapi.json").json()
    assert "/webhooks/{provider}" in gateway["paths"]
