"""The unmatched queue: `GET /v1/unmatched` and `POST /v1/unmatched/{id}/link`."""

import uuid
from typing import Any

import pytest
from sqlalchemy import select

from recoup_cases.models import (
    AuditEvent,
    Case,
    CaseTimelineEntry,
    Customer,
    CustomerFact,
    CustomerIdentity,
    UnmatchedRecord,
)
from recoup_cases.routes import events as events_routes
from recoup_cases.routes.unmatched import identity_key

from .conftest import Api
from .helpers import auth, event_body, key
from .temporal_support import TemporalHarness

ACME_STRIPE = "cus_Qx99ZzUnknown"


def _open(api: Api, **filters: str) -> list[dict[str, Any]]:
    response = api.get("ingest", "/v1/unmatched", params={"status": "open", **filters})
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _link(api: Api, unmatched_id: str, customer_id: str, headers: dict[str, str] | None = None):  # type: ignore[no-untyped-def]
    return api.client.post(
        f"/v1/unmatched/{unmatched_id}/link",
        json={"customer_id": customer_id, "reason": "Same company, confirmed by email"},
        headers=headers or auth("ingest", **key()),
    )


def _acme_record(api: Api) -> dict[str, Any]:
    return next(r for r in _open(api) if r["record_kind"] == "event")


def _identity(api: Api, source: str, id_type: str, external_id: str) -> CustomerIdentity:
    with api.session() as s:
        return s.scalars(
            select(CustomerIdentity).where(
                CustomerIdentity.source == source,
                CustomerIdentity.id_type == id_type,
                CustomerIdentity.external_id == external_id,
            )
        ).one()


def test_identity_keys() -> None:
    assert identity_key("stripe_customer_id") == ("stripe", "customer")
    assert identity_key("crm_account_id") == ("crm", "account")
    assert identity_key("zendesk_org_id") == ("zendesk", "org")
    for not_an_identity in ("email_domain", "display_name", "customer_id", "crm_thing_id"):
        assert identity_key(not_an_identity) is None


def test_queue_lists_seeded_records_oldest_first(api: Api) -> None:
    records = _open(api)
    assert [(r["source"], r["record_kind"]) for r in records] == [
        ("zendesk", "fact"),
        ("stripe", "event"),
    ]
    assert records[1]["case_id"] == api.case_id("acme")
    assert _open(api, source="stripe") == [records[1]]
    assert api.get("ingest", "/v1/unmatched", params={"status": "linked"}).json()["data"] == []


def test_queue_needs_ingest_scopes(api: Api) -> None:
    assert api.get("owner", "/v1/unmatched").status_code == 403
    record = _acme_record(api)
    response = _link(api, record["id"], api.customer_id("northwind"), auth("owner", **key()))
    assert response.status_code == 403


def test_linking_a_payment_moves_its_case(api: Api) -> None:
    case_id = api.case_id("acme")
    provisional_id = api.customer_id("acme")
    target = api.customer("quillon")
    record = _acme_record(api)

    response = _link(api, record["id"], target.id)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "linked"
    assert body["linked_customer_id"] == target.id
    assert body["resolved_by"] == "svc_direct_api"

    case = api.get("admin", f"/v1/cases/{case_id}").json()
    assert case["customer"]["id"] == target.id
    assert "provisional_customer" not in case["flags"]
    assert case["owner_id"] == target.account_owner_id
    with api.session() as s:
        provisional = s.get(Customer, provisional_id)
        assert provisional is not None
        assert (provisional.status, provisional.merged_into_id) == ("merged", target.id)
        linked = s.scalars(
            select(CaseTimelineEntry).where(
                CaseTimelineEntry.case_id == case_id, CaseTimelineEntry.type == "customer_linked"
            )
        ).one()
        assert target.display_name in linked.summary
        assert linked.data["previous_customer_id"] == provisional_id
        audit = s.scalars(select(AuditEvent).where(AuditEvent.action == "unmatched.link")).one()
        assert audit.target_id == record["id"]
        assert audit.reason == "Same company, confirmed by email"
    identity = _identity(api, "stripe", "customer", ACME_STRIPE)
    assert (identity.customer_id, identity.linked_by) == (target.id, "manual")

    # The provisional customer's snapshot now answers with the customer it merged into.
    snapshot = api.get("worker", f"/v1/internal/customers/{provisional_id}/snapshot").json()
    assert snapshot["customer"]["id"] == target.id


