"""Seed the case store with the demo's personas, customers, facts, live policy and cases.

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
from .audit import record_audit
from .case_flags import refresh_case_flags
from .db import TENANT_ID, create_schema, get_engine, session_factory
from .ids import new_id
from .models import (
    AuditEvent,
    Case,
    CaseTimelineEntry,
    Customer,
    CustomerFact,
    CustomerIdentity,
    MappingRule,
    PolicyVersion,
    UnmatchedRecord,
    User,
)
from .problems import new_request_id

FACT_VALUE_MODELS = {
    "payment": api_models.PaymentFactValue,
    "support": api_models.SupportFactValue,
    "usage_daily": api_models.UsageDailyFactValue,
    "account": api_models.AccountFactValue,
}


def _seed_users(session: Session) -> None:
    """Personas and other users. Existing rows are brought in line with `seed_data`, so a
    scope change there (e.g. a new one for a service) reaches an already-seeded database."""
    rows = [{**p, "persona": key} for key, p in data.PERSONAS.items()]
    rows += [{**u, "persona": None} for u in data.OTHER_USERS]
    for row in rows:
        api_models.Me.model_validate(row)
        user = session.get(User, row["id"])
        if user is None:
            session.add(User(tenant_id=TENANT_ID, **row))
        else:
            for field, value in row.items():
                setattr(user, field, value)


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


def _seed_customers(session: Session, now: datetime) -> dict[str, Customer]:
    """Customers, identities and facts. Returns the customers by seed key."""
    created = now.replace(microsecond=0) - timedelta(days=200)
    by_key: dict[str, Customer] = {}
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
        customer = session.get(Customer, customer_id)
        assert customer is not None
        by_key[c.key] = customer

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
            FACT_VALUE_MODELS[fact["fact_type"]].model_validate(fact["value"])
            session.add(
                CustomerFact(
                    id=new_id("fct", fact["as_of"]),
                    tenant_id=TENANT_ID,
                    customer_id=customer_id,
                    **fact,
                )
            )
    return by_key


def _seed_cases(session: Session, customers: dict[str, Customer], now: datetime) -> None:
    """The mock's sample cases and their timelines. Skips cases that already exist."""
    for s in data.CASES:
        exists = session.scalar(
            select(Case.id).where(
                Case.tenant_id == TENANT_ID,
                Case.provider == "stripe",
                Case.invoice_id == s.invoice,
            )
        )
        if exists:
            continue
        customer = customers[s.customer]
        opened = now - timedelta(days=s.age_days)
        next_step = (
            {
                "type": s.next.type,
                "at": (now + timedelta(hours=s.next.in_hours)).isoformat(),
                "description": s.next.description,
            }
            if s.next
            else None
        )
        row = {
            "id": new_id("cas", opened),
            "kind": s.kind,
            "provider": "stripe",
            "invoice_id": s.invoice,
            "amount_due": s.amount,
            "currency": "usd",
            "state": s.state,
            "mode": s.mode,
            "suspension_reason": s.reason,
            "access_stage": s.access,
            "resolution": s.resolution,
            "owner_id": customer.account_owner_id,
            "next_step": next_step,
            "attempt_count": s.attempts,
            "flags": list(s.flags),
            "policy_version": data.LIVE_POLICY_VERSION,
            "holdout": s.holdout,
            "workflow_id": f"recovery-stripe-{s.invoice}",
            "version": 3,
            "created_at": opened,
            "updated_at": opened + timedelta(hours=2),
            "resolved_at": opened + timedelta(days=3) if s.state == "resolved" else None,
        }
        api_models.Case.model_validate(
            {
                **row,
                "customer": {
                    "id": customer.id,
                    "display_name": customer.display_name,
                    "segment": customer.segment,
                    "status": customer.status,
                },
            }
        )
        case = Case(tenant_id=TENANT_ID, customer_id=customer.id, **row)
        session.add(case)
        session.flush()
        if s.state != "resolved":
            # Derived flags from the seeded facts, as a real case gets them; the seed's own
            # list keeps only what an event tells (hard_decline).
            refresh_case_flags(session, case, customer, record=False)
        for entry in data.timeline_for(s, opened, customer.account_owner_id, customer.segment):
            entry = {"id": new_id("tle", entry["at"]), "case_id": row["id"], **entry}
            api_models.TimelineEntry.model_validate(entry)
            session.add(CaseTimelineEntry(tenant_id=TENANT_ID, **entry))


def _seed_audit(session: Session) -> None:
    """An audit row for publishing the live policy, so the log starts with a real change."""
    policy = session.get(
        PolicyVersion, {"tenant_id": TENANT_ID, "version": data.LIVE_POLICY_VERSION}
    )
    if policy is None or policy.published_at is None:
        return
    exists = session.scalar(
        select(AuditEvent.id).where(
            AuditEvent.tenant_id == TENANT_ID,
            AuditEvent.action == "policy.publish",
            AuditEvent.target_id == policy.version,
        )
    )
    if exists:
        return
    admin = next(p for p in data.PERSONAS.values() if p["id"] == data.POLICY_PUBLISHED_BY)
    record_audit(
        session,
        actor=api_models.Actor(
            type=api_models.ActorType.user, id=admin["id"], display_name=admin["display_name"]
        ),
        client_id="ops-console",
        action="policy.publish",
        target_type="policy",
        target_id=policy.version,
        request_id=new_request_id(),
        before={"status": "draft"},
        after={"status": "live"},
        at=policy.published_at,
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


def _seed_unmatched(session: Session, now: datetime) -> None:
    """Open unmatched records, as in the mock. Skips any already there (by source and
    summary), and any whose seeded case is missing."""
    for rec in data.unmatched_records(now):
        exists = session.scalar(
            select(UnmatchedRecord.id).where(
                UnmatchedRecord.tenant_id == TENANT_ID,
                UnmatchedRecord.source == rec["source"],
                UnmatchedRecord.summary == rec["summary"],
            )
        )
        if exists:
            continue
        case_id = None
        if rec["case_invoice"]:
            case_id = session.scalar(
                select(Case.id).where(
                    Case.tenant_id == TENANT_ID,
                    Case.provider == "stripe",
                    Case.invoice_id == rec["case_invoice"],
                )
            )
            if case_id is None:
                continue
        session.add(
            UnmatchedRecord(
                id=new_id("unm", rec["created_at"]),
                tenant_id=TENANT_ID,
                source=api_models.Source(rec["source"]).value,
                record_kind=rec["record_kind"],
                candidate_keys=rec["candidate_keys"],
                summary=rec["summary"],
                payload=rec["payload"],
                case_id=case_id,
                status="open",
                created_at=rec["created_at"],
            )
        )


def seed(engine: Engine | None = None, now: datetime | None = None) -> dict[str, int]:
    """Create tables and load the seed data. Returns row counts per seeded table."""
    engine = engine or get_engine()
    now = now or datetime.now(UTC)
    create_schema(engine)
    with session_factory(engine).begin() as session:
        _seed_users(session)
        _seed_policy(session, now)
        customers = _seed_customers(session, now)
        _seed_mapping_rules(session)
        _seed_cases(session, customers, now)
        _seed_unmatched(session, now)
        _seed_audit(session)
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
                Case,
                CaseTimelineEntry,
                UnmatchedRecord,
                AuditEvent,
            )
        }


def main() -> None:
    counts = seed()
    print("Seeded the case store:")
    for table, count in counts.items():
        print(f"  {table:<22} {count}")


if __name__ == "__main__":
    main()
