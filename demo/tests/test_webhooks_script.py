"""The demo script's webhooks pass the gateway's own verification and normalization."""

import json
import time

import pytest

import webhooks
from recoup_gateway.providers import SignatureError
from recoup_gateway.providers.stripe import StripeAdapter, verify_signature
from recoup_shared.events import DomainEventType

SECRET = "whsec_local_demo"


def _event(fixture: str) -> dict:
    return webhooks.build_event(
        fixture,
        invoice_id="in_1QdemoInvoice",
        customer_id=webhooks.HERO_CUSTOMER_ID,
        amount_due=1_200_000,
        now=int(time.time()),
    )


def test_signature_passes_the_gateway_verifier() -> None:
    raw = json.dumps(_event("invoice.payment_failed"), indent=2).encode()
    now = int(time.time())
    verify_signature(raw, webhooks.sign(raw, SECRET, now), SECRET, now=now)


def test_signature_is_over_the_exact_bytes() -> None:
    event = _event("invoice.payment_failed")
    raw = json.dumps(event, indent=2).encode()
    header = webhooks.sign(raw, SECRET, int(time.time()))
    with pytest.raises(SignatureError):
        verify_signature(json.dumps(event).encode(), header, SECRET)


@pytest.mark.parametrize(
    ("fixture", "expected"),
    [
        ("invoice.payment_failed", DomainEventType.payment_failed),
        ("invoice.payment_succeeded", DomainEventType.payment_succeeded),
    ],
)
def test_fixtures_normalize_to_the_story_invoice(fixture: str, expected: DomainEventType) -> None:
    event = _event(fixture)
    normalized = StripeAdapter().normalize(event)
    assert normalized is not None
    assert normalized.type == expected
    assert normalized.event_id == event["id"]
    assert normalized.invoice_id == "in_1QdemoInvoice"
    assert normalized.provider_customer_id == webhooks.HERO_CUSTOMER_ID
    assert normalized.amount_due == 1_200_000


def test_each_event_gets_a_fresh_id_and_timestamp() -> None:
    first, second = _event("invoice.payment_failed"), _event("invoice.payment_failed")
    assert first["id"] != second["id"] and first["id"].startswith("evt_")
    assert abs(first["created"] - time.time()) < 5
    assert first["livemode"] is False


class FakeGateway:
    """Stands in for httpx.post: records webhooks, answers like the gateway."""

    def __init__(self) -> None:
        self.events: list[dict] = []

    def __call__(self, url: str, *, content: bytes, headers: dict, timeout: float):  # type: ignore[no-untyped-def]
        event = json.loads(content)
        self.events.append(event)
        invoice_id = event["data"]["object"]["id"]
        return webhooks.httpx.Response(
            200,
            json={"status": "accepted", "result": {"case_id": f"cas_for_{invoice_id}"}},
            request=webhooks.httpx.Request("POST", url),
        )


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch, tmp_path) -> FakeGateway:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(webhooks, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", SECRET)
    monkeypatch.delenv("DEMO_INVOICE_ID", raising=False)
    fake = FakeGateway()
    monkeypatch.setattr(webhooks.httpx, "post", fake)
    return fake


def _invoice(event: dict) -> str:
    return event["data"]["object"]["id"]


def test_each_payment_failed_starts_a_new_story(gateway: FakeGateway) -> None:
    assert webhooks.main(["payment-failed"]) == 0
    assert webhooks.main(["payment-succeeded"]) == 0
    assert webhooks.main(["payment-failed"]) == 0
    first, succeeded, second = gateway.events
    assert _invoice(first) != _invoice(second)
    assert _invoice(first) != "in_1QXyZ2NwAnLy7ix"  # never the seeded Northwind case
    assert _invoice(succeeded) == _invoice(first)
    state = webhooks.load_state()
    assert state["invoice_id"] == _invoice(second)
    assert state["case_id"] == f"cas_for_{_invoice(second)}"


def test_replay_resends_the_last_event(gateway: FakeGateway) -> None:
    webhooks.main(["payment-failed"])
    webhooks.main(["replay"])
    assert gateway.events[0] == gateway.events[1]


def test_pinned_invoice(gateway: FakeGateway, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEMO_INVOICE_ID", "in_1QpinnedInvoice")
    webhooks.main(["payment-failed"])
    webhooks.main(["payment-failed"])
    assert {_invoice(e) for e in gateway.events} == {"in_1QpinnedInvoice"}


def test_payment_succeeded_needs_a_story(gateway: FakeGateway) -> None:
    assert webhooks.main(["payment-succeeded"]) == 1
    assert gateway.events == []


def test_print_curl_does_not_send(
    monkeypatch: pytest.MonkeyPatch, tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(webhooks, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", SECRET)

    def no_network(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise AssertionError("--print-curl must not send")

    monkeypatch.setattr(webhooks.httpx, "post", no_network)
    assert webhooks.main(["payment-failed", "--print-curl"]) == 0
    out = capsys.readouterr().out
    assert "curl -sS -X POST" in out and "Stripe-Signature: t=" in out


# ───────────────────────── Direct API ingest ─────────────────────────


def test_ingest_records_pass_the_case_api_checks() -> None:
    from datetime import UTC, datetime

    from recoup_cases.routes.ingest import fact_value
    from recoup_shared.api_models import IngestFact

    now = datetime.now(UTC)
    usage = webhooks.usage_fact(webhooks.HERO_CUSTOMER_ID, 48, now)
    ticket = webhooks.ticket_fact(webhooks.HERO_CUSTOMER_ID, now)
    for record in (usage, ticket):
        fact = IngestFact.model_validate(record)
        assert set(fact_value(fact.fact_type.value, record["value"])) == set(record["value"])
        assert record["match"]["external_id"] == webhooks.HERO_CUSTOMER_ID
    # A fresh source_ref every run, so every run adds a fact (and changes the snapshot).
    again = webhooks.usage_fact(webhooks.HERO_CUSTOMER_ID, 48, now)
    assert again["source_ref"] != usage["source_ref"]
    # Support facts carry category, date and link only.
    assert set(ticket["value"]) == {"open_billing_ticket", "category", "ticket_url", "opened_at"}
    # close-ticket posts the same shape with the ticket closed; the newest support fact wins.
    closed = webhooks.ticket_fact(webhooks.HERO_CUSTOMER_ID, now, is_open=False)
    assert IngestFact.model_validate(closed).fact_type.value == "support"
    assert closed["value"]["open_billing_ticket"] is False
