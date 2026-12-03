"""Stripe-shaped webhook payloads and signing for the gateway tests."""

import json
import time
import uuid
from typing import Any

from recoup_gateway.providers.stripe import sign

SECRET = "whsec_test_gateway"
HERO_CUSTOMER = "cus_Qx81NwAnLy7ix"


def stripe_event(type_: str, obj: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {
        "id": f"evt_{uuid.uuid4().hex[:24]}",
        "object": "event",
        "api_version": "2024-06-20",
        "created": int(time.time()),
        "livemode": False,
        "type": type_,
        "data": {"object": obj, **extra},
    }


def invoice(**overrides: Any) -> dict[str, Any]:
    return {
        "id": f"in_{uuid.uuid4().hex[:16]}",
        "object": "invoice",
        "customer": HERO_CUSTOMER,
        "amount_due": 1_200_000,
        "currency": "usd",
        "attempt_count": 1,
        "metadata": {},
        **overrides,
    }


def signed(
    payload: dict[str, Any], secret: str = SECRET, timestamp: int | None = None
) -> tuple[bytes, dict[str, str]]:
    raw = json.dumps(payload).encode()
    header = sign(raw, secret, int(time.time()) if timestamp is None else timestamp)
    return raw, {"Stripe-Signature": header, "Content-Type": "application/json"}
