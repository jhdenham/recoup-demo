"""Customer reads: list, detail (identities, latest facts, open cases) and fact history.

`PATCH /v1/customers/{id}` and `merge` are not built here: the stub router still answers them.
"""

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import exists, func, or_, select

from recoup_shared import api_models

from ..auth import CurrentUser, authorize, get_customer_or_404, visible_cases, visible_customers
from ..db import TENANT_ID, SessionDep
from ..models import Case, Customer, CustomerFact, CustomerIdentity
from ..pagination import DEFAULT_LIMIT, MAX_LIMIT, escape_like, paginate
from ..serialize import case_model, customer_model, fact_model, identity_model, open_case_count
from ..snapshot import latest_facts

router = APIRouter(dependencies=[Depends(authorize)])

Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT)]


@router.get("/v1/customers")
def list_customers(
    user: CurrentUser,
    session: SessionDep,
    q: Annotated[str | None, Query(max_length=200)] = None,
    segment: api_models.Segment | None = None,
    account_owner_id: str | None = None,
    status: api_models.CustomerStatus | None = None,
    limit: Limit = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> dict[str, Any]:
    open_cases = (
        select(func.count())
        .select_from(Case)
        .where(
            Case.tenant_id == TENANT_ID,
            Case.customer_id == Customer.id,
            Case.state != "resolved",
        )
        .correlate(Customer)
        .scalar_subquery()
    )
    stmt = select(Customer, open_cases).where(Customer.tenant_id == TENANT_ID)
    stmt = visible_customers(stmt, user)
    # Merged customers are only listed when asked for; they live on as `merged_into_id` links.
    stmt = (
        stmt.where(Customer.status == status)
        if status
        else stmt.where(Customer.status != api_models.CustomerStatus.merged)
    )
    if segment is not None:
        stmt = stmt.where(Customer.segment == segment)
    if account_owner_id is not None:
        stmt = stmt.where(Customer.account_owner_id == account_owner_id)
    if q:
        pattern = f"%{escape_like(q)}%"
        stmt = stmt.where(
            or_(
                Customer.display_name.ilike(pattern, escape="\\"),
                exists().where(
                    CustomerIdentity.customer_id == Customer.id,
                    CustomerIdentity.external_id.ilike(pattern, escape="\\"),
                ),
            )
        )
    stmt = stmt.order_by(Customer.display_name.asc(), Customer.id.asc())
    return paginate(
        session, stmt, limit=limit, cursor=cursor, convert=lambda row: customer_model(*row)
    )


@router.get("/v1/customers/{customer_id}")
def get_customer(
    customer_id: str, user: CurrentUser, session: SessionDep
) -> api_models.CustomerDetail:
    customer = get_customer_or_404(session, user, customer_id)
    identities = session.scalars(
        select(CustomerIdentity)
        .where(CustomerIdentity.customer_id == customer.id)
        .order_by(CustomerIdentity.created_at, CustomerIdentity.id)
    )
    # Only cases the caller may open, so a reassigned case never shows up as a dead link.
    cases = session.scalars(
        visible_cases(
            select(Case).where(
                Case.tenant_id == TENANT_ID,
                Case.customer_id == customer.id,
                Case.state != "resolved",
            ),
            user,
        ).order_by(Case.created_at.desc(), Case.id.desc())
    )
    return api_models.CustomerDetail.model_validate(
        {
            **customer_model(customer, open_case_count(session, customer.id)).model_dump(),
            "identities": [identity_model(i) for i in identities],
            "latest_facts": [fact_model(f) for f in latest_facts(session, customer.id)],
            "open_cases": [case_model(c, customer) for c in cases],
        }
    )


@router.get("/v1/customers/{customer_id}/facts")
def list_customer_facts(
    customer_id: str,
    user: CurrentUser,
    session: SessionDep,
    fact_type: api_models.FactType | None = None,
    as_of: datetime | None = None,
    limit: Limit = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> dict[str, Any]:
    customer = get_customer_or_404(session, user, customer_id)
    stmt = select(CustomerFact).where(
        CustomerFact.tenant_id == TENANT_ID, CustomerFact.customer_id == customer.id
    )
    if fact_type is not None:
        stmt = stmt.where(CustomerFact.fact_type == fact_type)
    if as_of is not None:
        if as_of.tzinfo is None:
            as_of = as_of.replace(tzinfo=UTC)
        stmt = stmt.where(CustomerFact.as_of <= as_of)
    stmt = stmt.order_by(
        CustomerFact.as_of.desc(), CustomerFact.recorded_at.desc(), CustomerFact.id.desc()
    )
    return paginate(session, stmt, limit=limit, cursor=cursor, convert=fact_model)
