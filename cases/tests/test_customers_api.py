"""Customer reads: owner scoping, filters, pagination, detail and fact history."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from recoup_cases import seed_data as data
from recoup_shared import api_models

from .conftest import Api

DANA = "usr_owner_dana"
MARCO = "usr_owner_marco"

NAMES = {c.key: c.name for c in data.CUSTOMERS}


def _keys(*keys: str) -> set[str]:
    return {NAMES[k] for k in keys}


def _all(api: Api, persona: str, query: str = "") -> list[dict[str, Any]]:
    response = api.get(persona, f"/v1/customers?limit=100{query}")
    assert response.status_code == 200, response.text
    assert "x-stub" not in response.headers
    return response.json()["data"]


# ───────────────────────── List ─────────────────────────


@pytest.mark.parametrize("persona", ["support", "finance", "admin"])
def test_other_personas_see_every_customer(api: Api, persona: str) -> None:
    seen = _all(api, persona)
    assert {c["display_name"] for c in seen} == {c.name for c in data.CUSTOMERS}
    for c in seen:
        api_models.Customer.model_validate(c)


def test_owner_sees_only_their_customers(api: Api) -> None:
    seen = _all(api, "owner")
    assert {c["display_name"] for c in seen} == {c.name for c in data.CUSTOMERS if c.owner == DANA}
    assert {c["account_owner_id"] for c in seen} == {DANA}


def test_list_is_sorted_by_name(api: Api) -> None:
    names = [c["display_name"] for c in _all(api, "admin")]
    assert names == sorted(names, key=str.casefold)  # Postgres collation, like localeCompare


def test_open_case_count(api: Api) -> None:
    expected = {
        c.name: sum(1 for s in data.CASES if s.customer == c.key and s.state != "resolved")
        for c in data.CUSTOMERS
    }
    assert {c["display_name"]: c["open_case_count"] for c in _all(api, "admin")} == expected


@pytest.mark.parametrize(
    ("query", "keys"),
    [
        ("&segment=enterprise", {"northwind", "orbital"}),
        ("&status=provisional", {"acme"}),
        ("&status=merged", set()),
        (f"&account_owner_id={MARCO}", {"halcyon", "orbital"}),
        ("&q=NORTHWIND", {"northwind"}),
        ("&q=cus_qx81hal", {"halcyon"}),  # Stripe customer ID, case-insensitive
        ("&q=001Of", {"orbital"}),  # CRM account ID
        ("&q=%25", set()),  # a literal %, not a wildcard
    ],
)
def test_list_filters(api: Api, query: str, keys: set[str]) -> None:
    assert {c["display_name"] for c in _all(api, "admin", query)} == _keys(*keys)


def test_owner_filters_stay_scoped(api: Api) -> None:
    assert _all(api, "owner", f"&account_owner_id={MARCO}") == []


def test_pagination_walks_every_customer(api: Api) -> None:
    seen: list[str] = []
    cursor = None
    while True:
        url = "/v1/customers?limit=3" + (f"&cursor={cursor}" if cursor else "")
        body = api.get("admin", url).json()
        seen += [c["id"] for c in body["data"]]
        if not body["has_more"]:
            assert body["next_cursor"] is None
            break
        cursor = body["next_cursor"]
    assert len(seen) == len(set(seen)) == len(data.CUSTOMERS)


def test_list_needs_customers_read(api: Api) -> None:
    response = api.get("gateway", "/v1/customers")
    assert response.status_code == 403
    assert response.json()["code"] == "scope_missing"


# ───────────────────────── Detail ─────────────────────────


def test_customer_detail(api: Api) -> None:
    customer_id = api.customer_id("northwind")
    response = api.get("owner", f"/v1/customers/{customer_id}")
    assert response.status_code == 200, response.text
    detail = api_models.CustomerDetail.model_validate(response.json())

    assert detail.display_name == "Northwind Analytics"
    assert {(i.source.value, i.external_id) for i in detail.identities} == {
        ("stripe", data.HERO_STRIPE_CUSTOMER_ID),
        ("crm", "001Nw00000A1"),
    }
    # One fact per type, the newest one.
    types = [f.fact_type.value for f in detail.latest_facts]
    assert sorted(types) == ["account", "payment", "support", "usage_daily"]
    payment = next(f for f in detail.latest_facts if f.fact_type.value == "payment")
    assert payment.value["days_late"] == 6  # the most recent late payment
    assert all(f.as_of <= datetime.now(UTC) for f in detail.latest_facts)

    open_seeds = [s for s in data.CASES if s.customer == "northwind" and s.state != "resolved"]
    assert {c.invoice_id for c in detail.open_cases} == {s.invoice for s in open_seeds}
    assert detail.open_case_count == len(open_seeds)


def test_detail_leaves_out_resolved_cases(api: Api) -> None:
    detail = api.get("admin", f"/v1/customers/{api.customer_id('juniper')}").json()
    assert detail["open_cases"] == []
    assert detail["open_case_count"] == 0


def test_owner_gets_404_for_a_customer_it_does_not_own(api: Api) -> None:
    customer_id = api.customer_id("halcyon")  # Marco's
    for url in (f"/v1/customers/{customer_id}", f"/v1/customers/{customer_id}/facts"):
        response = api.get("owner", url)
        assert response.status_code == 404
        assert response.json()["code"] == "not_found"
        assert api.get("admin", url).status_code == 200


def test_unknown_customer_is_404(api: Api) -> None:
    unknown = f"cus_{'0' * 26}"
    assert api.get("admin", f"/v1/customers/{unknown}").status_code == 404
    assert api.get("admin", f"/v1/customers/{unknown}/facts").status_code == 404


# ───────────────────────── Facts ─────────────────────────


def _facts(api: Api, key: str, query: str = "") -> list[dict[str, Any]]:
    response = api.get("admin", f"/v1/customers/{api.customer_id(key)}/facts?limit=100{query}")
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_facts_newest_first(api: Api) -> None:
    facts = _facts(api, "pinecrest")  # four late payments and a support fact
    assert len(facts) == 5
    as_of = [f["as_of"] for f in facts]
    assert as_of == sorted(as_of, reverse=True)
    for f in facts:
        api_models.Fact.model_validate(f)


def test_facts_filtered_by_type(api: Api) -> None:
    facts = _facts(api, "pinecrest", "&fact_type=payment")
    assert len(facts) == 4
    assert {f["fact_type"] for f in facts} == {"payment"}


def test_facts_as_of(api: Api) -> None:
    cutoff = datetime.now(UTC) - timedelta(days=30)
    facts = _facts(api, "pinecrest", f"&as_of={cutoff.isoformat().replace('+', '%2B')}")
    assert len(facts) == 4  # the support fact (2 days old) is after the cut-off
    assert all(datetime.fromisoformat(f["as_of"]) <= cutoff for f in facts)


def test_facts_paginate(api: Api) -> None:
    url = f"/v1/customers/{api.customer_id('pinecrest')}/facts?limit=2"
    first = api.get("admin", url).json()
    assert first["has_more"] is True
    second = api.get("admin", f"{url}&cursor={first['next_cursor']}").json()
    assert not {f["id"] for f in first["data"]} & {f["id"] for f in second["data"]}


# ───────────────────────── Still stubbed ─────────────────────────


def test_update_and_merge_are_not_built(api: Api) -> None:
    customer_id = api.customer_id("northwind")
    patch = api.client.patch(
        f"/v1/customers/{customer_id}",
        json={"segment": "managed"},
        headers={"Authorization": "Bearer dev-admin", "Idempotency-Key": "k-reco-18"},
    )
    assert patch.headers.get("x-stub") == "true"
    merge = api.post("admin", f"/v1/customers/{customer_id}/merge", json={})
    assert merge.status_code == 501
