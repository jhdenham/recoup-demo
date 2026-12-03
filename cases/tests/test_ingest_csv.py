"""CSV roster import: `POST /v1/ingest/csv`, batch reads and `POST .../commit`."""

from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from recoup_cases.models import (
    AuditEvent,
    Case,
    Customer,
    CustomerFact,
    CustomerIdentity,
    UnmatchedRecord,
)
from recoup_cases.routes.ingest_csv import parse_csv, validate_row

from .conftest import Api
from .helpers import auth, key

SAMPLE = Path(__file__).resolve().parents[2] / "console" / "public" / "sample-roster.csv"
HEADER = (
    "external_id,source,display_name,segment,account_owner_email,stripe_customer_id,"
    "open_billing_ticket,ticket_url"
)


def _upload(
    api: Api,
    content: bytes,
    *,
    dry_run: bool = True,
    headers: dict[str, str] | None = None,
    filename: str = "roster.csv",
):  # type: ignore[no-untyped-def]
    return api.client.post(
        "/v1/ingest/csv",
        files={"file": (filename, content, "text/csv")},
        data={"dry_run": str(dry_run).lower()},
        headers=headers or auth("ingest", **key()),
    )


def _commit(api: Api, batch_id: str, headers: dict[str, str] | None = None):  # type: ignore[no-untyped-def]
    return api.client.post(
        f"/v1/ingest/batches/{batch_id}/commit", headers=headers or auth("ingest", **key())
    )


def _counts(api: Api) -> dict[str, int]:
    with api.session() as s:
        return {
            m.__tablename__: s.scalar(select(func.count()).select_from(m)) or 0
            for m in (Customer, CustomerIdentity, CustomerFact, UnmatchedRecord)
        }


def _by_name(api: Api, name: str) -> Customer:
    with api.session() as s:
        return s.scalars(select(Customer).where(Customer.display_name == name)).one()


def _identities(api: Api, customer_id: str) -> set[tuple[str, str, str]]:
    with api.session() as s:
        rows = s.scalars(
            select(CustomerIdentity).where(CustomerIdentity.customer_id == customer_id)
        )
        return {(i.source, i.id_type, i.external_id) for i in rows}


def _csv(*rows: str) -> bytes:
    return "\n".join((HEADER, *rows)).encode()


# ───────────────────────── Parsing ─────────────────────────


def test_parse_reports_missing_columns_and_skips_blank_lines() -> None:
    rows, errors = parse_csv("external_id,segment\r\n001A,managed\r\n\r\n,\r\n")
    assert errors == [{"row": 1, "field": "display_name", "message": "missing column"}]
    assert [r["row"] for r in rows] == [2]
    assert rows[0]["display_name"] == ""


def test_validate_row_errors() -> None:
    rows, _ = parse_csv(
        "\n".join(
            (
                HEADER,
                ",nowhere,,huge,not-an-email,,maybe,",
                "001A,crm,Acme,managed,a@example.com,cus_1,true,not a url",
            )
        )
    )
    row, errors = validate_row(rows[0])
    assert row is None
    assert {f for f, _ in errors} == {
        "external_id",
        "display_name",
        "segment",
        "source",
        "account_owner_email",
        "open_billing_ticket",
    }
    row, errors = validate_row(rows[1])
    assert row is None and [f for f, _ in errors] == ["ticket_url"]


# ───────────────────────── Dry run ─────────────────────────


def test_sample_roster_dry_run_writes_nothing(api: Api) -> None:
    before = _counts(api)
    response = _upload(api, SAMPLE.read_bytes(), filename="sample-roster.csv")
    assert response.status_code == 202, response.text
    batch = response.json()
    assert response.headers["location"] == f"/v1/ingest/batches/{batch['id']}"
    assert batch["kind"] == "csv" and batch["status"] == "dry_run_ready"
    assert batch["dry_run"] is True and batch["filename"] == "sample-roster.csv"
    # Northwind and Brightline by CRM account, Acme by its (provisional) Stripe ID, and
    # Wrenfield new with a Stripe ID; Tessellate has neither. Vantage Grove's segment, `smb`,
    # isn't one (the sample has a bad row on purpose).
    assert (batch["rows_in"], batch["rows_matched"], batch["rows_unmatched"]) == (6, 4, 1)
    assert batch["rows_errored"] == 1
    assert [(e["row"], e["field"]) for e in batch["errors"]] == [(6, "segment")]
    assert batch["match_rate"] == 0.8
    assert _counts(api) == before

    got = api.get("ingest", f"/v1/ingest/batches/{batch['id']}")
    assert got.status_code == 200 and got.json() == batch
    listed = api.get("ingest", "/v1/ingest/batches", params={"kind": "csv"}).json()["data"]
    assert [b["id"] for b in listed] == [batch["id"]]


