"""Domain events the gateway posts to the Case API (POST /v1/internal/events)."""

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel


class EventType(StrEnum):
    PAYMENT_FAILED = "payment.failed"
    PAYMENT_SUCCEEDED = "payment.succeeded"
    PAYMENT_METHOD_UPDATED = "payment_method.updated"
    DISPUTE_OPENED = "dispute.opened"


class DomainEvent(BaseModel):
    event_id: str  # provider event ID; used as the Idempotency-Key
    type: EventType
    provider: str  # e.g. "stripe"
    invoice_id: str | None = None
    customer_ref: str | None = None  # provider customer ID, resolved to a customer by the Case API
    occurred_at: datetime
    payload: dict = {}
