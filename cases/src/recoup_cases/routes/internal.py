"""Internal reads for the workflow (service tokens)."""

from datetime import datetime

from fastapi import APIRouter, Depends

from recoup_shared import api_models

from ..auth import CurrentUser, authorize, get_customer_or_404
from ..db import SessionDep
from ..snapshot import build_snapshot

router = APIRouter(dependencies=[Depends(authorize)])


@router.get("/v1/internal/customers/{customer_id}/snapshot")
def get_customer_snapshot(
    customer_id: str,
    user: CurrentUser,
    session: SessionDep,
    as_of: datetime | None = None,
) -> api_models.CustomerSnapshot:
    customer = get_customer_or_404(session, user, customer_id)
    return build_snapshot(session, customer, as_of)
