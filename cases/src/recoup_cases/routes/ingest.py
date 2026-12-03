"""The Direct API: `POST /v1/ingest/customers`, `/identities` and `/facts`.

Each call is one `ingest_batches` row (`kind: api`, committed at once) that counts its rows
as matched, unmatched or errored. Rows are validated one by one, so one bad row is reported
in the batch's `errors` and doesn't sink the rest.

- **Customers** upsert on (`source`, `external_id`): the record's ID is an identity, and the
  customer it resolves to is updated, or created if there is none.
- **Identities** attach an outside ID to a customer named by `customer_id` or by an identity
  they already have. Records that resolve to no one go to the unmatched queue.
- **Facts** are append-only and unique on (`source`, `source_ref`): a replayed fact is
  matched but not stored again. Values keep only the contract's fields for their type, and
  a support fact with anything beyond category, date and link is refused, so ticket text
  is never stored.

When an ingest changes what a customer's snapshot says (new facts, or a new segment), every
open case of that customer gets its `flags` recomputed under its pinned policy, and, after
the commit, a `facts_changed` signal to its workflow. A signal that can't be delivered is
logged, not fatal: the facts are stored, and the workflow reads them on its next snapshot.
"""

import logging
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Annotated, Any

import anyio.from_thread
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from recoup_shared import api_models
from recoup_shared.workflow_contract import FactsChanged

from .. import idempotency
from ..audit import record_audit
from ..auth import CurrentUser, Principal, authorize
from ..case_flags import refresh_case_flags
from ..db import TENANT_ID, SessionDep
from ..ids import new_id
from ..matching import find_identity
from ..models import (
    Case,
    Customer,
    CustomerFact,
    CustomerIdentity,
    IngestBatch,
    UnmatchedRecord,
    User,
)
from ..problems import request_id_of
from ..serialize import batch_model
from ..temporal import TemporalUnavailable, signal_facts_changed

log = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(authorize)])

Records = Annotated[list[dict[str, Any]], Field(min_length=1, max_length=1000)]

# The value model for each fact type: what a fact may hold.
VALUE_MODELS: dict[str, type[BaseModel]] = {
    "payment": api_models.PaymentFactValue,
    "support": api_models.SupportFactValue,
    "usage_daily": api_models.UsageDailyFactValue,
    "account": api_models.AccountFactValue,
}


class CustomersBody(BaseModel):
    source: api_models.Source = api_models.Source.api
    records: Records


class RecordsBody(BaseModel):
    records: Records


class RowError(Exception):
    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.message = message


class Tally:
    """A batch's row counts and errors, and the customers whose snapshot it changed."""

    def __init__(self) -> None:
        self.matched = self.unmatched = self.errored = 0
        self.errors: list[dict[str, Any]] = []
        self.changed: dict[str, list[str]] = {}  # customer_id -> new fact IDs

    def error(self, row: int, field: str, message: str, *, counts: bool = True) -> None:
        if counts:
            self.errored += 1
        self.errors.append({"row": row, "field": field, "message": message})

    def changed_customer(self, customer_id: str, fact_id: str | None = None) -> None:
        ids = self.changed.setdefault(customer_id, [])
        if fact_id:
            ids.append(fact_id)


def validation_error(exc: ValidationError, prefix: str = "") -> RowError:
    first = exc.errors()[0]
    loc = ".".join(str(p) for p in first["loc"])
    field = f"{prefix}.{loc}" if prefix and loc else (prefix or loc or "record")
    return RowError(field, first["msg"])


def lock_key(session: Session, *parts: str) -> None:
    """Serialize concurrent writers of the same outside ID (as customer matching does)."""
    key = ":".join((TENANT_ID, *parts))
    session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))


def live_customer(session: Session, customer: Customer | None) -> Customer | None:
    """Follow merges, so data for a merged-away customer lands on the survivor."""
    seen = set()
    while customer is not None and customer.merged_into_id and customer.id not in seen:
        seen.add(customer.id)
        customer = session.get(Customer, customer.merged_into_id)
    return customer


