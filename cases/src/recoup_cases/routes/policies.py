"""Policy versions and evaluation (drafting and publishing are RECO-15)."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select

from recoup_shared import api_models

from ..auth import CurrentUser, authorize, get_customer_or_404
from ..db import TENANT_ID, SessionDep
from ..models import PolicyVersion
from ..policy import evaluate, get_policy
from ..serialize import policy_model, policy_summary

router = APIRouter(dependencies=[Depends(authorize)])


class EvaluateRequest(BaseModel):
    """`POST /v1/policies/evaluate` body (inline in the contract)."""

    customer_id: Annotated[str, Field(pattern="^cus_[0-9A-Z]{26}$")]
    policy_version: Annotated[str | None, Field(description="Defaults to the live version.")] = None
    kind: api_models.CaseKind | None = None
    amount_due: Annotated[int, Field(ge=0)]
    currency: Annotated[str, Field(pattern="^[a-z]{3}$")]


@router.get("/v1/policies")
def list_policies(session: SessionDep) -> dict[str, Any]:
    rows = session.scalars(
        select(PolicyVersion)
        .where(PolicyVersion.tenant_id == TENANT_ID)
        .order_by(PolicyVersion.created_at.desc(), PolicyVersion.version.desc())
    )
    return {"data": [policy_summary(r).model_dump(mode="json") for r in rows]}


@router.post("/v1/policies/evaluate")
def evaluate_policy(
    body: EvaluateRequest,
    user: CurrentUser,
    session: SessionDep,
) -> api_models.PolicyDecision:
    """Evaluate the pinned (or live) policy for a customer. A read: no audit row."""
    customer = get_customer_or_404(session, user, body.customer_id)
    policy = get_policy(session, body.policy_version)
    return evaluate(session, customer, body.amount_due, body.currency, policy)


@router.get("/v1/policies/{version}")
def get_policy_version(version: str, session: SessionDep) -> api_models.Policy:
    return policy_model(get_policy(session, version))
