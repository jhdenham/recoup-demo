"""Reads of a customer's dated facts: the newest of each type, and the history in a window.

Facts are append-only, so "the customer's usage" at a time is always a question about
which facts had `as_of` at or before that time.
"""

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from .db import TENANT_ID
from .models import CustomerFact


def latest_facts(
    session: Session, customer_id: str, at: datetime | None = None
) -> list[CustomerFact]:
    """The newest fact of each type with `as_of` at or before `at` (default: now)."""
    at = at or datetime.now(UTC)
    stmt = (
        select(CustomerFact)
        .where(
            CustomerFact.tenant_id == TENANT_ID,
            CustomerFact.customer_id == customer_id,
            CustomerFact.as_of <= at,
        )
        .order_by(
            CustomerFact.fact_type,
            CustomerFact.as_of.desc(),
            CustomerFact.recorded_at.desc(),
            CustomerFact.id.desc(),
        )
        .ext(distinct_on(CustomerFact.fact_type))
    )
    return list(session.scalars(stmt))


def latest_fact(
    session: Session, customer_id: str, fact_type: str, at: datetime | None = None
) -> CustomerFact | None:
    return next(
        (f for f in latest_facts(session, customer_id, at) if f.fact_type == fact_type), None
    )


def facts_between(
    session: Session, customer_id: str, fact_type: str, after: datetime, at: datetime
) -> list[CustomerFact]:
    """Facts of one type with `after < as_of <= at`, oldest first."""
    return list(
        session.scalars(
            select(CustomerFact)
            .where(
                CustomerFact.tenant_id == TENANT_ID,
                CustomerFact.customer_id == customer_id,
                CustomerFact.fact_type == fact_type,
                CustomerFact.as_of > after,
                CustomerFact.as_of <= at,
            )
            .order_by(CustomerFact.as_of, CustomerFact.id)
        )
    )