def target_customer(
    session: Session, customer_id: str | None, match: Any | None
) -> tuple[Customer | None, dict[str, str]]:
    """The customer a record names, and the keys it named them by (for the unmatched queue)."""
    if customer_id:
        customer = session.get(Customer, customer_id)
        if customer is not None and customer.tenant_id != TENANT_ID:
            customer = None
        return live_customer(session, customer), {"customer_id": customer_id}
    if match is not None:
        source, id_type = match.source.value, match.id_type.value
        identity = find_identity(session, source, id_type, match.external_id)
        customer = session.get(Customer, identity.customer_id) if identity else None
        return live_customer(session, customer), {f"{source}_{id_type}_id": match.external_id}
    raise RowError("customer_id", "Name the customer by customer_id or match")


def add_unmatched(
    session: Session,
    *,
    source: str,
    kind: str,
    keys: dict[str, str],
    summary: str,
    record: dict[str, Any],
    batch_id: str | None,
) -> None:
    session.add(
        UnmatchedRecord(
            id=new_id("unm"),
            tenant_id=TENANT_ID,
            source=source,
            record_kind=kind,
            candidate_keys=keys,
            summary=summary,
            payload=record,  # kept so linking can replay it
            status="open",
            batch_id=batch_id,
            created_at=datetime.now(UTC),
        )
    )


def link_identity(
    session: Session,
    customer: Customer,
    source: str,
    id_type: str,
    external_id: str,
    batch_id: str | None,
    field: str,
    linked_by: str = "import",
) -> None:
    """Attach an outside ID to `customer`. A no-op if it's already theirs."""
    lock_key(session, source, id_type, external_id)
    existing = find_identity(session, source, id_type, external_id)
    if existing is not None:
        if existing.customer_id != customer.id:
            raise RowError(
                field,
                f"{source} {id_type} {external_id} already belongs to customer "
                f"{existing.customer_id}",
            )
        return
    session.add(
        CustomerIdentity(
            id=new_id("idn"),
            tenant_id=TENANT_ID,
            customer_id=customer.id,
            source=source,
            id_type=id_type,
            external_id=external_id,
            linked_by=linked_by,
            batch_id=batch_id,
        )
    )
    session.flush()


def owner_by_email(session: Session, email: str) -> User | None:
    """The user a roster's `account_owner_email` names (case-insensitive), if any."""
    return session.scalar(
        select(User).where(User.tenant_id == TENANT_ID, func.lower(User.email) == email.lower())
    )


def _ingest(
    kind: str,
    body: BaseModel,
    request: Request,
    user: Principal,
    session: Session,
    rows: Iterable[tuple[int, dict[str, Any]]],
    handle: Callable[[Session, int, dict[str, Any], str | None, Tally], None],
) -> JSONResponse:
    """The shared shape of an ingest call: claim the key, run each row in a savepoint,
    store the batch, refresh affected cases, commit, then signal their workflows."""
    claim = idempotency.begin(
        session,
        client_id=user.id,
        key=idempotency.key_from_header(request),
        method="POST",
        path=request.url.path,
        fingerprint=idempotency.request_fingerprint(
            "POST", request.url.path, body.model_dump(mode="json")
        ),
    )
    if isinstance(claim, JSONResponse):
        return claim

    now = datetime.now(UTC)
    batch = IngestBatch(
        id=new_id("bat", now),
        tenant_id=TENANT_ID,
        kind="api",
        status="committing",
        dry_run=False,
        created_by=user.actor().model_dump(mode="json"),
        idempotency_key=claim.key,
        created_at=now,
    )
    session.add(batch)
    session.flush()

    tally = Tally()
    rows_in = 0
    for index, record in rows:
        rows_in += 1
        savepoint = session.begin_nested()
        try:
            handle(session, index, record, batch.id, tally)
            savepoint.commit()
        except RowError as exc:
            savepoint.rollback()
            tally.error(index, exc.field, exc.message)
        except ValidationError as exc:
            savepoint.rollback()
            err = validation_error(exc)
            tally.error(index, err.field, err.message)

    to_signal = refresh_open_cases(session, tally, batch.id)

    batch.status = "committed"
    batch.rows_in = rows_in
    batch.rows_matched, batch.rows_unmatched = tally.matched, tally.unmatched
    batch.rows_errored = tally.errored
    resolved = tally.matched + tally.unmatched
    batch.match_rate = round(tally.matched / resolved, 4) if resolved else None
    batch.errors = tally.errors[:100]
    batch.committed_at = datetime.now(UTC)
    session.flush()
    record_audit(
        session,
        actor=user,
        action=f"ingest.{kind}",
        target_type="batch",
        target_id=batch.id,
        request_id=request_id_of(request),
        after={
            "rows_in": rows_in,
            "rows_matched": tally.matched,
            "rows_unmatched": tally.unmatched,
            "rows_errored": tally.errored,
            "customers_changed": sorted(tally.changed),
        },
    )
    result = batch_model(batch).model_dump(mode="json")
    idempotency.finish(session, claim, 200, result)
    session.commit()

    signal_facts_changed_all(request, to_signal)
    return JSONResponse(result)