def test_dry_run_reports_row_errors(api: Api) -> None:
    northwind_crm = "001Nw00000A1"
    brightline_stripe = "cus_Qx81BrHl22kd"
    content = _csv(
        "001X1,crm,Bad Segment Co,huge,,cus_x1,,",
        # Northwind's CRM account with Brightline's Stripe customer: two different customers.
        f"{northwind_crm},crm,Northwind Analytics,enterprise,,{brightline_stripe},false,",
        "001X3,crm,Fine Co,self_serve,,cus_x3,false,",
    )
    batch = _upload(api, content).json()
    assert (batch["rows_matched"], batch["rows_unmatched"], batch["rows_errored"]) == (1, 0, 2)
    assert [(e["row"], e["field"]) for e in batch["errors"]] == [
        (2, "segment"),
        (3, "stripe_customer_id"),
    ]


def test_upload_needs_a_file_a_key_and_the_scope(api: Api) -> None:
    no_file = api.client.post(
        "/v1/ingest/csv", data={"dry_run": "true"}, headers=auth("ingest", **key())
    )
    assert no_file.status_code == 400
    assert _upload(api, SAMPLE.read_bytes(), headers=auth("ingest")).status_code == 400
    assert _upload(api, SAMPLE.read_bytes(), headers=auth("owner", **key())).status_code == 403
    assert _upload(api, b"\xff\xfe\x00bad").status_code == 400


def test_upload_is_idempotent(api: Api) -> None:
    headers = auth("ingest", **key())
    first = _upload(api, SAMPLE.read_bytes(), headers=headers)
    replay = _upload(api, SAMPLE.read_bytes(), headers=headers)
    assert replay.status_code == 202
    assert replay.headers["idempotent-replayed"] == "true"
    assert replay.json()["id"] == first.json()["id"]
    other = _upload(api, _csv("001X3,crm,Fine Co,smb,,cus_x3,false,"), headers=headers)
    assert other.status_code == 409


# ───────────────────────── Commit ─────────────────────────


