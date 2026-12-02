"""The audit log: who did what to which target, and from which request.

Every action, state write, ingest commit and policy change calls `record_audit` inside the
same transaction as the change it records, so the log can't disagree with the data.
"""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from recoup_shared import api_models

from .auth import Principal
from .db import TENANT_ID
from .ids import new_id
from .models import AuditEvent


def record_audit(
    session: Session,
    *,
    actor: Principal | api_models.Actor,
    action: str,
    target_type: str,
    target_id: str,
    request_id: str,
    reason: str | None = None,
    outcome: str = "success",
    before: Any | None = None,
    after: Any | None = None,
    client_id: str | None = None,
    at: datetime | None = None,
) -> AuditEvent:
    """Add an `audit_events` row to the session (committed with the caller's transaction).

    `action` is dotted, e.g. `case.action.log_outcome`, `case.state.write`,
    `ingest.batch.commit`, `policy.publish`. `before`/`after` are JSON-able snapshots of
    what changed; they are returned as the contract's `changes`.
    """
    if isinstance(actor, Principal):
        client_id = client_id or actor.client_id
        actor = actor.actor()
    at = at or datetime.now(UTC)
    row = AuditEvent(
        id=new_id("aud", at),
        tenant_id=TENANT_ID,
        at=at,
        actor=actor.model_dump(mode="json", exclude_none=True),
        client_id=client_id,
        action=action,
        target_type=api_models.AuditEventTargetType(target_type).value,
        target_id=target_id,
        reason=reason,
        outcome=api_models.AuditEventOutcome(outcome).value,
        request_id=request_id,
        before=before,
        after=after,
    )
    session.add(row)
    return row


def audit_event_model(row: AuditEvent) -> api_models.AuditEvent:
    changes = {k: v for k, v in (("before", row.before), ("after", row.after)) if v is not None}
    return api_models.AuditEvent.model_validate(
        {
            "id": row.id,
            "at": row.at,
            "actor": row.actor,
            "client_id": row.client_id,
            "action": row.action,
            "target": {"type": row.target_type, "id": row.target_id},
            "reason": row.reason,
            "outcome": row.outcome,
            "request_id": row.request_id,
            "changes": changes or None,
        }
    )
