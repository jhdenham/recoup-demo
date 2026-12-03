"""CSV roster import: `POST /v1/ingest/csv`, batch reads and `POST .../commit`.

An upload is parsed, validated and matched row by row, and stored as an `ingest_batches`
row (`kind: csv`) in `dry_run_ready`, with its counts, its first 100 row errors and the
parsed rows (in `payload`). Nothing else is written: matching only reads. A person then
commits the batch, which matches every row again (the store may have changed since the
dry run) and writes customers, identities and facts.

Each row is one CRM account. It is matched to a customer by identity first (its own
account ID, then its Stripe customer ID), then by mapping rules, the same resolver payment
events use:

- **matched**: an existing customer. Committing updates its name, segment and owner, links
  any ID it didn't have yet, and promotes it to active if it was provisional (a payment
  matched no one until the roster named it); that also resolves the open unmatched
  records of its cases.
- **new**: no customer, but the row has a Stripe customer ID, so committing creates one.
  Counted as matched, as in the mock: the roster is the source of truth for who customers
  are.
- **unmatched**: no customer and no Stripe customer ID. Committing sends the row to the
  unmatched queue, where a person can link it to a customer.
- **errored**: the row is invalid, or its IDs belong to two different customers.

`open_billing_ticket` becomes a `support` fact (with `ticket_url`, never ticket text);
left blank, no fact is written. `account_owner_email` sets the account owner when it names
a user; an unknown email is reported and leaves the owner as it was.

Prototype: the import runs inline in the request, and the batch is already
`dry_run_ready` (or `committed`) when the `202` returns. In production it runs as an
`ImportWorkflow` (one per batch, `import-{batch_id}`): validation and matching as
activities, the commit as a signal, and the console polling the batch as it does now.
"""

import csv
import hashlib
import io
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile

from recoup_shared import api_models
from recoup_shared.workflow_contract import FactsChanged

from .. import idempotency
from ..audit import record_audit
from ..auth import CurrentUser, Principal, authorize
from ..db import TENANT_ID, SessionDep
from ..ids import new_id
from ..matching import SourceRecord, match_existing
from ..models import Case, Customer, IngestBatch, UnmatchedRecord
from ..pagination import DEFAULT_LIMIT, MAX_LIMIT, paginate
from ..problems import ProblemError, request_id_of
from ..serialize import batch_model
from ..timeline import CASE_API_ACTOR, append
from .ingest import (
    RowError,
    Tally,
    add_unmatched,
    fact_value,
    link_identity,
    live_customer,
    lock_key,
    owner_by_email,
    refresh_open_cases,
    signal_facts_changed_all,
    store_fact,
)

router = APIRouter(dependencies=[Depends(authorize)])

Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT)]

MAX_BYTES = 20 * 1024 * 1024
REQUIRED_COLUMNS = ("external_id", "display_name", "segment")
COLUMNS = (
    *REQUIRED_COLUMNS,
    "source",
    "account_owner_email",
    "stripe_customer_id",
    "open_billing_ticket",
    "ticket_url",
)
DEFAULT_SOURCE = "csv"
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_SEGMENTS = ", ".join(s.value for s in api_models.Segment)


# ───────────────────────────── Parsing and validation ─────────────────────────────


