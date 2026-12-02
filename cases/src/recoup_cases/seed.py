"""Seed the case store with the demo's personas, customers, facts and live policy.

    uv run python -m recoup_cases.seed

Creates any missing tables first. Idempotent: rows are matched on their natural keys,
so running it again adds nothing. Data comes from `seed_data.py` (translated from
`console/mock/seed.ts`) and is validated against the contract models before insert.
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from recoup_shared import api_models

from . import seed_data as data
from .db import TENANT_ID, create_schema, get_engine, session_factory
from .ids import new_id
from .models import (
    Customer,
    CustomerFact,
    CustomerIdentity,
    MappingRule,
    PolicyVersion,
    User,
)


def _seed_users(session: Session) -> None:
    rows = [{**p, "persona": key} for key, p in data.PERSONAS.items()]
    rows += [{**u, "persona": None} for u in data.OTHER_USERS]
    for row in rows:
        api_models.Me.model_validate(row)
        if session.get(User, row["id"]) is None:
            session.add(User(tenant_id=TENANT_ID, **row))


def _seed_policy(session: Session, now: datetime) -> None:
    policy = api_models.Policy.model_validate(data.live_policy(now))
    key = {"tenant_id": TENANT_ID, "version": policy.version}
    if session.get(PolicyVersion, key) is not None:
        return
    dumped = policy.model_dump(mode="json", exclude_none=True)
    session.add(
        PolicyVersion(
            **key,
            status=policy.status.value,
            notes=policy.notes,
            default_segment=dumped["default_segment"],
            segments=dumped["segments"],
            created_by=policy.created_by,
            created_at=policy.created_at,
            published_by=data.POLICY_PUBLISHED_BY,
            published_at=policy.published_at,
        )
    )


def _find_by_identity(session: Session, source: str, id_type: str, external_id: str):
    return session.scalar(
        select(CustomerIdentity).where(
            CustomerIdentity.tenant_id == TENANT_ID,
            CustomerIdentity.source == source,
            CustomerIdentity.id_type == id_type,
            CustomerIdentity.external_id == external_id,
        )
    )


def _seed_customers(session: Session, now: datetime) -> None:
    created = now.replace(microsecond=0) - timedelta(days=200)
    for c in data.CUSTOMERS:
        stripe = _find_by_identity(session, "stripe", "customer", c.stripe)
        if stripe is not None:
            customer_id = stripe.customer_id
        else:
            customer_id = new_id("cus", created)
            session.add(
                Customer(
                    id=customer_id,
                    tenant_id=TENANT_ID,
                    display_name=c.name,
                    segment=api_models.Segment(c.segment).value,
                    account_owner_id=c.owner,
                    status=api_models.CustomerStatus(c.status).value,
                    created_at=created,
                    updated_at=now - timedelta(days=3),
                )
            )
            session.flush()

        for idn in data.identities_for(c):
            if _find_by_identity(session, idn["source"], idn["id_type"], idn["external_id"]):
                continue
            row = {"id": new_id("idn"), "customer_id": customer_id, **idn}
            api_models.Identity.model_validate(row)
            session.add(CustomerIdentity(tenant_id=TENANT_ID, **row))

        for fact in data.facts_for(c, now):
            exists = session.scalar(
                select(CustomerFact.id).where(
                    CustomerFact.tenant_id == TENANT_ID,
                    CustomerFact.source == fact["source"],
                    CustomerFact.source_ref == fact["source_ref"],
                )
            )
            if exists:
                continue
            model = (
                api_models.PaymentFactValue
                if fact["fact_type"] == "payment"
                else api_models.SupportFactValue
            )
            model.model_validate(fact["value"])
            session.add(
                CustomerFact(
                    id=new_id("fct", fact["as_of"]),
                    tenant_id=TENANT_ID,
                    customer_id=customer_id,
                    **fact,
                )
            )


def _seed_mapping_rules(session: Session) -> None:
    for rule in data.MAPPING_RULES:
        api_models.MappingRuleInput.model_validate(rule)
        exists = session.scalar(
            select(MappingRule.id).where(
                MappingRule.tenant_id == TENANT_ID,
                MappingRule.source == rule["source"],
                MappingRule.field_path == rule["field_path"],
            )
        )
        if not exists:
            session.add(MappingRule(id=new_id("mpr"), tenant_id=TENANT_ID, **rule))


def seed(engine: Engine | None = None, now: datetime | None = None) -> dict[str, int]:
    """Create tables and load the seed data. Returns row counts per seeded table."""
    engine = engine or get_engine()
    now = now or datetime.now(UTC)
    create_schema(engine)
    with session_factory(engine).begin() as session:
        _seed_users(session)
        _seed_policy(session, now)
        _seed_customers(session, now)
        _seed_mapping_rules(session)
    with session_factory(engine)() as session:
        return {
            model.__tablename__: session.scalar(select(func.count()).select_from(model)) or 0
            for model in (
                User,
                Customer,
                CustomerIdentity,
                CustomerFact,
                PolicyVersion,
                MappingRule,
            )
        }


def main() -> None:
    counts = seed()
    print("Seeded the case store:")
    for table, count in counts.items():
        print(f"  {table:<22} {count}")


if __name__ == "__main__":
    main()
