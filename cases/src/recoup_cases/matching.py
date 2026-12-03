"""Customer resolution: which customer a record from a source belongs to.

One resolver for every source (payment events now, CSV rows and Direct API records later),
so "data from several sources matched to one customer" happens in one place, and every
match says how it was made:

1. **identity**: an exact `customer_identities` match on (source, id_type, external_id);
2. **mapping_rule**: an active mapping rule for the source, in priority order, points at a
   field of the record (e.g. Stripe `metadata.crm_account_id`) that matches another
   identity (the CRM account). The record's own ID is then linked to that customer
   (`linked_by: rule`), so the next record from it matches by identity;
3. **provisional**: nothing matched. A provisional customer is created with the record's
   ID linked to it, plus an unmatched record a person can resolve (link or ignore).
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from recoup_shared import api_models

from .db import TENANT_ID
from .ids import new_id
from .models import Customer, CustomerIdentity, MappingRule, UnmatchedRecord
from .policy import get_policy


@dataclass(frozen=True)
class SourceRecord:
    """What the resolver needs from a record: where it came from and the keys it carries."""

    source: str  # Source enum value, e.g. "stripe"
    id_type: str  # IdType of `external_id`, e.g. "customer"
    external_id: str
    fields: dict[str, Any]  # the record, for mapping-rule field paths
    record_kind: str  # UnmatchedRecord.record_kind: event | customer | identity | fact
    summary: str
    display_hint: str | None = None  # e.g. an email domain, for a provisional customer's name


@dataclass(frozen=True)
class Match:
    customer: Customer
    matched_by: api_models.EventResultMatchedBy
    unmatched: UnmatchedRecord | None = None


def field_at(record: dict[str, Any], path: str) -> str | None:
    """The value at a dotted path (`metadata.crm_account_id`), if it's a non-empty scalar."""
    node: Any = record
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    if node is None or isinstance(node, dict | list):
        return None
    return str(node) or None


def find_identity(session: Session, source: str, id_type: str, external_id: str):  # type: ignore[no-untyped-def]
    return session.scalar(
        select(CustomerIdentity).where(
            CustomerIdentity.tenant_id == TENANT_ID,
            CustomerIdentity.source == source,
            CustomerIdentity.id_type == id_type,
            CustomerIdentity.external_id == external_id,
        )
    )


def _link(session: Session, record: SourceRecord, customer_id: str, linked_by: str) -> None:
    session.add(
        CustomerIdentity(
            id=new_id("idn"),
            tenant_id=TENANT_ID,
            customer_id=customer_id,
            source=record.source,
            id_type=record.id_type,
            external_id=record.external_id,
            linked_by=linked_by,
        )
    )


def _by_mapping_rule(session: Session, record: SourceRecord) -> Customer | None:
    rules = session.scalars(
        select(MappingRule)
        .where(
            MappingRule.tenant_id == TENANT_ID,
            MappingRule.source == record.source,
            MappingRule.active.is_(True),
        )
        .order_by(MappingRule.priority, MappingRule.id)
    )
    for rule in rules:
        value = field_at(record.fields, rule.field_path)
        if value is None:
            continue
        identity = session.scalar(
            select(CustomerIdentity)
            .where(
                CustomerIdentity.tenant_id == TENANT_ID,
                CustomerIdentity.id_type == rule.id_type,
                CustomerIdentity.external_id == value,
                CustomerIdentity.source != record.source,
            )
            .order_by(CustomerIdentity.id)
            .limit(1)
        )
        if identity is not None:
            return session.get(Customer, identity.customer_id)
    return None


def _provisional(session: Session, record: SourceRecord) -> tuple[Customer, UnmatchedRecord]:
    now = datetime.now(UTC)
    customer = Customer(
        id=new_id("cus"),
        tenant_id=TENANT_ID,
        display_name=f"{record.display_hint or record.external_id} (provisional)",
        # The live policy's cautious default segment until someone links the customer.
        segment=get_policy(session).default_segment,
        account_owner_id=None,
        status="provisional",
        created_at=now,
        updated_at=now,
    )
    session.add(customer)
    session.flush()
    _link(session, record, customer.id, "rule")
    candidate_keys = {f"{record.source}_{record.id_type}_id": record.external_id}
    if record.display_hint:
        candidate_keys["email_domain"] = record.display_hint
    unmatched = UnmatchedRecord(
        id=new_id("unm"),
        tenant_id=TENANT_ID,
        source=record.source,
        record_kind=record.record_kind,
        candidate_keys=candidate_keys,
        summary=record.summary,
        payload=record.fields,  # kept so linking can replay it
        status="open",
        created_at=now,
    )
    session.add(unmatched)
    return customer, unmatched


def match_existing(
    session: Session, record: SourceRecord
) -> tuple[Customer | None, api_models.EventResultMatchedBy | None]:
    """The customer `record` already resolves to (identity, then mapping rules), and how.

    Reads only: nothing is linked or created, so a CSV dry run can use it.
    """
    identity = find_identity(session, record.source, record.id_type, record.external_id)
    if identity is not None:
        customer = session.get(Customer, identity.customer_id)
        assert customer is not None
        return customer, api_models.EventResultMatchedBy.identity
    customer = _by_mapping_rule(session, record)
    if customer is not None:
        return customer, api_models.EventResultMatchedBy.mapping_rule
    return None, None


def resolve_customer(session: Session, record: SourceRecord) -> Match:
    """Match `record` to a customer: identity, then mapping rules, else provisional.

    Takes a transaction-scoped advisory lock on the record's key, so two records with the
    same unknown ID arriving together create one provisional customer, not two.
    """
    lock_key = f"{TENANT_ID}:{record.source}:{record.id_type}:{record.external_id}"
    session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(lock_key, 0))))

    customer, matched_by = match_existing(session, record)
    if customer is not None and matched_by is not None:
        if matched_by == api_models.EventResultMatchedBy.mapping_rule:
            _link(session, record, customer.id, "rule")
        return Match(customer, matched_by)

    customer, unmatched = _provisional(session, record)
    return Match(customer, api_models.EventResultMatchedBy.provisional, unmatched)
