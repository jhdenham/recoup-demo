"""The assessment: rules from the snapshot's flags, the model through an adapter, and the
fallbacks from one to the other."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from recoup_shared.api_models import CustomerSnapshot, SegmentPolicy
from recoup_shared.settings import Settings
from recoup_worker.assessment import LlmAssessor, RulesAssessor, assessor_for
from recoup_worker.llm import LlmError, adapter_from_settings
from recoup_worker.llm.fake import FakeAdapter
from recoup_worker.llm.openai_adapter import OpenAiAdapter

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
CUSTOMER_ID = "cus_01JDEMO0000000000000000000"
POLICY = "2026-11-28.1"

ENTERPRISE = SegmentPolicy.model_validate(
    {
        "start_mode": "suspended",
        "grace_days": 30,
        "access_stages": [{"stage": "read_only", "after_days": 60}],
        "owner_outreach": True,
        "max_promise_days": 30,
    }
)
SELF_SERVE = SegmentPolicy.model_validate(
    {
        "start_mode": "delegated",
        "grace_days": 7,
        "access_stages": [{"stage": "read_only", "after_days": 7}],
        "owner_outreach": False,
        "max_promise_days": 7,
    }
)


def _fact(n: int, fact_type: str, days_ago: float, value: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": f"fct_01JDEMO{n:019d}",
        "customer_id": CUSTOMER_ID,
        "fact_type": fact_type,
        "schema_version": 1,
        "as_of": (NOW - timedelta(days=days_ago)).isoformat(),
        "value": value,
        "source": "product" if fact_type == "usage_daily" else "stripe",
        "source_ref": f"ref_{n}",
    }


def _evidence(fact_type: str, *days_ago: float) -> list[dict[str, Any]]:
    return [
        {
            "fact_id": f"fct_01JDEMO{i:019d}",
            "fact_type": fact_type,
            "as_of": (NOW - timedelta(days=d)).isoformat(),
        }
        for i, d in enumerate(days_ago)
    ]


LATE = {
    "name": "repeat_late_payer",
    "reason": "3 failed or late payments in the last 365 days (policy: 2 or more)",
    "derived_from": _evidence("payment", 160, 100, 40),
    "rules_version": POLICY,
}
DECLINING = {
    "name": "usage_declining",
    "reason": "Active users down 42%: 61 a day on average in the last 30 days, against 105 "
    "in the 30 days before (policy: 30% or more)",
    "derived_from": _evidence("usage_daily", 50, 20, 1),
    "rules_version": POLICY,
}
HIGH_VALUE = {
    "name": "high_value",
    "reason": "Contract value $144,000.00 is at or above the high-value threshold of $50,000.00",
    "derived_from": _evidence("account", 10),
    "rules_version": POLICY,
}
TICKET = {
    "name": "open_billing_ticket",
    "reason": "Billing ticket open since 2026-11-29",
    "derived_from": _evidence("support", 2),
    "rules_version": POLICY,
}


def _snapshot(
    *flags: dict[str, Any],
    usage_days_ago: float = 1,
    segment: str = "enterprise",
    stale: dict[str, Any] | None = None,
) -> CustomerSnapshot:
    usage_as_of = NOW - timedelta(days=usage_days_ago)
    staleness = stale or {
        "usage_daily": {
            "stale": usage_days_ago > 3,
            "as_of": usage_as_of.isoformat(),
            "age_days": usage_days_ago,
            "limit_days": 3,
        }
    }
    return CustomerSnapshot.model_validate(
        {
            "customer": {
                "id": CUSTOMER_ID,
                "display_name": "Northwind Analytics",
                "segment": segment,
                "account_owner_id": "usr_owner_dana",
                "status": "active",
                "created_at": NOW.isoformat(),
                "updated_at": NOW.isoformat(),
            },
            "as_of": NOW.isoformat(),
            "snapshot_hash": "sha256:abc",
            "policy_version": POLICY,
            "facts": [
                _fact(1, "usage_daily", usage_days_ago, {"active_users": 50}),
                _fact(2, "payment", 40, {"event": "paid_late", "amount": 100000}),
            ],
            "flags": list(flags),
            "staleness": staleness,
            "stale": any(s["stale"] for s in staleness.values()),
        }
    )


GOOD_ANSWER = {
    "suggestion": {
        "mode": "suspended",
        "grace_days": 0,
        "offer_extension": False,
        "route_to": "account_owner",
    },
    "reasons": [
        "Three late payments in the last year, the most recent on 2026-10-24.",
        "Usage is down 42% with data through 2026-12-02.",
    ],
}


# ── Rules ──


async def test_late_payer_with_falling_usage_gets_no_grace_and_cites_dates() -> None:
    rec = await RulesAssessor().assess(_snapshot(LATE, DECLINING), ENTERPRISE)
    assert rec.model == "rules"
    assert rec.suggestion.grace_days == 0
    assert rec.suggestion.offer_extension is False
    assert rec.suggestion.route_to.value == "account_owner"
    assert rec.reasons[0] == "No model is configured, so this uses rules only."
    assert rec.reasons[1].startswith("3 failed or late payments")
    assert rec.reasons[1].endswith("; the most recent on 2026-10-24.")
    assert rec.reasons[2].endswith("; daily usage through 2026-12-02.")
    assert rec.reasons[-1] == (
        f"Policy {POLICY}: the enterprise segment starts suspended with 30 days' grace."
    )
    assert rec.snapshot_hash == "sha256:abc"
    assert rec.policy_version == POLICY
    assert rec.facts_as_of == NOW - timedelta(days=1)  # the newest fact


async def test_without_owner_outreach_a_late_payer_stays_with_automation() -> None:
    rec = await RulesAssessor().assess(_snapshot(LATE, segment="self_serve"), SELF_SERVE)
    assert (rec.suggestion.grace_days, rec.suggestion.route_to.value) == (0, "automation")
    assert rec.suggestion.mode.value == "delegated"


async def test_healthy_high_value_account_goes_to_the_owner_with_more_time() -> None:
    rec = await RulesAssessor().assess(_snapshot(HIGH_VALUE), ENTERPRISE)
    assert rec.suggestion.route_to.value == "account_owner"
    assert rec.suggestion.offer_extension is True
    assert rec.suggestion.grace_days == 30
    assert "(CRM account as of 2026-11-23)" in rec.reasons[1]


async def test_open_billing_ticket_goes_to_support_and_wins_over_risk_flags() -> None:
    rec = await RulesAssessor().assess(_snapshot(LATE, TICKET), SELF_SERVE)
    assert rec.suggestion.route_to.value == "support"
    assert rec.suggestion.mode.value == "suspended"


async def test_no_flags_follows_the_policy() -> None:
    rec = await RulesAssessor().assess(_snapshot(), SELF_SERVE)
    assert rec.suggestion.grace_days == 7
    assert "No risk flags" in rec.reasons[1]


async def test_stale_usage_says_how_old_it_is() -> None:
    rec = await RulesAssessor().assess(_snapshot(LATE, usage_days_ago=6), ENTERPRISE)
    assert rec.reasons[0] == (
        "Usage data is 6 days old (limit 3, as of 2026-11-27), so this uses rules only."
    )


async def test_missing_usage_says_there_is_none() -> None:
    stale = {"usage_daily": {"stale": True, "as_of": None, "age_days": None, "limit_days": 3}}
    rec = await RulesAssessor().assess(_snapshot(stale=stale), SELF_SERVE)
    assert rec.reasons[0] == "No usage data, so this uses rules only."


# ── The model, through an adapter ──


async def test_model_answer_is_used_when_valid() -> None:
    adapter = FakeAdapter(GOOD_ANSWER)
    rec = await LlmAssessor(adapter).assess(
        _snapshot(LATE, DECLINING), ENTERPRISE, "cas_01JDEMO0000000000000000000"
    )
    assert rec.model == "fake:fake-model"
    context = adapter.calls[0]["context"]
    assert (context.purpose, context.case_id, context.subject_ref) == (
        "case_assessment",
        "cas_01JDEMO0000000000000000000",
        "sha256:abc",
    )
    assert rec.reasons == GOOD_ANSWER["reasons"]
    assert rec.snapshot_hash == "sha256:abc"
    [call] = adapter.calls
    assert set(call["input"]) == {"snapshot", "policy", "rules_baseline"}
    assert call["input"]["rules_baseline"]["suggestion"]["grace_days"] == 0
    assert call["input"]["policy"]["grace_days"] == 30


async def test_stale_snapshot_skips_the_model() -> None:
    adapter = FakeAdapter(GOOD_ANSWER)
    rec = await LlmAssessor(adapter).assess(_snapshot(LATE, usage_days_ago=9), ENTERPRISE)
    assert adapter.calls == []
    assert rec.model == "rules"
    assert rec.reasons[0].startswith("Usage data is 9 days old")


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        (LlmError("APITimeoutError: Request timed out.", "timeout"), "it timed out"),
        (LlmError("APIConnectionError: boom", "error"), "the call failed"),
        (None, "the model declined"),  # a refusal
        (
            {"suggestion": {"mode": "maybe"}, "reasons": []},
            "its answer didn't fit the expected shape",
        ),
        (
            {**GOOD_ANSWER, "suggestion": {**GOOD_ANSWER["suggestion"], "grace_days": 45}},
            "it suggested 45 days' grace, beyond the policy's",
        ),
        ({**GOOD_ANSWER, "reasons": ["Usage is falling."]}, "a reason cited no dated fact"),
        ({**GOOD_ANSWER, "reasons": []}, "it gave no reasons"),
    ],
)
async def test_model_failures_fall_back_to_rules_and_say_why(answer: Any, why: str) -> None:
    rec = await LlmAssessor(FakeAdapter(answer)).assess(_snapshot(LATE, DECLINING), ENTERPRISE)
    assert rec.model == "rules"
    assert (
        rec.reasons[0] == f"The model's answer couldn't be used ({why}), so this uses rules only."
    )
    assert rec.suggestion.grace_days == 0  # the rules' answer


# ── Choosing an adapter ──


def _settings(**values: Any) -> Settings:
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


def test_no_provider_or_no_key_means_rules_only() -> None:
    assert adapter_from_settings(_settings(llm_provider="", openai_api_key="sk-test")) is None
    assert adapter_from_settings(_settings(llm_provider="openai", openai_api_key="")) is None
    assert isinstance(assessor_for(None), RulesAssessor)


def test_openai_provider_with_a_key_builds_the_openai_adapter() -> None:
    adapter = adapter_from_settings(
        _settings(llm_provider="openai", openai_api_key="sk-test", llm_model="gpt-6-luna")
    )
    assert isinstance(adapter, OpenAiAdapter)
    assert adapter.label == "openai:gpt-6-luna"
    assert isinstance(assessor_for(adapter), LlmAssessor)


def test_unknown_provider_is_a_configuration_error() -> None:
    with pytest.raises(ValueError, match="Unknown LLM_PROVIDER"):
        adapter_from_settings(_settings(llm_provider="mystery", openai_api_key="sk-test"))


def test_money_in_the_model_input_is_formatted_beside_the_minor_units() -> None:
    from recoup_worker.assessment import with_money_display

    data = {
        "facts": [{"value": {"contract_value": 14_400_000, "currency": "usd"}}],
        "policy": {"high_value_threshold": 5_000_000, "grace_days": 30},
        "eur": {"amount": 123_450, "currency": "eur"},
        "flag": {"amount": True},
    }
    out = with_money_display(data)
    assert out["facts"][0]["value"]["contract_value"] == 14_400_000
    assert out["facts"][0]["value"]["contract_value_display"] == "$144,000.00"
    assert out["policy"]["high_value_threshold_display"] == "$50,000.00"
    assert "grace_days_display" not in out["policy"]
    assert out["eur"]["amount_display"] == "1,234.50 EUR"
    assert "amount_display" not in out["flag"]


async def test_the_model_sees_formatted_money_and_is_told_to_quote_it() -> None:
    from recoup_worker.assessment import SYSTEM_PROMPT

    adapter = FakeAdapter(GOOD_ANSWER)
    terms = ENTERPRISE.model_copy(update={"high_value_threshold": 5_000_000})
    await LlmAssessor(adapter).assess(_snapshot(LATE, DECLINING), terms)
    sent = adapter.calls[0]["input"]
    assert sent["policy"]["high_value_threshold_display"] == "$50,000.00"
    assert "_display" in SYSTEM_PROMPT
