"""`Idempotency-Key` handling for writes: a retry returns the first response, never a second effect.

A write handler calls `begin()` first. It inserts the key's row in the request's own
transaction, so:

- a concurrent request with the same key blocks on that row until the first commits, then
  finds the stored response and replays it;
- if the first request fails and rolls back, the row disappears with it and a retry runs
  from scratch (so a 503 from Temporal is never "remembered");
- the same key with a different request is a 409, not a silent replay.

After the work succeeds the handler calls `finish()` with the response, in the same
transaction, and commits. Keys are scoped to the caller and kept for 24 hours.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from .db import TENANT_ID
from .models import IdempotencyKey
from .problems import ProblemError

HEADER = "Idempotency-Key"
REPLAYED_HEADER = "Idempotent-Replayed"
TTL = timedelta(hours=24)
MIN_LENGTH, MAX_LENGTH = 8, 255


@dataclass(frozen=True)
class Claim:
    client_id: str
    key: str


def key_from_header(request: Request) -> str:
    key = request.headers.get(HEADER, "")
    if not MIN_LENGTH <= len(key) <= MAX_LENGTH:
        raise ProblemError(
            400,
            "idempotency_key_missing",
            "Idempotency-Key header required",
            f"Every POST, PUT and PATCH needs an Idempotency-Key of {MIN_LENGTH} to "
            f"{MAX_LENGTH} characters.",
        )
    return key


def request_fingerprint(method: str, path: str, body: Any) -> str:
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(f"{method} {path} {canonical}".encode()).hexdigest()


def _replay(row: IdempotencyKey) -> JSONResponse:
    status = row.response_status or 200
    return JSONResponse(
        row.response_body,
        status_code=status,
        media_type="application/problem+json" if status >= 400 else "application/json",
        headers={REPLAYED_HEADER: "true"},
    )


def begin(
    session: Session, *, client_id: str, key: str, method: str, path: str, fingerprint: str
) -> Claim | JSONResponse:
    """Claim the key for this request, or return the stored response to replay."""
    now = datetime.now(UTC)
    values = {
        "tenant_id": TENANT_ID,
        "client_id": client_id,
        "key": key,
        "method": method,
        "path": path,
        "request_hash": fingerprint,
        "created_at": now,
        "expires_at": now + TTL,
    }
    # RETURNING (not rowcount, which the ORM insert path doesn't report) says if we won.
    inserted = session.execute(
        insert(IdempotencyKey)
        .values(**values)
        .on_conflict_do_nothing()
        .returning(IdempotencyKey.key)
    ).first()
    if inserted is not None:
        return Claim(client_id, key)

    row = session.get(
        IdempotencyKey,
        {"tenant_id": TENANT_ID, "client_id": client_id, "key": key},
        with_for_update=True,
        populate_existing=True,
    )
    assert row is not None  # the conflicting row is committed: the insert waited for it
    if row.expires_at <= now:  # an old key may be reused
        for field, value in values.items():
            setattr(row, field, value)
        row.response_status, row.response_body = None, None
        return Claim(client_id, key)
    if (row.method, row.path, row.request_hash) != (method, path, fingerprint):
        raise ProblemError(
            409,
            "idempotency_key_reused",
            "Idempotency key reused",
            "This key was already used for a different request.",
        )
    if row.response_status is None:
        raise ProblemError(
            409, "idempotency_in_progress", "Request in progress", "Retry in a moment."
        )
    return _replay(row)


def finish(session: Session, claim: Claim, status: int, body: Any) -> None:
    """Store the response for `claim` (committed with the rest of the request's work)."""
    row = session.get(
        IdempotencyKey, {"tenant_id": TENANT_ID, "client_id": claim.client_id, "key": claim.key}
    )
    assert row is not None
    row.response_status = status
    row.response_body = body
