"""Flags derived from a customer's facts, each with a plain-English reason and its evidence.

Pure functions over fact rows: the snapshot (`snapshot.py`) gathers the facts and the
segment's terms from the policy version, and these decide. Thresholds always come from that
policy version (`SegmentPolicy`), never from constants here, and every flag records the
version as `rules_version` and the facts it came from as `derived_from`.

Flags are computed when asked for, not stored per customer: the same facts and policy
version always give the same flags, so the snapshot hash can cover them.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from recoup_shared import api_models

from .models import CustomerFact
from .policy import format_money

# Payment events that count against a customer.
LATE_EVENTS = frozenset({"failed", "paid_late"})
# Support categories that make an open ticket a billing ticket (none given: assume billing).
BILLING_CATEGORIES = frozenset({None, "billing_complaint"})

Name = api_models.DerivedFlagName


@dataclass(frozen=True)
class FlagFacts:
    """What the rules look at, all with `as_of` at or before `at`."""

    at: datetime
    customer_status: str
    payments: list[CustomerFact]  # within the late-payment window
    usage: list[CustomerFact]  # within two usage windows
    support: CustomerFact | None  # the newest
    account: CustomerFact | None  # the newest


def _evidence(facts: Iterable[CustomerFact]) -> list[api_models.DerivedFlagDerivedFromItem]:
    return [
        api_models.DerivedFlagDerivedFromItem.model_validate(
            {"fact_id": f.id, "fact_type": f.fact_type, "as_of": f.as_of}
        )
        for f in sorted(facts, key=lambda f: (f.as_of, f.id))
    ]


def _flag(
    name: Name, reason: str, facts: Iterable[CustomerFact], rules_version: str
) -> api_models.DerivedFlag:
    return api_models.DerivedFlag(
        name=name, reason=reason, derived_from=_evidence(facts), rules_version=rules_version
    )


def late_payments(payments: Iterable[CustomerFact], after: datetime) -> list[CustomerFact]:
    """Failed or late payments with `as_of` after `after`."""
    return [p for p in payments if p.as_of > after and p.value.get("event") in LATE_EVENTS]


def is_open_billing_ticket(support: CustomerFact | None) -> bool:
    return bool(
        support is not None
        and support.value.get("open_billing_ticket")
        and support.value.get("category") in BILLING_CATEGORIES
    )


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def repeat_late_payer(
    facts: FlagFacts, terms: api_models.SegmentPolicy, version: str
) -> api_models.DerivedFlag | None:
    count, days = terms.late_payment_count or 2, terms.late_payment_window_days or 365
    late = late_payments(facts.payments, facts.at - timedelta(days=days))
    if len(late) < count:
        return None
    failed = sum(1 for p in late if p.value.get("event") == "failed")
    detail = f" ({failed} failed)" if failed else ""
    reason = (
        f"{_plural(len(late), 'failed or late payment')}{detail} in the last {days} days "
        f"(policy: {count} or more)"
    )
    return _flag(Name.repeat_late_payer, reason, late, version)


def usage_declining(
    facts: FlagFacts, terms: api_models.SegmentPolicy, version: str
) -> api_models.DerivedFlag | None:
    """Average daily active users over the last window against the one before it."""
    days, threshold = terms.usage_window_days or 30, terms.usage_decline_pct or 30
    split, start = facts.at - timedelta(days=days), facts.at - timedelta(days=2 * days)
    recent = [u for u in facts.usage if split < u.as_of <= facts.at]
    prior = [u for u in facts.usage if start < u.as_of <= split]
    if not recent or not prior:
        return None  # not enough history to compare

    def average(rows: list[CustomerFact]) -> float:
        return sum(int(u.value.get("active_users", 0)) for u in rows) / len(rows)

    before, now = average(prior), average(recent)
    if before <= 0:
        return None
    drop = (before - now) / before * 100
    if drop < threshold:
        return None
    reason = (
        f"Active users down {drop:.0f}%: {now:.0f} a day on average in the last {days} days, "
        f"against {before:.0f} in the {days} days before (policy: {threshold}% or more)"
    )
    return _flag(Name.usage_declining, reason, prior + recent, version)


def open_billing_ticket(facts: FlagFacts, version: str) -> api_models.DerivedFlag | None:
    support = facts.support
    if support is None or not is_open_billing_ticket(support):
        return None
    opened = support.value.get("opened_at")
    since = f" since {opened[:10]}" if isinstance(opened, str) else ""
    return _flag(Name.open_billing_ticket, f"Billing ticket open{since}", [support], version)


def high_value(
    facts: FlagFacts, terms: api_models.SegmentPolicy, version: str
) -> api_models.DerivedFlag | None:
    account, threshold = facts.account, terms.high_value_threshold
    if account is None or not threshold:  # no threshold (or 0) means the rule is off
        return None
    value = account.value.get("contract_value")
    if not isinstance(value, int) or value < threshold:
        return None
    currency = str(account.value.get("currency") or "usd")
    reason = (
        f"Contract value {format_money(value, currency)} is at or above the high-value "
        f"threshold of {format_money(threshold, currency)}"
    )
    return _flag(Name.high_value, reason, [account], version)


def provisional_customer(facts: FlagFacts, version: str) -> api_models.DerivedFlag | None:
    if facts.customer_status != "provisional":
        return None
    reason = "Created from a payment that matched no known customer; not yet linked"
    return _flag(Name.provisional_customer, reason, [], version)


def derive_flags(
    facts: FlagFacts, terms: api_models.SegmentPolicy, version: str
) -> list[api_models.DerivedFlag]:
    """Every flag that applies, in a fixed order."""
    found = [
        repeat_late_payer(facts, terms, version),
        usage_declining(facts, terms, version),
        open_billing_ticket(facts, version),
        high_value(facts, terms, version),
        provisional_customer(facts, version),
    ]
    return [f for f in found if f is not None]