def test_next_payment_matches_the_linked_customer(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def delivered(*_: Any) -> bool:
        return True

    monkeypatch.setattr(events_routes, "signal_with_start", delivered)
    stripe_id = f"cus_new{uuid.uuid4().hex[:10]}"
    opened = api.client.post(
        "/v1/internal/events", json=event_body(customer=stripe_id), headers=auth("gateway")
    ).json()
    assert opened["matched_by"] == "provisional"
    target = api.customer_id("northwind")
    assert _link(api, opened["unmatched_id"], target).status_code == 200

    again = api.client.post(
        "/v1/internal/events", json=event_body(customer=stripe_id), headers=auth("gateway")
    ).json()
    assert (again["customer_id"], again["matched_by"]) == (target, "identity")


def test_linking_a_fact_replays_it(api: Api) -> None:
    brightline = api.customer_id("brightline")
    record = next(r for r in _open(api) if r["record_kind"] == "fact")
    response = _link(api, record["id"], brightline)
    assert response.status_code == 200, response.text
    with api.session() as s:
        fact = s.scalars(
            select(CustomerFact).where(CustomerFact.source_ref == "zd_ticket_48390")
        ).one()
        assert fact.customer_id == brightline
        assert fact.value["open_billing_ticket"] is True
    identity = _identity(api, "zendesk", "org", "zd_org_88123")
    assert (identity.customer_id, identity.linked_by) == (brightline, "manual")


def test_link_is_idempotent_and_only_once(api: Api) -> None:
    record = _acme_record(api)
    target = api.customer_id("quillon")
    headers = auth("ingest", **key())
    first = _link(api, record["id"], target, headers)
    replay = _link(api, record["id"], target, headers)
    assert replay.status_code == 200
    assert replay.headers["idempotent-replayed"] == "true"
    assert replay.json() == first.json()

    again = _link(api, record["id"], target)
    assert again.status_code == 409
    assert again.json()["code"] == "already_resolved"


def test_link_needs_an_active_customer(api: Api) -> None:
    record = _acme_record(api)
    for customer_id in (api.customer_id("acme"), "cus_01JF3Q8Z7K2M4P6R8T0V2X4Z6B"):
        response = _link(api, record["id"], customer_id)
        assert response.status_code == 422
        assert response.json()["errors"][0]["field"] == "customer_id"
    assert (
        _link(api, "unm_01JF3Q8Z7K2M4P6R8T0V2X4Z6B", api.customer_id("quillon")).status_code == 404
    )
    with api.session() as s:
        assert s.get(UnmatchedRecord, record["id"]).status == "open"  # type: ignore[union-attr]


def test_identity_held_by_another_customer_is_a_conflict(api: Api) -> None:
    record = next(r for r in _open(api) if r["record_kind"] == "fact")
    # Someone else already has the Zendesk org the record names.
    attach = api.client.post(
        "/v1/ingest/identities",
        json={
            "records": [
                {
                    "customer_id": api.customer_id("quillon"),
                    "source": "zendesk",
                    "id_type": "org",
                    "external_id": "zd_org_88123",
                }
            ]
        },
        headers=auth("ingest", **key()),
    )
    assert attach.json()["rows_matched"] == 1
    response = _link(api, record["id"], api.customer_id("brightline"))
    assert response.status_code == 409
    assert response.json()["code"] == "identity_conflict"
    with api.session() as s:
        assert (
            s.scalar(select(CustomerFact).where(CustomerFact.source_ref == "zd_ticket_48390"))
            is None
        )


# ───────────────────────── With Temporal ─────────────────────────


def test_link_signals_context_changed(live_api: Api, temporal: TemporalHarness) -> None:
    opened = live_api.client.post(
        "/v1/internal/events",
        json=event_body(customer=f"cus_new{uuid.uuid4().hex[:10]}"),
        headers=auth("gateway"),
    ).json()
    target = live_api.customer_id("northwind")
    assert _link(live_api, opened["unmatched_id"], target).status_code == 200
    [signal] = temporal.status(opened["workflow_id"])["context_changed"]
    assert signal == {
        "customer_id": target,
        "previous_customer_id": opened["customer_id"],
        "reason": "Same company, confirmed by email",
    }
    with live_api.session() as s:
        case = s.get(Case, opened["case_id"])
        assert case is not None and case.customer_id == target
