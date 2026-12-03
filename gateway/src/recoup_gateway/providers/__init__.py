"""Provider adapters: each one verifies and normalizes one provider's webhooks.

The route, deduplication and the Case API call are provider-neutral; adding a source means
adding an adapter here and registering it in `ADAPTERS`.
"""

from collections.abc import Mapping
from typing import Any, Protocol

from recoup_shared.events import DomainEvent
from recoup_shared.settings import Settings


class SignatureError(Exception):
    """The request isn't signed by the provider (bad, missing or stale signature)."""


class NotConfigured(Exception):
    """The adapter can't verify requests because its secret isn't set."""


class ProviderAdapter(Protocol):
    name: str

    def verify(self, raw: bytes, headers: Mapping[str, str], settings: Settings) -> dict[str, Any]:
        """Check the signature over the raw body and return the parsed payload."""
        ...

    def event_id(self, payload: dict[str, Any]) -> str:
        """The provider's event ID, used for deduplication."""
        ...

    def normalize(self, payload: dict[str, Any]) -> DomainEvent | None:
        """The domain event for this payload, or None if Recoup doesn't use it."""
        ...


def _registry() -> dict[str, ProviderAdapter]:
    from .stripe import StripeAdapter

    return {adapter.name: adapter for adapter in (StripeAdapter(),)}


ADAPTERS: dict[str, ProviderAdapter] = _registry()

__all__ = ["ADAPTERS", "NotConfigured", "ProviderAdapter", "SignatureError"]
