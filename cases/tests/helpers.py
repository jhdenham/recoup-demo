"""Builders shared by the write-path tests."""

import uuid
from datetime import UTC, datetime
from typing import Any

from recoup_cases import seed_data as data


def event_body(
    invoice_id: str | None = None,
    *,
    type_: str = "payment_failed",
    customer: str = data.HERO_STRIPE_CUSTOMER_ID,
    event_id: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    return {
        "event_id": event_id or f"evt_{uuid.uuid4().hex[:20]}",
        "type": type_,
        "provider": "stripe",
        "occurred_at": datetime.now(UTC).isoformat(),
        "invoice_id": invoice_id or f"in_{uuid.uuid4().hex[:16]}",
        "provider_customer_id": customer,
        "amount_due": 1_200_000,
        "currency": "usd",
        "decline_code": "insufficient_funds",
        **extra,
    }


def key() -> dict[str, str]:
    return {"Idempotency-Key": f"key-{uuid.uuid4().hex}"}


def auth(persona: str, **headers: str) -> dict[str, str]:
    return {"Authorization": f"Bearer dev-{persona}", **headers}
