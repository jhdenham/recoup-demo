"""`GET /v1/audit-events`: the audit log, newest first."""

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import and_, or_, select

from ..audit import audit_event_model
from ..auth import authorize
from ..db import TENANT_ID, SessionDep
from ..models import AuditEvent, Case
from ..pagination import DEFAULT_LIMIT, MAX_LIMIT, escape_like, paginate

router = APIRouter(dependencies=[Depends(authorize)])


@router.get("/v1/audit-events")
def list_audit_events(
    session: SessionDep,
    case_id: str | None = None,
    customer_id: str | None = None,
    actor_id: str | None = None,
    action: str | None = None,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> dict[str, Any]:
    stmt = select(AuditEvent).where(AuditEvent.tenant_id == TENANT_ID)
    if case_id is not None:
        stmt = stmt.where(AuditEvent.target_type == "case", AuditEvent.target_id == case_id)
    if customer_id is not None:
        customer_cases = select(Case.id).where(Case.customer_id == customer_id)
        stmt = stmt.where(
            or_(
                and_(AuditEvent.target_type == "customer", AuditEvent.target_id == customer_id),
                and_(AuditEvent.target_type == "case", AuditEvent.target_id.in_(customer_cases)),
            )
        )
    if actor_id is not None:
        stmt = stmt.where(AuditEvent.actor["id"].astext == actor_id)
    if action:
        # A prefix match, as in the mock: `case.action` finds every case action.
        stmt = stmt.where(AuditEvent.action.like(f"{escape_like(action)}%", escape="\\"))
    if from_ is not None:
        stmt = stmt.where(AuditEvent.at >= from_)
    if to is not None:
        stmt = stmt.where(AuditEvent.at < to)
    stmt = stmt.order_by(AuditEvent.at.desc(), AuditEvent.id.desc())
    return paginate(session, stmt, limit=limit, cursor=cursor, convert=audit_event_model)
