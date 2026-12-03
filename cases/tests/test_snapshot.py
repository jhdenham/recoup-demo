"""The customer snapshot the workflow reads: latest facts, derived flags, staleness, hash."""

from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from recoup_cases import seed_data as data
from recoup_cases.db import TENANT_ID
from recoup_cases.models import CustomerFact, PolicyVersion

from .conftest import Api


def _snapshot(
    api: Api, customer_id: str, as_of: datetime | None = None, policy_version: str | None = None
) -> dict:
    url = f"/v1/internal/customers/{customer_id}/snapshot"
    params = {}
    if as_of is not None:
        params["as_of"] = as_of.isoformat()
    if policy_version is not None:
        params["policy_version"] = policy_version
    if params:
        url += "?" + "&".join(f"{k}={quote(v)}" for k, v in params.items())
    response = api.get("worker", url)
    assert response.status_code == 200, response.text
    return response.json()


def _flags(snap: dict) -> dict[str, dict]:
    return {f["name"]: f for f in snap["flags"]}


def test_hero_snapshot(api: Api) -> None:
    hero = api.customer_id("northwind")
    snap = _snapshot(api, hero)
    assert snap["customer"]["segment"] == "enterprise"
    assert snap["customer"]["account_owner_id"] == "usr_owner_dana"
    assert snap["account_owner"] == {"id": "usr_owner_dana", "display_name": "Dana Ortiz"}
    assert snap["customer"]["open_case_count"] == 1
    facts = {f["fact_type"]: f for f in snap["facts"]}
    assert set(facts) == {"payment", "support", "usage_daily", "account"}
    # Newest of each type: the most recent late payment (40 days ago), the support fact.
    assert facts["payment"]["value"]["days_late"] == 6
    assert facts["support"]["value"]["open_billing_ticket"] is False
    for fact in facts.values():
        assert datetime.fromisoformat(fact["as_of"]) <= datetime.fromisoformat(snap["as_of"])
    assert snap["snapshot_hash"].startswith("sha256:")
    assert snap["policy_version"] == data.LIVE_POLICY_VERSION
    assert snap["stale"] is False
    assert snap["late_payments_12m"] == 3
    assert snap["open_billing_ticket"] is False


def test_hero_flags_have_reasons_and_evidence(api: Api) -> None:
    hero = api.customer_id("northwind")
    flags = _flags(_snapshot(api, hero))
    assert {"repeat_late_payer", "usage_declining", "high_value"} <= set(flags)
    assert "open_billing_ticket" not in flags

    with api.session() as s:
        facts = {
            f.id: f for f in s.query(CustomerFact).filter(CustomerFact.customer_id == hero).all()
        }
    for name in ("repeat_late_payer", "usage_declining"):
        flag = flags[name]
        assert flag["rules_version"] == data.LIVE_POLICY_VERSION
        assert flag["reason"]
        assert flag["derived_from"]
        for item in flag["derived_from"]:
            fact = facts[item["fact_id"]]  # cites real facts of this customer
            assert item["fact_type"] == fact.fact_type
            assert datetime.fromisoformat(item["as_of"]) == fact.as_of

    late = flags["repeat_late_payer"]
    assert late["reason"].startswith("3 failed or late payments in the last 365 days")
    assert {i["fact_type"] for i in late["derived_from"]} == {"payment"}
    assert len(late["derived_from"]) == 3

    usage = flags["usage_declining"]
    assert usage["reason"].startswith("Active users down ")
    assert "(policy: 30% or more)" in usage["reason"]
    assert {i["fact_type"] for i in usage["derived_from"]} == {"usage_daily"}


def test_other_flags(api: Api) -> None:
    quillon = _flags(_snapshot(api, api.customer_id("quillon")))
    assert set(quillon) == {"open_billing_ticket"}
    assert [i["fact_type"] for i in quillon["open_billing_ticket"]["derived_from"]] == ["support"]

    acme = _flags(_snapshot(api, api.customer_id("acme")))
    assert "provisional_customer" in acme
    assert acme["provisional_customer"]["derived_from"] == []

    # One late payment isn't a pattern; with no account fact, value isn't known.
    assert _flags(_snapshot(api, api.customer_id("brightline"))).keys() == {"high_value"}
    assert _flags(_snapshot(api, api.customer_id("fernway"))) == {}


def test_stale_fact_types(api: Api) -> None:
    # Orbital's newest usage fact is 6 days old; the limit is 3.
    snap = _snapshot(api, api.customer_id("orbital"))
    usage = snap["staleness"]["usage_daily"]
    assert usage["stale"] is True
    assert usage["limit_days"] == 3
    assert usage["age_days"] > 5
    assert snap["staleness"]["account"]["stale"] is False
    assert snap["stale"] is True

    # No usage facts at all is stale too: there's nothing fresh to go on.
    fernway = _snapshot(api, api.customer_id("fernway"))
    assert fernway["staleness"]["usage_daily"] == {
        "stale": True,
        "as_of": None,
        "age_days": None,
        "limit_days": 3,
    }

    hero = _snapshot(api, api.customer_id("northwind"))
    assert not any(s["stale"] for s in hero["staleness"].values())
    # Payments are events, not readings: no limit by default.
    assert "payment" not in hero["staleness"]


def test_as_of_selects_older_facts(api: Api) -> None:
    hero = api.customer_id("northwind")
    snap = _snapshot(api, hero, datetime.now(UTC) - timedelta(days=50))
    facts = {f["fact_type"]: f for f in snap["facts"]}
    # The support and account facts are newer than as_of.
    assert set(facts) == {"payment", "usage_daily"}
    assert facts["payment"]["value"]["days_late"] == 9  # 100 days ago
    assert snap["snapshot_hash"] != _snapshot(api, hero)["snapshot_hash"]


def test_hash_is_stable_for_the_same_facts(api: Api) -> None:
    hero = api.customer_id("northwind")
    assert _snapshot(api, hero)["snapshot_hash"] == _snapshot(api, hero)["snapshot_hash"]


def _add_policy(api: Api, version: str, **thresholds: int) -> None:
    with api.session() as s:
        live = s.get(PolicyVersion, {"tenant_id": TENANT_ID, "version": data.LIVE_POLICY_VERSION})
        assert live is not None
        segments = {name: {**terms, **thresholds} for name, terms in live.segments.items()}
        s.add(
            PolicyVersion(
                tenant_id=TENANT_ID,
                version=version,
                status="draft",
                default_segment=live.default_segment,
                segments=segments,
            )
        )
        s.commit()


def test_policy_version_sets_the_thresholds(api: Api) -> None:
    hero = api.customer_id("northwind")
    _add_policy(api, "2026-12-01.1", late_payment_count=5, usage_decline_pct=80)
    live = _snapshot(api, hero)
    pinned = _snapshot(api, hero, policy_version="2026-12-01.1")
    assert pinned["policy_version"] == "2026-12-01.1"
    assert set(_flags(pinned)) == {"high_value"}
    assert all(f["rules_version"] == "2026-12-01.1" for f in pinned["flags"])
    # Same facts, different rules: the hash says which rules the flags came from.
    assert pinned["snapshot_hash"] != live["snapshot_hash"]


def test_unknown_policy_version_is_404(api: Api) -> None:
    hero = api.customer_id("northwind")
    response = api.get(
        "worker", f"/v1/internal/customers/{hero}/snapshot?policy_version=1999-01-01.1"
    )
    assert response.status_code == 404


def test_unknown_customer_is_404(api: Api) -> None:
    assert api.get("worker", f"/v1/internal/customers/cus_{'0' * 26}/snapshot").status_code == 404
