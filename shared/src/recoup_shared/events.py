"""Domain events the gateway posts to the Case API (POST /v1/internal/events).

The models are generated from openapi.yaml; see recoup_shared.api_models.
"""

from recoup_shared.api_models import DomainEvent, DomainEventType

__all__ = ["DomainEvent", "DomainEventType"]
