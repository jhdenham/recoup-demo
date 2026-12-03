"""The customer snapshot the workflow reads: who the customer is, the latest facts, the
flags derived from them and how fresh each fact type is.

`build_snapshot` is the one place the snapshot is assembled. Flags use the thresholds of a
policy version: the case's pinned one when the worker asks (`policy_version`), otherwise
the live one. Staleness limits come from `Settings` (`STALE_AFTER_DAYS_*`).

`snapshot_hash` covers everything a recommendation could act on (the customer, the facts,
the flags with their evidence, which fact types are stale and the policy version), so the
hash a recommendation records identifies exactly what it saw.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from recoup_shared import api_models
from recoup_shared.settings import Settings

from .facts import facts_between, latest_fact, latest_facts
from .flags import FlagFacts, derive_flags, late_payments
from .models import Customer, PolicyVersion, User
from .policy import get_policy
from .serialize import customer_model, fact_model, open_case_count

__all__ = [
    "build_snapshot",
    "customer_flags",
    "latest_fact",
    "latest_facts",
    "snapshot_hash",
]

_DAY = 86400.0


def segment_terms(policy: PolicyVersion, customer: Customer) -> api_models.SegmentPolicy:
    """The segment's terms under `policy`; provisional customers get the cautious default."""
    segment = policy.default_segment if customer.status == "provisional" else customer.segment
    terms = policy.segments.get(segment) or policy.segments[policy.default_segment]
    return api_models.SegmentPolicy.model_validate(terms)


@dataclass(frozen=True)
class DerivedState:
    policy_version: str
    flags: list[api_models.DerivedFlag]
    late_payments_12m: int


def _derive(
    session: Session, customer: Customer, at: datetime, policy: PolicyVersion
) -> DerivedState:
    terms = segment_terms(policy, customer)
    late_window = timedelta(days=terms.late_payment_window_days or 365)
    usage_window = timedelta(days=2 * (terms.usage_window_days or 30))
    year = timedelta(days=365)
    payments = facts_between(session, customer.id, "payment", at - max(late_window, year), at)
    facts = FlagFacts(
        at=at,
        customer_status=customer.status,
        payments=payments,
        usage=facts_between(session, customer.id, "usage_daily", at - usage_window, at),
        support=latest_fact(session, customer.id, "support", at),
        account=latest_fact(session, customer.id, "account", at),
    )
    return DerivedState(
        policy_version=policy.version,
        flags=derive_flags(facts, terms, policy.version),
        late_payments_12m=len(late_payments(payments, at - year)),
    )


def customer_flags(
    session: Session, customer: Customer, policy_version: str, at: datetime | None = None
) -> list[api_models.DerivedFlag]:
    """The customer's derived flags under a policy version (for a case's `flags`)."""
    at = at or datetime.now(UTC)
    return _derive(session, customer, at, get_policy(session, policy_version)).flags


def staleness(
    facts: list[api_models.Fact], at: datetime, limits: dict[str, int]
) -> dict[str, api_models.FactStaleness]:
    """For each fact type with a limit: is its newest fact older than the limit (or missing)?"""
    newest = {f.fact_type.value: f for f in facts}
    out = {}
    for fact_type, limit_days in sorted(limits.items()):
        fact = newest.get(fact_type)
        age = (at - fact.as_of).total_seconds() / _DAY if fact is not None else None
        out[fact_type] = api_models.FactStaleness(
            stale=age is None or age > limit_days,
            as_of=fact.as_of if fact is not None else None,
            age_days=round(max(age, 0.0), 2) if age is not None else None,
            limit_days=limit_days,
        )
    return out


def snapshot_hash(
    customer: api_models.Customer,
    facts: list[api_models.Fact],
    flags: list[api_models.DerivedFlag] | None = None,
    stale: dict[str, api_models.FactStaleness] | None = None,
    policy_version: str | None = None,
) -> str:
    """A content hash of what the snapshot says, so a recommendation can cite exactly it.

    Covers the customer's identity, segment, owner and status; each fact's ID, date and
    value; each flag's name, evidence and rules version; whether each fact type is stale
    and its limit; and the policy version. Not the snapshot's `as_of`, ages or counts, so
    the same inputs always give the same hash.
    """
    content = {
        "customer": customer.model_dump(
            mode="json", include={"id", "segment", "account_owner_id", "status"}
        ),
        "facts": [
            f.model_dump(mode="json", include={"id", "fact_type", "as_of", "value"})
            for f in sorted(facts, key=lambda f: f.fact_type.value)
        ],
        "flags": [
            f.model_dump(mode="json", include={"name", "derived_from", "rules_version"})
            for f in sorted(flags or [], key=lambda f: f.name.value)
        ],
        "staleness": {
            fact_type: s.model_dump(mode="json", include={"stale", "limit_days"})
            for fact_type, s in sorted((stale or {}).items())
        },
        "policy_version": policy_version,
    }
    raw = json.dumps(content, sort_keys=True, separators=(",", ":")).encode()
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def build_snapshot(
    session: Session,
    customer: Customer,
    at: datetime | None = None,
    policy_version: str | None = None,
) -> api_models.CustomerSnapshot:
    at = at or datetime.now(UTC)
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    policy = get_policy(session, policy_version)
    customer_out = customer_model(customer, open_case_count(session, customer.id))
    facts = [fact_model(f) for f in latest_facts(session, customer.id, at)]
    derived = _derive(session, customer, at, policy)
    stale = staleness(facts, at, Settings().stale_after_days())
    owner = session.get(User, customer.account_owner_id) if customer.account_owner_id else None
    return api_models.CustomerSnapshot.model_validate(
        {
            "customer": customer_out,
            "as_of": at,
            "snapshot_hash": snapshot_hash(
                customer_out, facts, derived.flags, stale, derived.policy_version
            ),
            "policy_version": derived.policy_version,
            "facts": facts,
            "account_owner": (
                {"id": owner.id, "display_name": owner.display_name} if owner else None
            ),
            "flags": derived.flags,
            "staleness": stale,
            "open_billing_ticket": any(
                f.name == api_models.DerivedFlagName.open_billing_ticket for f in derived.flags
            ),
            "late_payments_12m": derived.late_payments_12m,
            "stale": any(s.stale for s in stale.values()),
        }
    )