def test_commit_writes_customers_identities_and_facts(api: Api) -> None:
    acme_case = api.case_id("acme")
    batch = _upload(api, SAMPLE.read_bytes()).json()
    response = _commit(api, batch["id"])
    assert response.status_code == 202, response.text
    committed = response.json()
    assert committed["status"] == "committed" and committed["committed_at"]
    assert (committed["rows_matched"], committed["rows_unmatched"]) == (4, 1)
    assert committed["rows_errored"] == 1
    assert api.get("ingest", f"/v1/ingest/batches/{batch['id']}").json() == committed

    # New customers, with both IDs and the owner the roster names.
    wrenfield = _by_name(api, "Wrenfield Partners")
    assert (wrenfield.segment, wrenfield.status, wrenfield.account_owner_id) == (
        "enterprise",
        "active",
        "usr_owner_marco",
    )
    assert _identities(api, wrenfield.id) == {
        ("crm", "account", "001Wr00000K1"),
        ("stripe", "customer", "cus_Qx81WrPt27nn"),
    }
    with api.session() as s:  # the invalid row wrote nothing
        assert s.scalar(select(Customer).where(Customer.display_name == "Vantage Grove")) is None
    # The open billing ticket is a support fact with its link, and nothing else.
    with api.session() as s:
        fact = s.scalars(
            select(CustomerFact).where(
                CustomerFact.customer_id == api.customer_id("brightline"),
                CustomerFact.batch_id == batch["id"],
            )
        ).one()
        assert fact.fact_type == "support" and fact.source == "csv"
        assert fact.value == {
            "open_billing_ticket": True,
            "category": "billing_complaint",
            "ticket_url": "https://support.example.com/tickets/48311",
        }

    # Acme's provisional customer is confirmed: active, renamed, and its case's unmatched
    # payment is resolved.
    acme = api.customer("acme")
    assert (acme.display_name, acme.status) == ("Acme Labs", "active")
    assert ("crm", "account", "001Al00000G7") in _identities(api, acme.id)
    case = api.get("admin", f"/v1/cases/{acme_case}").json()
    assert "provisional_customer" not in case["flags"]
    assert case["owner_id"] == "usr_owner_dana"
    with api.session() as s:
        payment = s.scalars(
            select(UnmatchedRecord).where(UnmatchedRecord.case_id == acme_case)
        ).one()
        assert (payment.status, payment.linked_customer_id) == ("linked", acme.id)
        # Tessellate is in the queue, ready to link.
        row = s.scalars(
            select(UnmatchedRecord).where(UnmatchedRecord.batch_id == batch["id"])
        ).one()
        assert (row.source, row.record_kind, row.status) == ("csv", "customer", "open")
        assert row.candidate_keys == {
            "crm_account_id": "001Ts00000H8",
            "display_name": "Tessellate Inc",
        }
        actions = set(
            s.scalars(select(AuditEvent.action).where(AuditEvent.target_id == batch["id"]))
        )
        assert actions == {"ingest.csv.upload", "ingest.batch.commit"}
        assert s.get(Case, acme_case) is not None


def test_commit_twice_is_409_and_replays_by_key(api: Api) -> None:
    batch = _upload(api, SAMPLE.read_bytes()).json()
    headers = auth("ingest", **key())
    first = _commit(api, batch["id"], headers)
    assert _commit(api, batch["id"], headers).json() == first.json()
    again = _commit(api, batch["id"])
    assert again.status_code == 409
    assert again.json()["code"] == "batch_not_ready"
    assert _commit(api, "bat_01JF3Q5V7X9Z1B3D5F7H9K1M3P").status_code == 404


def test_upload_without_dry_run_commits_at_once(api: Api) -> None:
    batch = _upload(api, SAMPLE.read_bytes(), dry_run=False).json()
    assert batch["status"] == "committed" and batch["dry_run"] is False
    assert _by_name(api, "Wrenfield Partners").segment == "enterprise"


def test_recommitting_the_same_roster_adds_nothing_new(api: Api) -> None:
    _upload(api, SAMPLE.read_bytes(), dry_run=False)
    with api.session() as s:
        customers = s.scalar(select(func.count()).select_from(Customer))
    second = _upload(api, SAMPLE.read_bytes(), dry_run=False).json()
    # Everything with a Stripe ID now matches by identity; Tessellate is unmatched again.
    assert (second["rows_matched"], second["rows_unmatched"], second["rows_errored"]) == (4, 1, 1)
    with api.session() as s:
        assert s.scalar(select(func.count()).select_from(Customer)) == customers


def test_linking_a_roster_row_writes_it_to_the_customer(api: Api) -> None:
    batch = _upload(api, SAMPLE.read_bytes(), dry_run=False).json()
    record: dict[str, Any] = next(
        r
        for r in api.get("ingest", "/v1/unmatched", params={"status": "open"}).json()["data"]
        if r["batch_id"] == batch["id"]
    )
    quillon = api.customer_id("quillon")
    response = api.client.post(
        f"/v1/unmatched/{record['id']}/link",
        json={"customer_id": quillon},
        headers=auth("ingest", **key()),
    )
    assert response.status_code == 200, response.text
    with api.session() as s:
        identity = s.scalars(
            select(CustomerIdentity).where(CustomerIdentity.external_id == "001Ts00000H8")
        ).one()
        assert (identity.customer_id, identity.linked_by) == (quillon, "manual")
        customer = s.get(Customer, quillon)
        assert customer is not None
        assert (customer.display_name, customer.account_owner_id) == (
            "Tessellate Inc",
            "usr_owner_marco",
        )
