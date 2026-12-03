"""The customer snapshot the workflow reads: who the customer is and the latest facts.

`build_snapshot` is the one place the snapshot is assembled. Task 8a (RECO-13) extends it
with per-type staleness (`stale`) and derived flags (`open_billing_ticket`,
`late_payments_12m`); until then `stale` is `false` and the flags are left out.
"""

import hashlib
import json
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from recoup_shared import api_models

from .db import TENANT_ID
from .models import Customer, CustomerFact, User
from .serialize import customer_model, fact_model, open_case_count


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


def snapshot_hash(customer: api_models.Customer, facts: list[api_models.Fact]) -> str:
    """A content hash of what the snapshot says, so a recommendation can cite exactly it.

    Covers the customer's identity, segment, owner and status and each fact's ID, date and
    value; not `as_of` or counts, so the same inputs always give the same hash.
    """
    content = {
        "customer": customer.model_dump(
            mode="json", include={"id", "segment", "account_owner_id", "status"}
        ),
        "facts": [
            f.model_dump(mode="json", include={"id", "fact_type", "as_of", "value"})
            for f in sorted(facts, key=lambda f: f.fact_type.value)
        ],
    }
    raw = json.dumps(content, sort_keys=True, separators=(",", ":")).encode()
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def build_snapshot(
    session: Session, customer: Customer, at: datetime | None = None
) -> api_models.CustomerSnapshot:
    at = at or datetime.now(UTC)
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    customer_out = customer_model(customer, open_case_count(session, customer.id))
    facts = [fact_model(f) for f in latest_facts(session, customer.id, at)]
    owner = session.get(User, customer.account_owner_id) if customer.account_owner_id else None
    return api_models.CustomerSnapshot(
        customer=customer_out,
        as_of=at,
        snapshot_hash=snapshot_hash(customer_out, facts),
        facts=facts,
        account_owner=(
            api_models.CustomerSnapshotAccountOwner(id=owner.id, display_name=owner.display_name)
            if owner is not None
            else None
        ),
        stale=False,
    )
