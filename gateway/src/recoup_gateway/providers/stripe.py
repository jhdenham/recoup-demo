"""Stripe webhooks: signature verification and mapping to domain events.

Verification follows Stripe's scheme: the `Stripe-Signature` header carries `t=<unix>` and
one or more `v1=<hex>` signatures, each an HMAC-SHA256 of `"<t>.<raw body>"` with the
endpoint's signing secret. See https://docs.stripe.com/webhooks#verify-manually.
"""

import hashlib
import hmac
import json
import logging
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from recoup_shared.events import DomainEvent, DomainEventType
from recoup_shared.settings import Settings

from . import NotConfigured, SignatureError

log = logging.getLogger(__name__)

SIGNATURE_HEADER = "stripe-signature"
# Stripe's default tolerance: a signature older than this fails.
TOLERANCE_SECONDS = 300

# Invoice events map straight across; the other mapped types need a closer look.
_INVOICE_EVENTS = {
    "invoice.payment_failed": DomainEventType.payment_failed,
    "invoice.payment_succeeded": DomainEventType.payment_succeeded,
    "invoice.paid": DomainEventType.payment_succeeded,
}


def sign(raw: bytes, secret: str, timestamp: int) -> str:
    """A `Stripe-Signature` header value for `raw` (for tests and demo tooling)."""
    digest = hmac.new(secret.encode(), f"{timestamp}.".encode() + raw, hashlib.sha256)
    return f"t={timestamp},v1={digest.hexdigest()}"


def verify_signature(
    raw: bytes,
    header: str | None,
    secret: str,
    *,
    now: float | None = None,
    tolerance: int = TOLERANCE_SECONDS,
) -> None:
    """Raise SignatureError unless `header` is a valid, fresh Stripe signature of `raw`."""
    if not header:
        raise SignatureError("Missing Stripe-Signature header")
    timestamp: int | None = None
    signatures: list[str] = []
    for part in header.split(","):
        key, sep, value = part.strip().partition("=")
        if not sep:
            continue
        if key == "t":
            try:
                timestamp = int(value)
            except ValueError as exc:
                raise SignatureError("Malformed timestamp in Stripe-Signature") from exc
        elif key == "v1":
            signatures.append(value)
    if timestamp is None or not signatures:
        raise SignatureError("Stripe-Signature needs a timestamp and a v1 signature")

    expected = hmac.new(secret.encode(), f"{timestamp}.".encode() + raw, hashlib.sha256).hexdigest()
    # Check every v1 (Stripe sends several while a secret is being rolled).
    if not any(hmac.compare_digest(expected, sig) for sig in signatures):
        raise SignatureError("No v1 signature matches the payload")
    # As Stripe's libraries do: reject old signatures (replays), not ones slightly ahead.
    if timestamp < (time.time() if now is None else now) - tolerance:
        raise SignatureError("Stripe-Signature timestamp is too old")


def _id(value: Any) -> str | None:
    """An object ID, whether Stripe sent it as a string or as an expanded object."""
    if isinstance(value, str) and value:
        return value
    if isinstance(value, dict) and isinstance(value.get("id"), str):
        return value["id"]
    return None


def _metadata(obj: dict[str, Any]) -> dict[str, str]:
    metadata = obj.get("metadata")
    if not isinstance(metadata, dict):
        return {}
    return {k: v for k, v in metadata.items() if isinstance(k, str) and isinstance(v, str)}


def _default_payment_method_changed(obj: dict[str, Any], previous: dict[str, Any]) -> bool:
    before = previous.get("invoice_settings")
    if not isinstance(before, dict) or "default_payment_method" not in before:
        return False
    settings = obj.get("invoice_settings") or {}
    after = _id(settings.get("default_payment_method"))
    return after is not None and after != _id(before["default_payment_method"])


class StripeAdapter:
    name = "stripe"

    def verify(self, raw: bytes, headers: Mapping[str, str], settings: Settings) -> dict[str, Any]:
        if not settings.stripe_webhook_secret:
            raise NotConfigured("STRIPE_WEBHOOK_SECRET is not set")
        verify_signature(raw, headers.get(SIGNATURE_HEADER), settings.stripe_webhook_secret)
        try:
            payload = json.loads(raw)
        except ValueError as exc:
            raise SignatureError("The signed body isn't JSON") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("id"), str):
            raise SignatureError("The signed body isn't a Stripe event")
        return payload

    def event_id(self, payload: dict[str, Any]) -> str:
        return payload["id"]

    def normalize(self, payload: dict[str, Any]) -> DomainEvent | None:
        stripe_type = payload.get("type")
        data = payload.get("data") or {}
        obj = data.get("object") or {}
        if not isinstance(obj, dict):
            return None
        metadata = _metadata(obj)

        if stripe_type in _INVOICE_EVENTS:
            type_ = _INVOICE_EVENTS[stripe_type]
            invoice_id = _id(obj.get("id"))
            customer_id = _id(obj.get("customer"))
            amount = obj.get("amount_due")
        elif stripe_type == "customer.updated":
            if not _default_payment_method_changed(obj, data.get("previous_attributes") or {}):
                return None
            type_ = DomainEventType.payment_method_updated
            # A customer has no invoice; the event contract needs one (see RECO follow-up).
            invoice_id = metadata.get("invoice_id")
            customer_id = _id(obj.get("id"))
            amount = None
        elif stripe_type == "charge.dispute.created":
            type_ = DomainEventType.dispute_opened
            invoice_id = _id(obj.get("invoice")) or metadata.get("invoice_id")
            customer_id = _id(obj.get("customer")) or metadata.get("customer_id")
            amount = obj.get("amount")
        else:
            return None

        if not invoice_id or not customer_id:
            log.info(
                "Skipping Stripe %s %s: no invoice or customer to attach it to",
                stripe_type,
                payload.get("id"),
            )
            return None

        created = payload.get("created")
        occurred_at = (
            datetime.fromtimestamp(created, UTC)
            if isinstance(created, int | float)
            else datetime.now(UTC)
        )
        fields: dict[str, Any] = {
            "event_id": payload["id"],
            "type": type_,
            "provider": self.name,
            "occurred_at": occurred_at,
            "invoice_id": invoice_id,
            "provider_customer_id": customer_id,
            "amount_due": amount if isinstance(amount, int) else None,
            "currency": obj.get("currency") if isinstance(obj.get("currency"), str) else None,
            "metadata": metadata or None,
        }
        if type_ == DomainEventType.payment_failed and isinstance(obj.get("attempt_count"), int):
            fields["attempt_count"] = obj["attempt_count"]
        try:
            return DomainEvent.model_validate(fields)
        except ValidationError:
            log.warning("Skipping Stripe %s %s: doesn't fit DomainEvent", stripe_type, fields)
            return None