def refresh_open_cases(
    session: Session, tally: Tally, batch_id: str
) -> list[tuple[str, FactsChanged]]:
    """Recompute flags on the open cases of every changed customer; return what to signal."""
    if not tally.changed:
        return []
    cases = session.scalars(
        select(Case)
        .where(
            Case.tenant_id == TENANT_ID,
            Case.customer_id.in_(tally.changed),
            Case.state != "resolved",
        )
        .order_by(Case.created_at, Case.id)
        .with_for_update()
    ).all()
    out = []
    for case in cases:
        customer = session.get(Customer, case.customer_id)
        assert customer is not None
        refresh_case_flags(session, case, customer)
        out.append(
            (
                case.workflow_id,
                FactsChanged(
                    customer_id=customer.id,
                    batch_id=batch_id,
                    fact_ids=tally.changed[customer.id],
                ),
            )
        )
    return out


def signal_facts_changed_all(request: Request, targets: list[tuple[str, FactsChanged]]) -> None:
    client = getattr(request.app.state, "temporal", None)
    for workflow_id, payload in targets:
        try:
            anyio.from_thread.run(signal_facts_changed, client, workflow_id, payload)
        except TemporalUnavailable as exc:
            log.warning("facts_changed not delivered to %s: %s", workflow_id, exc)


# ───────────────────────────── Customers ─────────────────────────────


def _customer_row(
    source: str,
) -> Callable[[Session, int, dict[str, Any], str | None, Tally], None]:
    # The record's own ID: a CRM's is an account, anything else's a customer.
    id_type = "account" if source == "crm" else "customer"

    def handle(
        session: Session, index: int, raw: dict[str, Any], batch_id: str | None, t: Tally
    ) -> None:
        rec = api_models.IngestCustomer.model_validate(raw)
        lock_key(session, source, id_type, rec.external_id)
        identity = find_identity(session, source, id_type, rec.external_id)
        now = datetime.now(UTC)
        customer = (
            live_customer(session, session.get(Customer, identity.customer_id))
            if identity
            else None
        )
        if customer is None:
            customer = Customer(
                id=new_id("cus", now),
                tenant_id=TENANT_ID,
                display_name=rec.display_name,
                segment=rec.segment.value,
                account_owner_id=None,
                status="active",
                created_at=now,
                updated_at=now,
            )
            session.add(customer)
            session.flush()
            link_identity(
                session, customer, source, id_type, rec.external_id, batch_id, "external_id"
            )
            t.changed_customer(customer.id)
        else:
            segment_changed = customer.segment != rec.segment.value
            if segment_changed or customer.display_name != rec.display_name:
                customer.display_name = rec.display_name
                customer.segment = rec.segment.value
                customer.updated_at = now
            if segment_changed:  # the segment picks the policy terms the flags use
                t.changed_customer(customer.id)
        for i, extra in enumerate(rec.identities or []):
            link_identity(
                session,
                customer,
                extra.source.value,
                extra.id_type.value,
                extra.external_id,
                batch_id,
                f"identities.{i}",
            )
        if rec.account_owner_email:
            owner = owner_by_email(session, str(rec.account_owner_email))
            if owner is None:
                t.error(
                    index,
                    "account_owner_email",
                    f"No user with email {rec.account_owner_email}; owner left unchanged",
                    counts=False,
                )
            elif customer.account_owner_id != owner.id:
                customer.account_owner_id = owner.id
                customer.updated_at = now
        t.matched += 1

    return handle