def parse_csv(text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The file's rows (known columns, trimmed, plus `row`: the line number, header = 1)
    and any header errors (missing required columns, reported against row 1)."""
    reader = csv.DictReader(io.StringIO(text))
    header = [h.strip() for h in reader.fieldnames or []]
    reader.fieldnames = header
    errors = [
        {"row": 1, "field": col, "message": "missing column"}
        for col in REQUIRED_COLUMNS
        if col not in header
    ]
    rows = []
    for number, raw in enumerate(reader, start=2):
        row: dict[str, Any] = {col: (raw.get(col) or "").strip() for col in COLUMNS}
        if not any(row.values()):
            continue  # a blank line
        row["row"] = number
        rows.append(row)
    return rows, errors


@dataclass(frozen=True)
class RosterRow:
    row: int
    external_id: str
    source: str
    display_name: str
    segment: str
    account_owner_email: str | None
    stripe_customer_id: str | None
    support: dict[str, Any] | None  # the support fact's value, if the row says

    def account_record(self) -> SourceRecord:
        return SourceRecord(
            source=self.source,
            id_type="account",
            external_id=self.external_id,
            fields={"external_id": self.external_id, "display_name": self.display_name},
            record_kind="customer",
            summary=self.summary(),
        )

    def summary(self) -> str:
        return (
            f"Roster row {self.row}: {self.display_name} ({self.source} account {self.external_id})"
        )


def validate_row(raw: dict[str, Any]) -> tuple[RosterRow | None, list[tuple[str, str]]]:
    """The row as a `RosterRow`, or None and its `(field, message)` errors."""
    errors: list[tuple[str, str]] = []
    if not raw["external_id"]:
        errors.append(("external_id", "required"))
    if not raw["display_name"]:
        errors.append(("display_name", "required"))
    if raw["segment"] not in {s.value for s in api_models.Segment}:
        errors.append(("segment", f"'{raw['segment']}' is not one of {_SEGMENTS}"))
    source = raw["source"] or DEFAULT_SOURCE
    if source not in {s.value for s in api_models.Source}:
        errors.append(("source", f"'{source}' is not a known source"))
    email = raw["account_owner_email"]
    if email and not _EMAIL.match(email):
        errors.append(("account_owner_email", "not a valid email"))
    ticket = raw["open_billing_ticket"].lower()
    support = None
    if ticket not in ("true", "false", ""):
        errors.append(("open_billing_ticket", "must be true or false"))
    elif ticket:
        value: dict[str, Any] = {"open_billing_ticket": ticket == "true"}
        if ticket == "true":
            value["category"] = "billing_complaint"
            if raw["ticket_url"]:
                value["ticket_url"] = raw["ticket_url"]
        try:
            support = fact_value("support", value)
        except RowError as exc:
            errors.append(("ticket_url" if "ticket_url" in exc.field else exc.field, exc.message))
    if errors:
        return None, errors
    return (
        RosterRow(
            row=raw["row"],
            external_id=raw["external_id"],
            source=source,
            display_name=raw["display_name"],
            segment=raw["segment"],
            account_owner_email=email or None,
            stripe_customer_id=raw["stripe_customer_id"] or None,
            support=support,
        ),
        [],
    )


def match_row(session: Session, row: RosterRow) -> tuple[str, Customer | None]:
    """`("matched", customer)`, `("new", None)` or `("unmatched", None)`. Reads only.

    Raises `RowError` if the row's account and Stripe IDs belong to different customers.
    """
    by_account, _ = match_existing(session, row.account_record())
    by_account = live_customer(session, by_account)
    by_stripe = None
    if row.stripe_customer_id:
        stripe = SourceRecord(
            source="stripe",
            id_type="customer",
            external_id=row.stripe_customer_id,
            fields={},
            record_kind="customer",
            summary=row.summary(),
        )
        found, _ = match_existing(session, stripe)
        by_stripe = live_customer(session, found)
    if by_account and by_stripe and by_account.id != by_stripe.id:
        raise RowError(
            "stripe_customer_id",
            f"{row.source} account {row.external_id} is customer {by_account.id}, but Stripe "
            f"customer {row.stripe_customer_id} is customer {by_stripe.id}",
        )
    customer = by_account or by_stripe
    if customer is not None:
        return "matched", customer
    return ("new" if row.stripe_customer_id else "unmatched"), None


# ───────────────────────────── Dry run and commit ─────────────────────────────


def _rows(batch: IngestBatch) -> list[dict[str, Any]]:
    return list((batch.payload or {}).get("rows", []))


def _header_errors(batch: IngestBatch) -> list[dict[str, Any]]:
    return list((batch.payload or {}).get("header_errors", []))


def _store_tally(batch: IngestBatch, tally: Tally, rows_in: int) -> None:
    batch.rows_in = rows_in
    batch.rows_matched, batch.rows_unmatched = tally.matched, tally.unmatched
    batch.rows_errored = tally.errored
    resolved = tally.matched + tally.unmatched
    batch.match_rate = round(tally.matched / resolved, 4) if resolved else None
    batch.errors = (_header_errors(batch) + tally.errors)[:100]


def dry_run(session: Session, batch: IngestBatch) -> None:
    """Validate and match every row; store the counts. Writes nothing but the batch."""
    tally = Tally()
    rows = _rows(batch)
    for raw in rows:
        row, errors = validate_row(raw)
        if row is None:
            tally.errored += 1
            for field, message in errors:
                tally.error(raw["row"], field, message, counts=False)
            continue
        try:
            outcome, _ = match_row(session, row)
        except RowError as exc:
            tally.error(row.row, exc.field, exc.message)
            continue
        if outcome == "unmatched":
            tally.unmatched += 1
        else:
            tally.matched += 1
    _store_tally(batch, tally, len(rows))
    batch.status = "dry_run_ready"


@dataclass
class CommitResult:
    tally: Tally
    promoted: list[Customer]  # provisional customers the roster confirmed


def commit_row(
    session: Session,
    row: RosterRow,
    batch_id: str | None,
    tally: Tally,
    *,
    customer: Customer | None = None,
    linked_by: str = "import",
) -> tuple[Customer | None, bool]:
    """Write one valid row. With `customer`, the row is written to them (a person linked
    it) instead of being matched. Returns the customer (None if the row went unmatched)
    and whether the row promoted them from provisional."""
    lock_key(session, row.source, "account", row.external_id)
    if row.stripe_customer_id:
        lock_key(session, "stripe", "customer", row.stripe_customer_id)
    now = datetime.now(UTC)
    if customer is None:
        outcome, customer = match_row(session, row)
        if outcome == "unmatched":
            add_unmatched(
                session,
                source=DEFAULT_SOURCE,
                kind="customer",
                keys={
                    f"{row.source}_account_id": row.external_id,
                    "display_name": row.display_name,
                },
                summary=f"{row.summary()}: no customer matches, and the row has no Stripe "
                "customer ID",
                record=_raw(row),
                batch_id=batch_id,
            )
            tally.unmatched += 1
            return None, False
    changed = promoted = False
    if customer is None:  # new
        customer = Customer(
            id=new_id("cus", now),
            tenant_id=TENANT_ID,
            display_name=row.display_name,
            segment=row.segment,
            account_owner_id=None,
            status="active",
            created_at=now,
            updated_at=now,
        )
        session.add(customer)
        session.flush()
        changed = True
    else:
        if customer.status == "provisional":
            customer.status = "active"
            changed = promoted = True
        if customer.segment != row.segment:  # the segment picks the policy terms
            customer.segment = row.segment
            changed = True
        if changed or customer.display_name != row.display_name:
            customer.display_name = row.display_name
            customer.updated_at = now
    link_identity(
        session,
        customer,
        row.source,
        "account",
        row.external_id,
        batch_id,
        "external_id",
        linked_by,
    )
    if row.stripe_customer_id:
        link_identity(
            session,
            customer,
            "stripe",
            "customer",
            row.stripe_customer_id,
            batch_id,
            "stripe_customer_id",
            linked_by,
        )
    if row.account_owner_email:
        owner = owner_by_email(session, row.account_owner_email)
        if owner is None:
            tally.error(
                row.row,
                "account_owner_email",
                f"No user with email {row.account_owner_email}; owner left unchanged",
                counts=False,
            )
        elif customer.account_owner_id != owner.id:
            customer.account_owner_id = owner.id
            customer.updated_at = now
    fact_id = None
    if row.support is not None:
        fact_id = store_fact(
            session,
            customer_id=customer.id,
            fact_type="support",
            as_of=now,
            value=row.support,
            source=DEFAULT_SOURCE,
            source_ref=f"{batch_id}:{row.row}" if batch_id else f"roster:{row.external_id}",
            batch_id=batch_id,
        )
    if changed or fact_id:
        tally.changed_customer(customer.id, fact_id)
    tally.matched += 1
    return customer, promoted


def _raw(row: RosterRow) -> dict[str, Any]:
    """The row as stored for the unmatched queue: what `validate_row` reads back."""
    support = row.support or {}
    ticket = support.get("open_billing_ticket")
    return {
        "row": row.row,
        "external_id": row.external_id,
        "source": row.source,
        "display_name": row.display_name,
        "segment": row.segment,
        "account_owner_email": row.account_owner_email or "",
        "stripe_customer_id": row.stripe_customer_id or "",
        "open_billing_ticket": "" if ticket is None else str(ticket).lower(),
        "ticket_url": support.get("ticket_url") or "",
    }


def commit(session: Session, batch: IngestBatch) -> CommitResult:
    """Write every valid row, each in a savepoint so one bad row doesn't sink the rest."""
    tally = Tally()
    promoted: dict[str, Customer] = {}
    rows = _rows(batch)
    for raw in rows:
        row, errors = validate_row(raw)
        if row is None:
            tally.errored += 1
            for field, message in errors:
                tally.error(raw["row"], field, message, counts=False)
            continue
        savepoint = session.begin_nested()
        try:
            customer, was_provisional = commit_row(session, row, batch.id, tally)
            savepoint.commit()
        except RowError as exc:
            savepoint.rollback()
            tally.error(row.row, exc.field, exc.message)
            continue
        if customer is not None and was_provisional:
            promoted[customer.id] = customer
    _store_tally(batch, tally, len(rows))
    return CommitResult(tally, list(promoted.values()))


def resolve_promoted(
    session: Session, promoted: list[Customer], batch: IngestBatch, user: Principal
) -> None:
    """A roster confirmed these provisional customers: their cases' open unmatched records
    are resolved, and each case's timeline says so."""
    now = datetime.now(UTC)
    for customer in promoted:
        records = session.scalars(
            select(UnmatchedRecord)
            .join(Case, Case.id == UnmatchedRecord.case_id)
            .where(
                UnmatchedRecord.tenant_id == TENANT_ID,
                UnmatchedRecord.status == "open",
                Case.customer_id == customer.id,
            )
            .order_by(UnmatchedRecord.created_at, UnmatchedRecord.id)
        ).all()
        for record in records:
            record.status = "linked"
            record.linked_customer_id = customer.id
            record.resolved_by = user.id
            record.resolved_at = now
            case = session.get(Case, record.case_id)
            assert case is not None
            if case.owner_id is None and customer.account_owner_id:
                case.owner_id = customer.account_owner_id
            append(
                session,
                case,
                [
                    (
                        "customer_linked",
                        f"Customer confirmed as {customer.display_name} by roster import "
                        f"{batch.id}",
                        CASE_API_ACTOR,
                        {
                            "customer_id": customer.id,
                            "batch_id": batch.id,
                            "unmatched_id": record.id,
                        },
                    )
                ],
            )


def _commit_batch(
    session: Session, batch: IngestBatch, user: Principal
) -> list[tuple[str, FactsChanged]]:
    batch.status = "committing"
    result = commit(session, batch)
    resolve_promoted(session, result.promoted, batch, user)
    to_signal = refresh_open_cases(session, result.tally, batch.id)
    batch.status = "committed"
    batch.committed_at = datetime.now(UTC)
    session.flush()
    return to_signal


def _counts(batch: IngestBatch) -> dict[str, Any]:
    return {
        "rows_in": batch.rows_in,
        "rows_matched": batch.rows_matched,
        "rows_unmatched": batch.rows_unmatched,
        "rows_errored": batch.rows_errored,
    }


# ───────────────────────────── Routes ─────────────────────────────


@router.post("/v1/ingest/csv", status_code=202)
async def upload_csv(request: Request, user: CurrentUser, session: SessionDep) -> JSONResponse:
    key = idempotency.key_from_header(request)
    form = await request.form(max_files=1, max_fields=10)
    upload = form.get("file")
    if not isinstance(upload, UploadFile):
        raise ProblemError(
            400, "bad_request", "Missing file", "Send the CSV as multipart field 'file'."
        )
    content = await upload.read(MAX_BYTES + 1)
    if len(content) > MAX_BYTES:
        raise ProblemError(413, "too_large", "File larger than 20 MB")
    dry = str(form.get("dry_run") or "true").lower() != "false"
    return await run_in_threadpool(
        _upload, request, user, session, key, upload.filename, content, dry
    )


def _upload(
    request: Request,
    user: Principal,
    session: Session,
    key: str,
    filename: str | None,
    content: bytes,
    dry: bool,
) -> JSONResponse:
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ProblemError(400, "bad_request", "Not a UTF-8 CSV file") from exc
    claim = idempotency.begin(
        session,
        client_id=user.id,
        key=key,
        method="POST",
        path=request.url.path,
        fingerprint=idempotency.request_fingerprint(
            "POST",
            request.url.path,
            {
                "filename": filename,
                "sha256": hashlib.sha256(content).hexdigest(),
                "dry_run": dry,
            },
        ),
    )
    if isinstance(claim, JSONResponse):
        return claim

    rows, header_errors = parse_csv(text)
    now = datetime.now(UTC)
    batch = IngestBatch(
        id=new_id("bat", now),
        tenant_id=TENANT_ID,
        kind="csv",
        status="validating",
        dry_run=dry,
        filename=(filename or "")[:300] or None,
        payload={"rows": rows, "header_errors": header_errors},
        created_by=user.actor().model_dump(mode="json"),
        idempotency_key=claim.key,
        created_at=now,
    )
    session.add(batch)
    session.flush()
    dry_run(session, batch)
    record_audit(
        session,
        actor=user,
        action="ingest.csv.upload",
        target_type="batch",
        target_id=batch.id,
        request_id=request_id_of(request),
        after={"filename": batch.filename, "dry_run": dry, **_counts(batch)},
    )
    to_signal: list[tuple[str, FactsChanged]] = []
    if not dry:
        to_signal = _commit_batch(session, batch, user)
        _audit_commit(session, request, user, batch)
    result = batch_model(batch).model_dump(mode="json")
    idempotency.finish(session, claim, 202, result)
    session.commit()

    signal_facts_changed_all(request, to_signal)
    return JSONResponse(
        result, status_code=202, headers={"Location": f"/v1/ingest/batches/{batch.id}"}
    )


def _audit_commit(session: Session, request: Request, user: Principal, batch: IngestBatch) -> None:
    record_audit(
        session,
        actor=user,
        action="ingest.batch.commit",
        target_type="batch",
        target_id=batch.id,
        request_id=request_id_of(request),
        before={"status": "dry_run_ready"},
        after={"status": batch.status, **_counts(batch)},
    )


def _batch_or_404(session: Session, batch_id: str, *, lock: bool = False) -> IngestBatch:
    batch = session.get(IngestBatch, batch_id, with_for_update=lock)
    if batch is None or batch.tenant_id != TENANT_ID:
        raise ProblemError(404, title="Batch not found")
    return batch


@router.get("/v1/ingest/batches")
def list_batches(
    user: CurrentUser,
    session: SessionDep,
    status: api_models.BatchStatus | None = None,
    kind: api_models.BatchKind | None = None,
    limit: Limit = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> dict[str, Any]:
    stmt = select(IngestBatch).where(IngestBatch.tenant_id == TENANT_ID)
    if status is not None:
        stmt = stmt.where(IngestBatch.status == status)
    if kind is not None:
        stmt = stmt.where(IngestBatch.kind == kind)
    stmt = stmt.order_by(IngestBatch.created_at.desc(), IngestBatch.id.desc())
    return paginate(session, stmt, limit=limit, cursor=cursor, convert=batch_model)


@router.get("/v1/ingest/batches/{batch_id}")
def get_batch(batch_id: str, user: CurrentUser, session: SessionDep) -> api_models.Batch:
    return batch_model(_batch_or_404(session, batch_id))


@router.post("/v1/ingest/batches/{batch_id}/commit", status_code=202)
def commit_batch(
    batch_id: str, request: Request, user: CurrentUser, session: SessionDep
) -> JSONResponse:
    claim = idempotency.begin(
        session,
        client_id=user.id,
        key=idempotency.key_from_header(request),
        method="POST",
        path=request.url.path,
        fingerprint=idempotency.request_fingerprint("POST", request.url.path, {}),
    )
    if isinstance(claim, JSONResponse):
        return claim
    batch = _batch_or_404(session, batch_id, lock=True)
    if batch.kind != "csv" or batch.status != "dry_run_ready":
        raise ProblemError(
            409,
            "batch_not_ready",
            "Batch can't be committed",
            f"The batch is {batch.status}."
            if batch.kind == "csv"
            else f"A {batch.kind} batch is committed when it's ingested.",
        )
    to_signal = _commit_batch(session, batch, user)
    _audit_commit(session, request, user, batch)
    result = batch_model(batch).model_dump(mode="json")
    idempotency.finish(session, claim, 202, result)
    session.commit()

    signal_facts_changed_all(request, to_signal)
    return JSONResponse(result, status_code=202)
