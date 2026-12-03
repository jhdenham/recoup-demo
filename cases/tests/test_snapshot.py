"""The customer snapshot the workflow reads."""

from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from .conftest import Api


def _snapshot(api: Api, customer_id: str, as_of: datetime | None = None) -> dict:
    url = f"/v1/internal/customers/{customer_id}/snapshot"
    if as_of is not None:
        url += f"?as_of={quote(as_of.isoformat())}"
    response = api.get("worker", url)
    assert response.status_code == 200, response.text
    return response.json()


def test_hero_snapshot(api: Api) -> None:
    hero = api.customer_id("northwind")
    snap = _snapshot(api, hero)
    assert snap["customer"]["segment"] == "enterprise"
    assert snap["customer"]["account_owner_id"] == "usr_owner_dana"
    assert snap["account_owner"] == {"id": "usr_owner_dana", "display_name": "Dana Ortiz"}
    assert snap["customer"]["open_case_count"] == 1
    facts = {f["fact_type"]: f for f in snap["facts"]}
    assert set(facts) == {"payment", "support"}
    # Newest of each type: the most recent late payment (40 days ago), the support fact.
    assert facts["payment"]["value"]["days_late"] == 6
    assert facts["support"]["value"]["open_billing_ticket"] is False
    for fact in facts.values():
        assert datetime.fromisoformat(fact["as_of"]) <= datetime.fromisoformat(snap["as_of"])
    assert snap["snapshot_hash"].startswith("sha256:")
    assert snap["stale"] is False


def test_as_of_selects_older_facts(api: Api) -> None:
    hero = api.customer_id("northwind")
    snap = _snapshot(api, hero, datetime.now(UTC) - timedelta(days=50))
    facts = {f["fact_type"]: f for f in snap["facts"]}
    assert set(facts) == {"payment"}  # the support fact is newer than as_of
    assert facts["payment"]["value"]["days_late"] == 9  # 100 days ago
    assert snap["snapshot_hash"] != _snapshot(api, hero)["snapshot_hash"]


def test_hash_is_stable_for_the_same_facts(api: Api) -> None:
    hero = api.customer_id("northwind")
    assert _snapshot(api, hero)["snapshot_hash"] == _snapshot(api, hero)["snapshot_hash"]


def test_unknown_customer_is_404(api: Api) -> None:
    assert api.get("worker", f"/v1/internal/customers/cus_{'0' * 26}/snapshot").status_code == 404
