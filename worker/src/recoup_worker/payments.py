"""The payment provider behind managed-mode charge attempts.

A small interface so Stripe can replace the fake later. The fake never calls a provider:
it logs and declines, so in the demo a case recovers only through a `payment_succeeded`
event (for example, a Stripe test webhook sent through the gateway).
"""

import logging
from dataclasses import dataclass
from typing import Literal, Protocol

log = logging.getLogger(__name__)

ChargeStatus = Literal["succeeded", "declined"]
InvoiceStatus = Literal["open", "paid", "void", "uncollectible"]


@dataclass(frozen=True)
class ChargeResult:
    status: ChargeStatus
    decline_code: str | None = None


class PaymentProvider(Protocol):
    async def charge(self, invoice_id: str, amount: int, currency: str) -> ChargeResult: ...

    async def get_invoice_status(self, invoice_id: str) -> InvoiceStatus: ...


class FakePaymentProvider:
    """Declines every charge and reports every invoice as open. No network calls."""

    async def charge(self, invoice_id: str, amount: int, currency: str) -> ChargeResult:
        log.info("Fake charge of %s %s on invoice %s: declined", amount, currency, invoice_id)
        return ChargeResult(status="declined", decline_code="requires_payment_method")

    async def get_invoice_status(self, invoice_id: str) -> InvoiceStatus:
        log.info("Fake invoice status for %s: open", invoice_id)
        return "open"
