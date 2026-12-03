"""Internal endpoints for the workflow (service tokens): the snapshot read and state write-back."""

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select

from recoup_shared import api_models

from .. import idempotency
from ..audit import record_audit
from ..auth import CurrentUser, authorize, get_customer_or_404
from ..db import TENANT_ID, SessionDep
from ..models import Case, Customer
from ..problems import ProblemError, request_id_of
from ..serialize import case_model
from ..snapshot import build_snapshot
from ..timeline import append, workflow_actor
from .ingest import live_customer

router = APIRouter(dependencies=[Depends(authorize)])

# CaseStateWrite fields that map one-to-one onto case columns.
_STATE_FIELDS = (
    "state",
    "mode",
    "suspension_reason",
    "access_stage",
    "resolution",
    "owner_id",
    "next_step",
    "attempt_count",
    "amount_due",
)


@router.get("/v1/internal/customers/{customer_id}/snapshot")
def get_customer_snapshot(
    customer_id: str,
    user: CurrentUser,
    session: SessionDep,
    as_of: datetime | None = None,
    policy_version: str | None = None,
) -> api_models.CustomerSnapshot:
    """`policy_version` is the case's pinned version, whose thresholds derive the flags."""
    customer = get_customer_or_404(session, user, customer_id)
    # A customer merged away (a linked provisional one) answers with the survivor's data.
    customer = live_customer(session, customer) or customer
    return build_snapshot(session, customer, as_of, policy_version)


@router.put("/v1/internal/cases/{case_id}/state")
def write_case_state(
    case_id: str,
    body: api_models.CaseStateWrite,
    request: Request,
    user: CurrentUser,
    session: SessionDep,
) -> JSONResponse:
    """Apply the workflow's state, if the case is still at `expected_version`.

    Only fields present in the body change (an explicit `null` clears one). An activity
    retry reuses its Idempotency-Key, so a write that succeeded but whose response was lost
    replays instead of failing the version check.
    """
    claim = idempotency.begin(
        session,
        client_id=user.id,
        key=idempotency.key_from_header(request),
        method="PUT",
        path=request.url.path,
        fingerprint=idempotency.request_fingerprint(
            "PUT", request.url.path, body.model_dump(mode="json")
        ),
    )
    if isinstance(claim, JSONResponse):
        return claim

    case = session.scalar(
        select(Case).where(Case.tenant_id == TENANT_ID, Case.id == case_id).with_for_update()
    )
    if case is None:
        raise ProblemError(404, title="Case not found")
    if case.version != body.expected_version:
        raise ProblemError(
            409,
            "version_conflict",
            "Stale case version",
            f"The case is at version {case.version}; this write expected {body.expected_version}.",
        )

    dumped = body.model_dump(mode="json")
    before: dict[str, Any] = {}
    after: dict[str, Any] = {}
    for field in _STATE_FIELDS:
        if field not in body.model_fields_set:
            continue
        value = dumped[field]
        if getattr(case, field) != value:
            before[field], after[field] = getattr(case, field), value
            setattr(case, field, value)
    now = datetime.now(UTC)
    if case.state == "resolved" and case.resolved_at is None:
        case.resolved_at = now
    before["version"], after["version"] = case.version, case.version + 1
    case.version += 1
    case.updated_at = now

    actor = workflow_actor(case)
    append(
        session,
        case,
        [(item.type.value, item.summary, actor, item.data) for item in body.timeline],
        at=now,
    )
    record_audit(
        session,
        actor=user,
        action="case.state.write",
        target_type="case",
        target_id=case.id,
        request_id=request_id_of(request),
        before=before,
        after=after,
    )
    customer = session.get(Customer, case.customer_id)
    assert customer is not None
    result = case_model(case, customer).model_dump(mode="json")
    idempotency.finish(session, claim, 200, result)
    session.commit()
    return JSONResponse(result)
