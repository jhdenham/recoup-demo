"""Case reads: owner scoping, filters, sorting, pagination, detail and timeline."""

from typing import Any

import pytest

from recoup_cases import seed_data as data
from recoup_cases.routes import cases as cases_routes

from .conftest import Api

DANA = "usr_owner_dana"
MARCO = "usr_owner_marco"


def _customer_owner(key: str) -> str | None:
    return next(c.owner for c in data.CUSTOMERS if c.key == key)


def _all(api: Api, persona: str, query: str = "") -> list[dict[str, Any]]:
    response = api.get(persona, f"/v1/cases?limit=100{query}")
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_owner_sees_only_their_cases(api: Api) -> None:
    dana_cases = [s for s in data.CASES if _customer_owner(s.customer) == DANA]
    seen = _all(api, "owner")
    assert {c["invoice_id"] for c in seen} == {s.invoice for s in dana_cases}
    assert {c["owner_id"] for c in seen} == {DANA}


@pytest.mark.parametrize("persona", ["support", "finance", "admin"])
def test_other_personas_see_every_case(api: Api, persona: str) -> None:
    assert len(_all(api, persona)) == len(data.CASES)


def test_owner_gets_404_for_a_case_it_does_not_own(api: Api) -> None:
    case_id = api.case_id("halcyon")  # Marco's
    for url in (f"/v1/cases/{case_id}", f"/v1/cases/{case_id}/timeline"):
        response = api.get("owner", url)
        assert response.status_code == 404
        assert response.json()["code"] == "not_found"
    assert api.get("admin", f"/v1/cases/{case_id}").status_code == 200


def test_unknown_case_is_404(api: Api) -> None:
    assert api.get("admin", f"/v1/cases/cas_{'0' * 26}").status_code == 404


@pytest.mark.parametrize(
    ("query", "keys"),
    [
        ("&state=resolved", {"juniper", "pinecrest"}),
        ("&mode=suspended", {"northwind", "quillon", "halcyon", "orbital"}),
        ("&kind=dispute", {"orbital"}),
        ("&segment=enterprise", {"northwind", "orbital"}),
        ("&access_stage=read_only", {"copperleaf"}),
        (f"&owner_id={MARCO}", {"halcyon", "orbital"}),
        ("&amount_min=1000000", {"northwind", "orbital"}),
        ("&q=NORTHWIND", {"northwind"}),
        ("&q=in_1QXb81", {"brightline"}),
        ("&q=%25", set()),  # a literal %, not a wildcard
    ],
)
def test_filters(api: Api, query: str, keys: set[str]) -> None:
    by_invoice = {s.invoice: s.customer for s in data.CASES}
    assert {by_invoice[c["invoice_id"]] for c in _all(api, "admin", query)} == keys


def test_owner_id_me_and_customer_filter(api: Api) -> None:
    assert len(_all(api, "owner", "&owner_id=me")) == len(_all(api, "owner"))
    assert _all(api, "support", "&owner_id=me") == []
    hero = api.customer_id("northwind")
    assert [c["customer"]["id"] for c in _all(api, "admin", f"&customer_id={hero}")] == [hero]


def test_sorting(api: Api) -> None:
    created = [c["created_at"] for c in _all(api, "admin")]
    assert created == sorted(created, reverse=True)
    amounts = [c["amount_due"] for c in _all(api, "admin", "&sort=amount_due")]
    assert amounts == sorted(amounts)
    amounts = [c["amount_due"] for c in _all(api, "admin", "&sort=-amount_due")]
    assert amounts == sorted(amounts, reverse=True)
    steps = [c["next_step"] for c in _all(api, "admin", "&sort=next_step_at")]
    dated = [s["at"] for s in steps if s]
    assert dated == sorted(dated)
    assert steps[len(dated) :] == [None] * (len(steps) - len(dated))  # no next step last


def test_cursor_pagination_walks_every_case_once(api: Api) -> None:
    seen: list[str] = []
    url = "/v1/cases?limit=3"
    while True:
        page = api.get("admin", url).json()
        seen += [c["id"] for c in page["data"]]
        if not page["has_more"]:
            assert page["next_cursor"] is None
            break
        url = f"/v1/cases?limit=3&cursor={page['next_cursor']}"
    assert seen == [c["id"] for c in _all(api, "admin")]
    assert len(set(seen)) == len(data.CASES)


@pytest.mark.parametrize(
    ("query", "status"), [("?cursor=not-a-cursor", 400), ("?limit=0", 422), ("?state=x", 422)]
)
def test_bad_list_parameters(api: Api, query: str, status: int) -> None:
    response = api.get("admin", f"/v1/cases{query}")
    assert response.status_code == status
    assert response.headers["content-type"].startswith("application/problem+json")


def test_detail_falls_back_to_the_stored_row(api: Api) -> None:
    case = api.get("owner", f"/v1/cases/{api.case_id('northwind')}").json()
    assert case["live"] is False
    assert case["next_step"]["type"] == "owner_reminder"
    assert case["customer"]["display_name"] == "Northwind Analytics"
    assert case["allowed_actions"] == [
        "start_outreach",
        "log_outcome",
        "resume",
        "extend_grace",
        "waive",
        "assign_owner",
    ]
    recent = case["recent_timeline"]
    assert 0 < len(recent) <= 5
    assert [t["at"] for t in recent] == sorted((t["at"] for t in recent), reverse=True)


def test_detail_uses_the_live_workflow_status(api: Api, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    asked: list[str] = []
    live_next = {"type": "charge_attempt", "at": "2026-12-09T10:00:00Z", "description": "Retry"}

    async def fake_status(client: object, workflow_id: str, timeout: float) -> dict:
        asked.append(workflow_id)
        return {"mode": "managed", "access_stage": "full", "next_step": live_next}

    monkeypatch.setattr(cases_routes, "live_status", fake_status)
    case = api.get("admin", f"/v1/cases/{api.case_id('brightline')}").json()
    assert case["live"] is True
    assert case["next_step"] == live_next
    assert asked == [case["workflow_id"]]


def test_detail_extras(api: Api) -> None:
    quillon = api.get("admin", f"/v1/cases/{api.case_id('quillon')}").json()
    assert quillon["open_billing_ticket_url"] == next(
        c.open_ticket for c in data.CUSTOMERS if c.key == "quillon"
    )
    assert "write_off" in quillon["allowed_actions"]
    finance = api.get("finance", f"/v1/cases/{api.case_id('quillon')}").json()
    assert finance["allowed_actions"] == ["write_off"]  # no cases:act
    resolved = api.get("admin", f"/v1/cases/{api.case_id('juniper')}").json()
    assert resolved["allowed_actions"] == []


def test_timeline_order_and_pages(api: Api) -> None:
    url = f"/v1/cases/{api.case_id('copperleaf')}/timeline"
    asc = api.get("admin", f"{url}?limit=100").json()["data"]
    desc = api.get("admin", f"{url}?order=desc&limit=100").json()["data"]
    assert len(asc) > 3
    assert [t["id"] for t in desc] == [t["id"] for t in reversed(asc)]
    first = api.get("admin", f"{url}?limit=2").json()
    second = api.get("admin", f"{url}?limit=2&cursor={first['next_cursor']}").json()
    assert [t["id"] for t in first["data"] + second["data"]] == [t["id"] for t in asc[:4]]
