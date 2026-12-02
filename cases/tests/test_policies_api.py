"""Policies: list, get and evaluate (ported from the mock)."""

from recoup_cases import seed_data as data
from recoup_cases.db import TENANT_ID
from recoup_cases.models import PolicyVersion
from recoup_cases.policy import format_money

from .conftest import Api


def _evaluate(api: Api, customer_key: str, amount: int = 100_000, **extra) -> dict:  # type: ignore[no-untyped-def]
    body = {"customer_id": api.customer_id(customer_key), "amount_due": amount, "currency": "usd"}
    response = api.post("finance", "/v1/policies/evaluate", json={**body, **extra})
    assert response.status_code == 200, response.text
    return response.json()


def test_list_and_get(api: Api) -> None:
    listed = api.get("finance", "/v1/policies").json()["data"]
    assert [p["version"] for p in listed] == [data.LIVE_POLICY_VERSION]
    assert listed[0]["status"] == "live" and "segments" not in listed[0]
    policy = api.get("finance", f"/v1/policies/{data.LIVE_POLICY_VERSION}").json()
    assert set(policy["segments"]) == {"self_serve", "managed", "enterprise"}
    assert policy["default_segment"] == "managed"


def test_unknown_version_is_404(api: Api) -> None:
    assert api.get("finance", "/v1/policies/1999-01-01.1").status_code == 404
    hero = api.customer_id("northwind")
    response = api.post(
        "finance",
        "/v1/policies/evaluate",
        json={"customer_id": hero, "amount_due": 1, "currency": "usd", "policy_version": "nope"},
    )
    assert response.status_code == 404


def test_hero_enterprise_customer_starts_suspended(api: Api) -> None:
    decision = _evaluate(api, "northwind", 1_200_000)
    assert decision["policy_version"] == data.LIVE_POLICY_VERSION
    assert decision["segment"] == "enterprise"
    assert decision["start_mode"] == "suspended"
    assert decision["owner_outreach"] is True
    assert decision["paused_for_billing_ticket"] is False
    assert decision["reasons"] == [
        "Enterprise segment starts suspended",
        "30-day grace period before any access change",
        "Amount $12,000.00 is at or above the high-value threshold of $5,000.00",
        "Owner Dana Ortiz is alerted and automation backs off while they reach out",
    ]


def test_self_serve_has_no_owner_or_threshold_reason(api: Api) -> None:
    decision = _evaluate(api, "fernway", 4_900)
    assert decision["start_mode"] == "delegated"
    assert decision["owner_outreach"] is False
    assert decision["reasons"] == [
        "Self-serve segment starts delegated",
        "7-day grace period before any access change",
    ]


def test_provisional_customer_uses_the_default_segment(api: Api) -> None:
    decision = _evaluate(api, "acme")
    assert decision["segment"] == "managed"
    assert decision["reasons"][0].startswith("Provisional customer, so the cautious default")
    assert decision["owner_outreach"] is False  # no owner yet


def test_open_billing_ticket_pauses_collection(api: Api) -> None:
    decision = _evaluate(api, "quillon")
    assert decision["paused_for_billing_ticket"] is True
    assert decision["start_mode"] == "suspended"
    assert decision["reasons"][-1] == "Open billing ticket, so collection is paused until it closes"


def test_the_pinned_version_is_used(api: Api) -> None:
    with api.session() as s, s.begin():
        live = s.get(PolicyVersion, {"tenant_id": TENANT_ID, "version": data.LIVE_POLICY_VERSION})
        assert live is not None
        segments = {**live.segments, "enterprise": {**live.segments["enterprise"]}}
        segments["enterprise"]["start_mode"] = "managed"
        segments["enterprise"]["grace_days"] = 5
        s.add(
            PolicyVersion(
                tenant_id=TENANT_ID,
                version="2026-12-01.draft",
                status="draft",
                default_segment="managed",
                segments=segments,
            )
        )
    pinned = _evaluate(api, "northwind", policy_version="2026-12-01.draft")
    assert pinned["policy_version"] == "2026-12-01.draft"
    assert (pinned["start_mode"], pinned["grace_days"]) == ("managed", 5)
    assert _evaluate(api, "northwind")["start_mode"] == "suspended"  # live is unchanged


def test_invalid_body_is_422(api: Api) -> None:
    response = api.post(
        "finance",
        "/v1/policies/evaluate",
        json={"customer_id": api.customer_id("northwind"), "amount_due": -1, "currency": "USD"},
    )
    assert response.status_code == 422
    assert {e["field"] for e in response.json()["errors"]} == {"amount_due", "currency"}


def test_format_money() -> None:
    assert format_money(1_200_000, "usd") == "$12,000.00"
    assert format_money(123_450, "eur") == "1,234.50 EUR"
