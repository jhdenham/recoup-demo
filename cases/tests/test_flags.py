"""The derived-flag rules, at their thresholds, with thresholds from the policy's terms."""

from datetime import UTC, datetime, timedelta
from typing import Any

from recoup_cases.flags import FlagFacts, derive_flags
from recoup_cases.models import CustomerFact
from recoup_shared import api_models

AT = datetime(2026, 12, 2, 12, tzinfo=UTC)
VERSION = "2026-11-28.1"


def _terms(**overrides: Any) -> api_models.SegmentPolicy:
    return api_models.SegmentPolicy.model_validate(
        {
            "start_mode": "delegated",
            "grace_days": 14,
            "access_stages": [],
            "owner_outreach": False,
            "max_promise_days": 0,
            "high_value_threshold": 500_000,
            "late_payment_count": 2,
            "late_payment_window_days": 365,
            "usage_decline_pct": 30,
            "usage_window_days": 30,
            **overrides,
        }
    )


_n = 0


def _fact(fact_type: str, days_ago: float, value: dict[str, Any]) -> CustomerFact:
    global _n
    _n += 1
    return CustomerFact(
        id=f"fct_{_n:026d}",
        fact_type=fact_type,
        as_of=AT - timedelta(days=days_ago),
        value=value,
    )


def _facts(**kwargs: Any) -> FlagFacts:
    return FlagFacts(
        at=AT,
        customer_status=kwargs.pop("status", "active"),
        payments=kwargs.pop("payments", []),
        usage=kwargs.pop("usage", []),
        support=kwargs.pop("support", None),
        account=kwargs.pop("account", None),
    )


def _names(facts: FlagFacts, **terms: Any) -> set[str]:
    return {f.name.value for f in derive_flags(facts, _terms(**terms), VERSION)}


def test_repeat_late_payer_counts_failed_and_late_in_the_window() -> None:
    late = _fact("payment", 40, {"event": "paid_late", "days_late": 6})
    failed = _fact("payment", 100, {"event": "failed"})
    on_time = _fact("payment", 10, {"event": "paid_on_time"})
    old = _fact("payment", 400, {"event": "paid_late"})

    assert "repeat_late_payer" in _names(_facts(payments=[late, failed, on_time, old]))
    assert "repeat_late_payer" not in _names(_facts(payments=[late, on_time, old]))
    # The threshold is the policy's, not a constant.
    assert "repeat_late_payer" not in _names(_facts(payments=[late, failed]), late_payment_count=3)
    # A shorter window leaves out the older one.
    assert "repeat_late_payer" not in _names(
        _facts(payments=[late, failed]), late_payment_window_days=60
    )

    [flag] = derive_flags(_facts(payments=[late, failed, on_time]), _terms(), VERSION)
    assert flag.reason == (
        "2 failed or late payments (1 failed) in the last 365 days (policy: 2 or more)"
    )
    assert [d.fact_id for d in flag.derived_from] == [failed.id, late.id]  # oldest first
    assert flag.rules_version == VERSION


def _usage(prior: int, recent: int) -> list[CustomerFact]:
    return [
        _fact("usage_daily", d, {"active_users": prior if d >= 30 else recent})
        for d in range(1, 60)
    ]


def test_usage_declining_at_the_threshold() -> None:
    assert "usage_declining" in _names(_facts(usage=_usage(100, 70)))  # exactly 30%
    assert "usage_declining" not in _names(_facts(usage=_usage(100, 71)))
    assert "usage_declining" in _names(_facts(usage=_usage(100, 85)), usage_decline_pct=15)
    # Needs history on both sides to compare.
    recent_only = [_fact("usage_daily", d, {"active_users": 5}) for d in range(1, 10)]
    assert "usage_declining" not in _names(_facts(usage=recent_only))

    [flag] = derive_flags(_facts(usage=_usage(100, 60)), _terms(), VERSION)
    assert flag.reason.startswith("Active users down 40%: 60 a day on average")
    assert len(flag.derived_from) == 59


def test_open_billing_ticket() -> None:
    open_billing = _fact(
        "support",
        2,
        {"open_billing_ticket": True, "category": "billing_complaint", "ticket_url": "https://x"},
    )
    closed = _fact("support", 1, {"open_billing_ticket": False})
    other = _fact("support", 1, {"open_billing_ticket": True, "category": "cancellation"})
    assert "open_billing_ticket" in _names(_facts(support=open_billing))
    assert "open_billing_ticket" not in _names(_facts(support=closed))
    assert "open_billing_ticket" not in _names(_facts(support=other))


def test_high_value_uses_the_segment_threshold() -> None:
    account = _fact(
        "account", 5, {"plan": "enterprise", "contract_value": 500_000, "currency": "usd"}
    )
    assert "high_value" in _names(_facts(account=account))  # at the threshold
    assert "high_value" not in _names(_facts(account=account), high_value_threshold=500_001)
    assert "high_value" not in _names(_facts(account=account), high_value_threshold=0)  # off
    [flag] = derive_flags(_facts(account=account), _terms(), VERSION)
    assert flag.reason == (
        "Contract value $5,000.00 is at or above the high-value threshold of $5,000.00"
    )


def test_provisional_customer() -> None:
    [flag] = derive_flags(_facts(status="provisional"), _terms(), VERSION)
    assert flag.name == api_models.DerivedFlagName.provisional_customer
    assert flag.derived_from == []
    assert _names(_facts()) == set()
