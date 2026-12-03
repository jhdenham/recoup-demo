"""The Direct API: `POST /v1/ingest/customers`, `/identities` and `/facts`."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select

from recoup_cases import seed_data as data
from recoup_cases.models import (
    Case,
    CaseTimelineEntry,
    Customer,
    CustomerFact,
    CustomerIdentity,
    IngestBatch,
    UnmatchedRecord,
)

from .conftest import Api
from .helpers import auth, event_body, key
from .temporal_support import TemporalHarness

HERO_MATCH = {
    "source": "stripe",
    "id_type": "customer",
    "external_id": data.HERO_STRIPE_CUSTOMER_ID,
}


def _post(api: Api, kind: str, records: list[dict[str, Any]], **extra: Any):  # type: ignore[no-untyped-def]
    return api.client.post(
        f"/v1/ingest/{kind}",
        json={"records": records, **extra},
        headers=auth("ingest", **key()),
    )


def _usage_fact(active_users: int = 40, **overrides: Any) -> dict[str, Any]:
    return {
        "match": HERO_MATCH,
        "fact_type": "usage_daily",
        "as_of": datetime.now(UTC).isoformat(),
        "value": {"active_users": active_users, "last_login_at": datetime.now(UTC).isoformat()},
        "source": "product",
        "source_ref": f"usage_{uuid.uuid4().hex[:12]}",
        **overrides,
    }


def _count(api: Api, model: Any, *where: Any) -> int:
    with api.session() as s:
        return s.scalar(select(func.count()).select_from(model).where(*where)) or 0


def _snapshot_hash(api: Api, customer_id: str) -> str:
    response = api.get("worker", f"/v1/internal/customers/{customer_id}/snapshot")
    assert response.status_code == 200, response.text
    return response.json()["snapshot_hash"]


# ───────────────────────── Facts ─────────────────────────


def test_same_fact_twice_is_stored_once(api: Api) -> None:
    fact = _usage_fact()
    first = _post(api, "facts", [fact])
    assert first.status_code == 200, first.text
    batch = first.json()
    assert batch["kind"] == "api"
    assert batch["status"] == "committed"
    assert (batch["rows_in"], batch["rows_matched"], batch["rows_errored"]) == (1, 1, 0)

    # A new request (new Idempotency-Key) with the same (source, source_ref).
    second = _post(api, "facts", [fact])
    assert second.status_code == 200, second.text
    assert second.json()["id"] != batch["id"]  # one batch per call
    assert second.json()["rows_matched"] == 1  # matched, not stored again
    ref = fact["source_ref"]
    assert _count(api, CustomerFact, CustomerFact.source_ref == ref) == 1
    assert _count(api, IngestBatch) == 2


def test_idempotency_key_replays_the_batch(api: Api) -> None:
    headers = auth("ingest", **key())
    body = {"records": [_usage_fact()]}
    first = api.client.post("/v1/ingest/facts", json=body, headers=headers)
    replay = api.client.post("/v1/ingest/facts", json=body, headers=headers)
    assert replay.status_code == 200
    assert replay.headers["Idempotent-Replayed"] == "true"
    assert replay.json() == first.json()
    assert _count(api, IngestBatch) == 1


def test_ingest_needs_a_key_and_the_scope(api: Api) -> None:
    body = {"records": [_usage_fact()]}
    assert api.client.post("/v1/ingest/facts", json=body, headers=auth("ingest")).status_code == 400
    forbidden = api.client.post("/v1/ingest/facts", json=body, headers=auth("owner", **key()))
    assert forbidden.status_code == 403


def test_new_usage_fact_changes_the_snapshot_hash(api: Api) -> None:
    hero = api.customer_id("northwind")
    before = _snapshot_hash(api, hero)
    assert _post(api, "facts", [_usage_fact()]).status_code == 200
    assert _snapshot_hash(api, hero) != before


def test_values_keep_only_contract_fields(api: Api) -> None:
    usage = _usage_fact(value={"active_users": 12, "free_text": "dropped"})
    assert _post(api, "facts", [usage]).json()["rows_matched"] == 1
    with api.session() as s:
        stored = s.scalars(
            select(CustomerFact).where(CustomerFact.source_ref == usage["source_ref"])
        ).one()
    assert stored.value == {"active_users": 12}
    assert stored.customer_id == api.customer_id("northwind")


def test_ticket_text_is_never_stored(api: Api) -> None:
    ticket = {
        "match": HERO_MATCH,
        "fact_type": "support",
        "as_of": datetime.now(UTC).isoformat(),
        "value": {
            "open_billing_ticket": True,
            "category": "billing_complaint",
            "ticket_url": "https://support.example.com/tickets/1",
            "body": "Please stop charging my card, my account number is ...",
        },
        "source": "zendesk",
        "source_ref": "zd_1",
    }
    ok = {**ticket, "source_ref": "zd_2", "value": {**ticket["value"]}}
    del ok["value"]["body"]
    batch = _post(api, "facts", [ticket, ok]).json()
    assert (batch["rows_matched"], batch["rows_errored"]) == (1, 1)
    assert batch["errors"][0]["row"] == 0
    assert batch["errors"][0]["field"].startswith("value")
    assert _count(api, CustomerFact, CustomerFact.source_ref == "zd_1") == 0
    with api.session() as s:
        rows = s.scalars(select(CustomerFact.value).where(CustomerFact.source == "zendesk")).all()
    assert all("body" not in v for v in rows)


def test_bad_rows_dont_sink_the_batch(api: Api) -> None:
    records = [
        _usage_fact(),
        {**_usage_fact(), "value": {"active_users": -1}},
        {**_usage_fact(), "fact_type": "weather"},
        {k: v for k, v in _usage_fact().items() if k != "match"},  # names no customer
    ]
    batch = _post(api, "facts", records).json()
    assert (batch["rows_in"], batch["rows_matched"], batch["rows_errored"]) == (4, 1, 3)
    assert [e["row"] for e in batch["errors"]] == [1, 2, 3]


def test_unmatched_fact_goes_to_the_queue(api: Api) -> None:
    fact = _usage_fact(
        match={"source": "stripe", "id_type": "customer", "external_id": "cus_nobody"}
    )
    batch = _post(api, "facts", [fact]).json()
    assert (batch["rows_matched"], batch["rows_unmatched"]) == (0, 1)
    assert batch["match_rate"] == 0
    with api.session() as s:
        unmatched = s.scalars(
            select(UnmatchedRecord).where(UnmatchedRecord.batch_id == batch["id"])
        ).one()
    assert unmatched.record_kind == "fact"
    assert unmatched.candidate_keys == {"stripe_customer_id": "cus_nobody"}
    assert _count(api, CustomerFact, CustomerFact.source_ref == fact["source_ref"]) == 0


def test_ingest_refreshes_open_case_flags(api: Api) -> None:
    quillon = api.customer_id("quillon")
    case_id = api.case_id("quillon")
    with api.session() as s:
        assert s.get(Case, case_id).flags == ["open_billing_ticket"]  # type: ignore[union-attr]
    closed = {
        "customer_id": quillon,
        "fact_type": "support",
        "as_of": datetime.now(UTC).isoformat(),
        "value": {"open_billing_ticket": False, "category": "billing_complaint"},
        "source": "zendesk",
        "source_ref": "zd_quillon_closed",
    }
    assert _post(api, "facts", [closed]).json()["rows_matched"] == 1
    case = api.get("admin", f"/v1/cases/{case_id}").json()
    assert case["flags"] == []
    with api.session() as s:
        entry = s.scalars(
            select(CaseTimelineEntry)
            .where(CaseTimelineEntry.case_id == case_id, CaseTimelineEntry.type == "facts_changed")
            .order_by(CaseTimelineEntry.at.desc())
        ).first()
    assert entry is not None
    assert "open_billing_ticket cleared" in entry.summary


def test_seeded_cases_get_derived_flags(api: Api) -> None:
    seeded = api.get("admin", f"/v1/cases/{api.case_id('northwind')}").json()
    assert seeded["flags"] == ["repeat_late_payer", "usage_declining", "high_value"]
    # An event-only flag from the seed is kept alongside the derived ones.
    copperleaf = api.get("admin", f"/v1/cases/{api.case_id('copperleaf')}").json()
    assert copperleaf["flags"] == ["hard_decline", "repeat_late_payer"]


# ───────────────────────── Customers and identities ─────────────────────────


def test_customers_upsert_on_source_and_external_id(api: Api) -> None:
    record = {
        "external_id": "001Zz00000Z9",
        "display_name": "Zephyr Robotics",
        "segment": "managed",
        "identities": [{"source": "stripe", "id_type": "customer", "external_id": "cus_Zephyr1"}],
    }
    batch = _post(api, "customers", [record], source="crm").json()
    assert (batch["rows_matched"], batch["rows_errored"]) == (1, 0)
    with api.session() as s:
        crm = s.scalars(
            select(CustomerIdentity).where(CustomerIdentity.external_id == "001Zz00000Z9")
        ).one()
        assert (crm.source, crm.id_type, crm.linked_by) == ("crm", "account", "import")
        customer_id = crm.customer_id

    # Again, renamed: the same customer is updated, not a second one created.
    renamed = {**record, "display_name": "Zephyr Robotics Ltd", "segment": "enterprise"}
    assert _post(api, "customers", [renamed], source="crm").json()["rows_matched"] == 1
    with api.session() as s:
        customer = s.get(Customer, customer_id)
        assert customer is not None
        assert (customer.display_name, customer.segment) == ("Zephyr Robotics Ltd", "enterprise")
    assert _count(api, CustomerIdentity, CustomerIdentity.customer_id == customer_id) == 2


def test_customer_identity_owned_by_someone_else_is_an_error(api: Api) -> None:
    record = {
        "external_id": "001Zz00000Y8",
        "display_name": "Yarrow Ltd",
        "segment": "self_serve",
        "identities": [HERO_MATCH],  # Northwind's Stripe ID
    }
    batch = _post(api, "customers", [record], source="crm").json()
    assert batch["rows_errored"] == 1
    assert batch["errors"][0]["field"] == "identities.0"
    # The whole row is rolled back: no half-created customer.
    assert _count(api, Customer, Customer.display_name == "Yarrow Ltd") == 0


def test_identities_attach_or_go_unmatched(api: Api) -> None:
    hero = api.customer_id("northwind")
    records = [
        {"match": HERO_MATCH, "source": "zendesk", "id_type": "org", "external_id": "zd_org_9"},
        {"customer_id": hero, "source": "product", "id_type": "account", "external_id": "p_77"},
        {
            "match": {"source": "crm", "id_type": "account", "external_id": "001Nobody"},
            "source": "zendesk",
            "id_type": "org",
            "external_id": "zd_org_10",
        },
    ]
    batch = _post(api, "identities", records).json()
    assert (batch["rows_matched"], batch["rows_unmatched"]) == (2, 1)
    with api.session() as s:
        ours = s.scalars(
            select(CustomerIdentity.external_id).where(CustomerIdentity.customer_id == hero)
        ).all()
        unmatched = s.scalars(
            select(UnmatchedRecord).where(UnmatchedRecord.batch_id == batch["id"])
        ).one()
    assert {"zd_org_9", "p_77"} <= set(ours)
    assert unmatched.record_kind == "identity"
    # Posting the same identity again is a no-op, not an error.
    again = _post(api, "identities", records[:1]).json()
    assert (again["rows_matched"], again["rows_errored"]) == (1, 0)


def test_ingest_is_audited(api: Api) -> None:
    batch = _post(api, "facts", [_usage_fact()]).json()
    audit = api.get("admin", "/v1/audit-events?action=ingest.facts").json()
    assert [e["target"]["id"] for e in audit["data"]] == [batch["id"]]


# ───────────────────────── With Temporal ─────────────────────────


def test_ingest_signals_facts_changed(live_api: Api, temporal: TemporalHarness) -> None:
    opened = live_api.client.post(
        "/v1/internal/events", json=event_body(hard_decline=True), headers=auth("gateway")
    ).json()
    # A new case gets the event's flags and the customer's derived flags.
    case = live_api.get("admin", f"/v1/cases/{opened['case_id']}").json()
    assert case["flags"] == ["hard_decline", "repeat_late_payer", "usage_declining", "high_value"]
    fact = _usage_fact(as_of=(datetime.now(UTC) - timedelta(minutes=1)).isoformat())
    batch = _post(live_api, "facts", [fact]).json()
    assert batch["rows_matched"] == 1
    [signal] = temporal.status(opened["workflow_id"])["facts_changed"]
    assert signal["batch_id"] == batch["id"]
    assert signal["customer_id"] == live_api.customer_id("northwind")
    assert len(signal["fact_ids"]) == 1

    # A replayed fact changes nothing, so nothing is signalled.
    _post(live_api, "facts", [fact])
    assert len(temporal.status(opened["workflow_id"])["facts_changed"]) == 1
