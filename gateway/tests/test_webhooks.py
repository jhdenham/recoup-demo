"""`POST /webhooks/{provider}` with the Case API faked by an httpx MockTransport."""

import json
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

import httpx
import pytest
from fastapi.testclient import TestClient

from recoup_gateway.main import app, get_settings
from recoup_shared.settings import Settings

from .stripe_payloads import SECRET, invoice, signed, stripe_event


@dataclass
class FakeCaseApi:
    requests: list[httpx.Request] = field(default_factory=list)
    respond: Callable[[httpx.Request], httpx.Response] = lambda _: httpx.Response(
        201, json={"case_id": "cas_1", "case_created": True}
    )

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.respond(request)


@pytest.fixture
def case_api() -> Iterator[FakeCaseApi]:
    fake = FakeCaseApi()
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(fake.handler), base_url="http://case-api"
    )
    app.state.case_api_client = client
    app.dependency_overrides[get_settings] = lambda: Settings(stripe_webhook_secret=SECRET)
    app.state.seen_events.clear()
    try:
        yield fake
    finally:
        app.state.case_api_client = None
        app.dependency_overrides.pop(get_settings, None)
        app.state.seen_events.clear()


@pytest.fixture
def client(case_api: FakeCaseApi) -> TestClient:
    return TestClient(app)


def _send(client: TestClient, payload: dict, **sign_kwargs) -> httpx.Response:  # type: ignore[no-untyped-def]
    raw, headers = signed(payload, **sign_kwargs)
    return client.post("/webhooks/stripe", content=raw, headers=headers)


def test_signed_payment_failed_is_posted_to_the_case_api(
    client: TestClient, case_api: FakeCaseApi
) -> None:
    obj = invoice()
    payload = stripe_event("invoice.payment_failed", obj)
    response = _send(client, payload)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "accepted"
    assert response.json()["result"]["case_id"] == "cas_1"

    [request] = case_api.requests
    assert request.method == "POST" and request.url.path == "/v1/internal/events"
    assert request.headers["Authorization"] == "Bearer dev-gateway"
    assert request.headers["Idempotency-Key"] == payload["id"]
    body = json.loads(request.content)
    assert body["event_id"] == payload["id"]
    assert body["type"] == "payment_failed" and body["provider"] == "stripe"
    assert body["invoice_id"] == obj["id"] and body["amount_due"] == 1_200_000


def test_bad_signature_is_rejected(client: TestClient, case_api: FakeCaseApi) -> None:
    response = _send(client, stripe_event("invoice.payment_failed", invoice()), secret="whsec_x")
    assert response.status_code == 400
    assert response.json()["code"] == "invalid_signature"
    assert case_api.requests == []


def test_stale_timestamp_is_rejected(client: TestClient, case_api: FakeCaseApi) -> None:
    payload = stripe_event("invoice.payment_failed", invoice())
    response = _send(client, payload, timestamp=int(time.time()) - 6 * 60)
    assert response.status_code == 400
    assert case_api.requests == []


def test_missing_signature_is_rejected(client: TestClient, case_api: FakeCaseApi) -> None:
    raw = json.dumps(stripe_event("invoice.payment_failed", invoice())).encode()
    response = client.post("/webhooks/stripe", content=raw)
    assert response.status_code == 400
    assert case_api.requests == []


def test_reserialized_body_fails_verification(client: TestClient, case_api: FakeCaseApi) -> None:
    payload = stripe_event("invoice.payment_failed", invoice())
    raw, headers = signed(payload)
    reformatted = json.dumps(payload, indent=2).encode()  # same JSON, different bytes
    response = client.post("/webhooks/stripe", content=reformatted, headers=headers)
    assert response.status_code == 400
    assert case_api.requests == []


def test_same_event_twice_posts_once(client: TestClient, case_api: FakeCaseApi) -> None:
    payload = stripe_event("invoice.payment_failed", invoice())
    assert _send(client, payload).json()["status"] == "accepted"
    second = _send(client, payload)
    assert second.status_code == 200
    assert second.json()["status"] == "duplicate"
    assert len(case_api.requests) == 1


def test_unmapped_type_returns_200_and_posts_nothing(
    client: TestClient, case_api: FakeCaseApi
) -> None:
    response = _send(client, stripe_event("invoice.created", invoice()))
    assert response.status_code == 200
    assert response.json()["status"] == "ignored"
    assert case_api.requests == []


def test_case_api_conflict_is_acknowledged(client: TestClient, case_api: FakeCaseApi) -> None:
    # e.g. payment_succeeded for an invoice with no case: retrying can't help.
    case_api.respond = lambda _: httpx.Response(409, json={"code": "no_case"})
    payload = stripe_event("invoice.paid", invoice())
    response = _send(client, payload)
    assert response.status_code == 200
    assert response.json()["status"] == "not_applicable"
    assert _send(client, payload).json()["status"] == "duplicate"
    assert len(case_api.requests) == 1


def test_case_api_error_returns_5xx_and_the_retry_is_processed(
    client: TestClient, case_api: FakeCaseApi
) -> None:
    case_api.respond = lambda _: httpx.Response(503, json={"code": "temporal_unavailable"})
    payload = stripe_event("invoice.payment_failed", invoice())
    response = _send(client, payload)
    assert response.status_code == 502
    assert response.json()["code"] == "case_api_error"

    case_api.respond = lambda _: httpx.Response(201, json={"case_id": "cas_1"})
    assert _send(client, payload).json()["status"] == "accepted"
    assert len(case_api.requests) == 2


def test_unreachable_case_api_returns_503(client: TestClient, case_api: FakeCaseApi) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    case_api.respond = refuse
    response = _send(client, stripe_event("invoice.payment_failed", invoice()))
    assert response.status_code == 503
    assert response.json()["code"] == "case_api_unavailable"


def test_unknown_provider_returns_404(client: TestClient, case_api: FakeCaseApi) -> None:
    response = client.post("/webhooks/paypal", content=b"{}")
    assert response.status_code == 404
    assert case_api.requests == []


def test_blank_secret_rejects_everything(client: TestClient, case_api: FakeCaseApi) -> None:
    app.dependency_overrides[get_settings] = lambda: Settings(stripe_webhook_secret="")
    raw, headers = signed(stripe_event("invoice.payment_failed", invoice()), secret="")
    response = client.post("/webhooks/stripe", content=raw, headers=headers)
    assert response.status_code == 500
    assert response.json()["code"] == "not_configured"
    assert case_api.requests == []