@router.post("/v1/ingest/customers")
def ingest_customers(
    body: CustomersBody, request: Request, user: CurrentUser, session: SessionDep
) -> JSONResponse:
    return _ingest(
        "customers",
        body,
        request,
        user,
        session,
        enumerate(body.records),
        _customer_row(body.source.value),
    )


# ───────────────────────────── Identities ─────────────────────────────


def identity_row(
    session: Session, index: int, raw: dict[str, Any], batch_id: str | None, t: Tally
) -> None:
    rec = api_models.IngestIdentity.model_validate(raw)
    customer, keys = target_customer(
        session, rec.customer_id.root if rec.customer_id else None, rec.match
    )
    if customer is None:
        add_unmatched(
            session,
            source=rec.source.value,
            kind="identity",
            keys={**keys, f"{rec.source.value}_{rec.id_type.value}_id": rec.external_id},
            summary=f"{rec.source.value} {rec.id_type.value} {rec.external_id}: no customer "
            f"matches {', '.join(f'{k} {v}' for k, v in keys.items())}",
            record=raw,
            batch_id=batch_id,
        )
        t.unmatched += 1
        return
    link_identity(
        session,
        customer,
        rec.source.value,
        rec.id_type.value,
        rec.external_id,
        batch_id,
        "external_id",
    )
    t.matched += 1


@router.post("/v1/ingest/identities")
def ingest_identities(
    body: RecordsBody, request: Request, user: CurrentUser, session: SessionDep
) -> JSONResponse:
    return _ingest(
        "identities", body, request, user, session, enumerate(body.records), identity_row
    )


# ───────────────────────────── Facts ─────────────────────────────


def fact_value(fact_type: str, value: Any) -> dict[str, Any]:
    """The value as stored: only the contract's fields for `fact_type`."""
    model = VALUE_MODELS[fact_type]
    try:
        parsed = model.model_validate(value)
    except ValidationError as exc:
        raise validation_error(exc, "value") from exc
    return parsed.model_dump(mode="json", exclude_none=True)


def store_fact(
    session: Session,
    *,
    customer_id: str,
    fact_type: str,
    as_of: datetime,
    value: dict[str, Any],
    source: str,
    source_ref: str,
    batch_id: str | None,
    schema_version: int = 1,
) -> str | None:
    """Append a fact. Returns its ID, or None if (`source`, `source_ref`) is already stored."""
    return session.execute(
        insert(CustomerFact)
        .values(
            id=new_id("fct", as_of),
            tenant_id=TENANT_ID,
            customer_id=customer_id,
            fact_type=fact_type,
            schema_version=schema_version,
            as_of=as_of,
            value=value,
            source=source,
            source_ref=source_ref,
            batch_id=batch_id,
            recorded_at=datetime.now(UTC),
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "source", "source_ref"])
        .returning(CustomerFact.id)
    ).scalar_one_or_none()


def fact_row(
    session: Session, index: int, raw: dict[str, Any], batch_id: str | None, t: Tally
) -> None:
    rec = api_models.IngestFact.model_validate(raw)
    # The contract's `value` is a loose union, so check it against its own type's model.
    value = fact_value(rec.fact_type.value, raw["value"])
    customer, keys = target_customer(
        session, rec.customer_id.root if rec.customer_id else None, rec.match
    )
    if customer is None:
        add_unmatched(
            session,
            source=rec.source.value,
            kind="fact",
            keys=keys,
            summary=f"{rec.fact_type.value} fact {rec.source_ref} from {rec.source.value}: no "
            f"customer matches {', '.join(f'{k} {v}' for k, v in keys.items())}",
            record={**raw, "value": value},
            batch_id=batch_id,
        )
        t.unmatched += 1
        return
    inserted = store_fact(
        session,
        customer_id=customer.id,
        fact_type=rec.fact_type.value,
        schema_version=rec.schema_version or 1,
        as_of=rec.as_of,
        value=value,
        source=rec.source.value,
        source_ref=rec.source_ref,
        batch_id=batch_id,
    )
    if inserted is not None:  # a replay of a stored fact changes nothing
        t.changed_customer(customer.id, inserted)
    t.matched += 1


@router.post("/v1/ingest/facts")
def ingest_facts(
    body: RecordsBody, request: Request, user: CurrentUser, session: SessionDep
) -> JSONResponse:
    return _ingest("facts", body, request, user, session, enumerate(body.records), fact_row)
