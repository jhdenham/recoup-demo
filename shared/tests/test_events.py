import pytest
from pydantic import ValidationError

from recoup_shared.events import DomainEvent, DomainEventType

EVENT = {
    "event_id": "evt_demo_0001",
    "type": "payment_succeeded",
    "provider": "stripe",
    "occurred_at": "2026-12-02T12:00:00Z",
    "invoice_id": "in_1QXyZ2NwAnLy7ix",
    "provider_customer_id": "cus_Qx81NwAnLy7ix",
}


def test_parses_contract_event() -> None:
    event = DomainEvent.model_validate(EVENT)
    assert event.type is DomainEventType.payment_succeeded
    assert event.hard_decline is False


def test_requires_provider_customer_id() -> None:
    with pytest.raises(ValidationError):
        DomainEvent.model_validate({k: v for k, v in EVENT.items() if k != "provider_customer_id"})


def test_rejects_old_dotted_types() -> None:
    with pytest.raises(ValidationError):
        DomainEvent.model_validate({**EVENT, "type": "payment.succeeded"})
