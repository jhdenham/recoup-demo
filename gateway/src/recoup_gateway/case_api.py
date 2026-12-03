"""The gateway's one call to the Case API: `POST /v1/internal/events`."""

import logging
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import httpx

from recoup_shared.events import DomainEvent

log = logging.getLogger(__name__)

EVENTS_PATH = "/v1/internal/events"


class Outcome(StrEnum):
    accepted = "accepted"  # 2xx: the event was applied (or replayed)
    not_applicable = "not_applicable"  # 409: e.g. no case for this invoice; a retry won't help
    failed = "failed"  # any other error status
    unreachable = "unreachable"  # no response at all


@dataclass
class PostResult:
    outcome: Outcome
    status_code: int | None = None
    body: Any = None


async def post_event(client: httpx.AsyncClient, event: DomainEvent, token: str) -> PostResult:
    try:
        response = await client.post(
            EVENTS_PATH,
            json=event.model_dump(mode="json", exclude_none=True),
            headers={"Authorization": f"Bearer {token}", "Idempotency-Key": event.event_id},
        )
    except httpx.HTTPError as exc:
        log.warning("Case API unreachable for %s: %s", event.event_id, exc)
        return PostResult(Outcome.unreachable)

    try:
        body = response.json()
    except ValueError:
        body = response.text
    if response.is_success:
        return PostResult(Outcome.accepted, response.status_code, body)
    if response.status_code == 409:
        log.info("Case API declined %s: %s", event.event_id, body)
        return PostResult(Outcome.not_applicable, response.status_code, body)
    log.warning("Case API failed %s (%s): %s", event.event_id, response.status_code, body)
    return PostResult(Outcome.failed, response.status_code, body)
