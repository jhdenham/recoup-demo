from datetime import UTC, datetime

import pytest

from recoup_gateway.providers.stripe import StripeAdapter
from recoup_shared.events import DomainEventType

from .stripe_payloads import HERO_CUSTOMER, invoice, stripe_event

adapter = StripeAdapter()


def test_payment_failed_maps_invoice_fields() -> None:
    obj = invoice(attempt_count=2, metadata={"crm_account_id": "acct_9", "n": 3})
    payload = stripe_event("invoice.payment_failed", obj)
    event = adapter.normalize(payload)
    assert event is not None
    assert event.event_id == payload["id"]
    assert event.type == DomainEventType.payment_failed
    assert event.provider == "stripe"
    assert event.invoice_id == obj["id"]
    assert event.provider_customer_id == HERO_CUSTOMER
    assert event.amount_due == 1_200_000
    assert event.currency is not None and event.currency.root == "usd"
    assert event.attempt_count == 2
    assert event.metadata == {"crm_account_id": "acct_9"}  # non-string values dropped
    assert event.occurred_at == datetime.fromtimestamp(payload["created"], UTC)


@pytest.mark.parametrize("type_", ["invoice.payment_succeeded", "invoice.paid"])
def test_paid_invoices_map_to_payment_succeeded(type_: str) -> None:
    event = adapter.normalize(stripe_event(type_, invoice()))
    assert event is not None and event.type == DomainEventType.payment_succeeded
    assert event.attempt_count is None


def test_expanded_customer_object() -> None:
    event = adapter.normalize(
        stripe_event("invoice.payment_failed", invoice(customer={"id": HERO_CUSTOMER}))
    )
    assert event is not None and event.provider_customer_id == HERO_CUSTOMER


def _customer(pm: str | None, **metadata: str) -> dict:
    return {
        "id": HERO_CUSTOMER,
        "object": "customer",
        "invoice_settings": {"default_payment_method": pm},
        "metadata": metadata,
    }


def test_customer_updated_with_new_default_payment_method() -> None:
    payload = stripe_event(
        "customer.updated",
        _customer("pm_new", invoice_id="in_123"),
        previous_attributes={"invoice_settings": {"default_payment_method": "pm_old"}},
    )
    event = adapter.normalize(payload)
    assert event is not None
    assert event.type == DomainEventType.payment_method_updated
    assert event.provider_customer_id == HERO_CUSTOMER
    assert event.invoice_id == "in_123"


@pytest.mark.parametrize(
    "previous",
    [
        {"email": "old@example.com"},  # something else changed
        {"invoice_settings": {"default_payment_method": "pm_new"}},  # unchanged
    ],
)
def test_customer_updated_without_a_new_payment_method_is_ignored(previous: dict) -> None:
    payload = stripe_event(
        "customer.updated", _customer("pm_new", invoice_id="in_1"), previous_attributes=previous
    )
    assert adapter.normalize(payload) is None


def test_customer_updated_with_payment_method_removed_is_ignored() -> None:
    payload = stripe_event(
        "customer.updated",
        _customer(None, invoice_id="in_1"),
        previous_attributes={"invoice_settings": {"default_payment_method": "pm_old"}},
    )
    assert adapter.normalize(payload) is None


def test_customer_updated_without_an_invoice_is_skipped() -> None:
    # The event contract needs an invoice_id; a customer has none (follow-up task).
    payload = stripe_event(
        "customer.updated",
        _customer("pm_new"),
        previous_attributes={"invoice_settings": {"default_payment_method": None}},
    )
    assert adapter.normalize(payload) is None


def test_dispute_created() -> None:
    dispute = {
        "id": "dp_1",
        "object": "dispute",
        "amount": 50_000,
        "currency": "eur",
        "charge": "ch_1",
        "metadata": {"invoice_id": "in_9", "customer_id": HERO_CUSTOMER},
    }
    event = adapter.normalize(stripe_event("charge.dispute.created", dispute))
    assert event is not None
    assert event.type == DomainEventType.dispute_opened
    assert event.invoice_id == "in_9" and event.provider_customer_id == HERO_CUSTOMER
    assert event.amount_due == 50_000 and event.currency is not None
    assert event.currency.root == "eur"


def test_dispute_without_an_invoice_is_skipped() -> None:
    dispute = {"id": "dp_1", "object": "dispute", "amount": 1, "currency": "usd", "charge": "ch"}
    assert adapter.normalize(stripe_event("charge.dispute.created", dispute)) is None


@pytest.mark.parametrize("type_", ["invoice.created", "charge.succeeded", "customer.created"])
def test_unmapped_types_are_ignored(type_: str) -> None:
    assert adapter.normalize(stripe_event(type_, invoice())) is None


def test_payload_that_does_not_fit_the_contract_is_skipped() -> None:
    assert (
        adapter.normalize(stripe_event("invoice.payment_failed", invoice(currency="USD"))) is None
    )
