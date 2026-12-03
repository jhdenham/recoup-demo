"""Recommendations: the assessment's advisory suggestion for a case, and what a person did
with it.

The worker's `assess_case` activity stores one each time it assesses the case (when the case
opens, and when the customer's snapshot changes). The Case API checks the suggestion against
the case's pinned policy itself (`within_policy_limits`), so it never relies on the caller's
word. Nothing here acts on a recommendation: accepting one records the decision for the
accept/override metrics, and the person still takes the action.
"""

from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from recoup_shared import api_models

from .. import idempotency
from ..audit import record_audit
from ..auth import CurrentUser, authorize, get_case_or_404
from ..db import TENANT_ID, SessionDep
from ..ids import new_id
from ..models import Case, Customer, Recommendation
from ..policy import get_policy
from ..problems import ProblemError, request_id_of
from ..serialize import recommendation_model
from ..snapshot import segment_terms
from ..timeline import append, workflow_actor

router = APIRouter(dependencies=[Depends(authorize)])

RULES = "rules"


class DecisionRequest(BaseModel):
    decision: Literal["accepted", "overridden"]
    reason: str | None = Field(default=None, max_length=1000)


def describe(suggestion: api_models.Suggestion) -> str:
    """A short summary of a suggestion, e.g. "no extra grace, route to the account owner"."""
    parts = []
    if suggestion.mode is not None:
        parts.append(f"keep {suggestion.mode.value}")
    if suggestion.grace_days == 0:
        parts.append("no extra grace")
    elif suggestion.grace_days is not None:
        parts.append(f"{suggestion.grace_days} days' grace")
    if suggestion.offer_extension:
        parts.append("offer more time")
    if suggestion.route_to is not None:
        parts.append(f"route to {suggestion.route_to.value.replace('_', ' ')}")
    return ", ".join(parts) or "no change"


def within_limits(session: SessionDep, case: Case, suggestion: api_models.Suggestion) -> bool:
    """Does the suggestion stay within the case's pinned policy? Grace no longer than the
    segment's (a person can still extend it with an action, within that action's limits)."""
    customer = session.get(Customer, case.customer_id)
    assert customer is not None
    terms = segment_terms(get_policy(session, case.policy_version), customer)
    return suggestion.grace_days is None or suggestion.grace_days <= terms.grace_days


@router.post("/v1/internal/cases/{case_id}/recommendations")
def store_recommendation(
    case_id: str,
    body: api_models.RecommendationInput,
    request: Request,
    user: CurrentUser,
    session: SessionDep,
) -> JSONResponse:
    """Store an assessment. A retried activity reuses its Idempotency-Key and gets the
    first response back."""
    dumped = body.model_dump(mode="json")
    claim = idempotency.begin(
        session,
        client_id=user.id,
        key=idempotency.key_from_header(request),
        method="POST",
        path=request.url.path,
        fingerprint=idempotency.request_fingerprint("POST", request.url.path, dumped),
    )
    if isinstance(claim, JSONResponse):
        return claim

    case = session.get(Case, case_id)
    if case is None or case.tenant_id != TENANT_ID:
        raise ProblemError(404, title="Case not found")
    now = datetime.now(UTC)
    generated_by = body.model or RULES
    row = Recommendation(
        id=new_id("rec", now),
        tenant_id=TENANT_ID,
        case_id=case.id,
        snapshot_hash=body.snapshot_hash,
        facts_as_of=body.facts_as_of,
        generated_by=generated_by,
        suggestion=body.suggestion.model_dump(mode="json", exclude_none=True),
        reasons=body.reasons,
        policy_version=body.policy_version,
        within_policy_limits=within_limits(session, case, body.suggestion),
        created_at=now,
    )
    session.add(row)
    source = "rules" if generated_by == RULES else generated_by
    summary = f"Recommendation ({source}): {describe(body.suggestion)}"
    if not row.within_policy_limits:
        summary += " (outside policy limits)"
    append(
        session,
        case,
        [
            (
                "recommendation_added",
                summary,
                workflow_actor(case),
                {
                    "recommendation_id": row.id,
                    "snapshot_hash": row.snapshot_hash,
                    "generated_by": generated_by,
                    "within_policy_limits": row.within_policy_limits,
                },
            )
        ],
        at=now,
    )
    record_audit(
        session,
        actor=user,
        action="recommendation.create",
        target_type="recommendation",
        target_id=row.id,
        request_id=request_id_of(request),
        after={"case_id": case.id, "generated_by": generated_by, **dumped},
    )
    session.flush()
    out = recommendation_model(row).model_dump(mode="json")
    idempotency.finish(session, claim, 201, out)
    session.commit()
    return JSONResponse(out, status_code=201)


@router.get("/v1/cases/{case_id}/recommendations")
def list_case_recommendations(
    case_id: str, user: CurrentUser, session: SessionDep
) -> dict[str, list[api_models.Recommendation]]:
    """Newest first. Owner-scoped callers get 404 for cases they don't own."""
    case = get_case_or_404(session, user, case_id)
    rows = session.scalars(
        select(Recommendation)
        .where(Recommendation.tenant_id == TENANT_ID, Recommendation.case_id == case.id)
        .order_by(Recommendation.created_at.desc(), Recommendation.id.desc())
    )
    return {"data": [recommendation_model(r) for r in rows]}


@router.post("/v1/cases/{case_id}/recommendations/{recommendation_id}/decision")
def decide_recommendation(
    case_id: str,
    recommendation_id: str,
    body: DecisionRequest,
    request: Request,
    user: CurrentUser,
    session: SessionDep,
) -> JSONResponse:
    """Record a person's decision. Each recommendation is decided once (409 after that)."""
    claim = idempotency.begin(
        session,
        client_id=user.id,
        key=idempotency.key_from_header(request),
        method="POST",
        path=request.url.path,
        fingerprint=idempotency.request_fingerprint(
            "POST", request.url.path, body.model_dump(mode="json")
        ),
    )
    if isinstance(claim, JSONResponse):
        return claim

    case = get_case_or_404(session, user, case_id)
    row = session.scalar(
        select(Recommendation)
        .where(
            Recommendation.tenant_id == TENANT_ID,
            Recommendation.id == recommendation_id,
            Recommendation.case_id == case.id,
        )
        .with_for_update()
    )
    if row is None:
        raise ProblemError(404, title="Recommendation not found")
    if row.decision is not None:
        raise ProblemError(
            409,
            "already_decided",
            "Recommendation already decided",
            f"Recommendation {row.id} was already {row.decision}.",
        )

    now = datetime.now(UTC)
    before = {"decision": None, "decided_by": None, "decided_at": None}
    row.decision, row.decided_by, row.decided_at = body.decision, user.id, now
    actor = user.actor().model_dump(mode="json", exclude_none=True)
    note = f": {body.reason}" if body.reason else ""
    append(
        session,
        case,
        [
            (
                "recommendation_added",
                f"{user.display_name} {body.decision} the suggestion{note}",
                actor,
                {
                    "recommendation_id": row.id,
                    "decision": body.decision,
                    "reason": body.reason,
                },
            )
        ],
        at=now,
    )
    record_audit(
        session,
        actor=user,
        action=f"recommendation.{body.decision}",
        target_type="recommendation",
        target_id=row.id,
        request_id=request_id_of(request),
        reason=body.reason,
        before=before,
        after={"decision": body.decision, "decided_by": user.id, "decided_at": now.isoformat()},
    )
    session.flush()
    out = recommendation_model(row).model_dump(mode="json")
    idempotency.finish(session, claim, 200, out)
    session.commit()
    return JSONResponse(out)
