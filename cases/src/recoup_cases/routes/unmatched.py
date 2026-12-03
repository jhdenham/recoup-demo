"""The unmatched queue: `GET /v1/unmatched` and `POST /v1/unmatched/{id}/link`.

A record lands here when it names no known customer: a payment event (which opened its
case under a provisional customer), a Direct API identity or fact, or a roster row with
no Stripe customer ID. Linking it to a customer:

1. saves each identity its `candidate_keys` name (`stripe_customer_id`, `crm_account_id`,
   `zendesk_org_id`, ...) as a `manual` identity of that customer. An identity held by a
   provisional (or merged-away) customer moves over; one held by another active customer
   is a conflict, and nothing is linked;
2. replays the record against the customer:
   - **event**: its case moves to the customer: `customer_id`, `owner_id` (the
     customer's account owner) and `flags` (recomputed, so `provisional_customer` drops
     off). The provisional customer is merged into the customer. After the commit the
     workflow gets `context_changed` and reads the new customer's snapshot from then on;
   - **fact** / **identity**: the Direct API row handler runs again with the customer;
   - **customer** (a roster row): the CSV commit writes the row to the customer;
3. marks the record `linked`, and audits it.

A signal that can't be delivered is logged, not fatal (as for ingests): the case store is
already right, and the snapshot endpoint follows merges, so a workflow that missed
`context_changed` still reads the linked customer's data.

`POST /v1/unmatched/{id}/ignore` isn't built: the stub router still answers it.
"""

import logging
from datetime import UTC, datetime
from typing import Annotated, Any

import anyio.from_thread
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from recoup_shared import api_models
from recoup_shared.workflow_contract import ContextChanged

from .. import idempotency
from ..audit import record_audit
from ..auth import CurrentUser, Principal, authorize
from ..case_flags import refresh_case_flags
from ..db import TENANT_ID, SessionDep
from ..ids import new_id
from ..matching import find_identity
from ..models import Case, Customer, CustomerIdentity, UnmatchedRecord
from ..pagination import DEFAULT_LIMIT, MAX_LIMIT, paginate
from ..problems import ProblemError, request_id_of
from ..serialize import unmatched_model
from ..temporal import TemporalUnavailable, signal_context_changed
from ..timeline import append
from .ingest import (
    RowError,
    Tally,
    fact_row,
    identity_row,
    lock_key,
    refresh_open_cases,
    signal_facts_changed_all,
    validation_error,
)
from .ingest_csv import commit_row, validate_row

log = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(authorize)])

Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT)]

_SOURCES = [s.value for s in api_models.Source]
_ID_TYPES = {t.value for t in api_models.IdType}


class LinkBody(BaseModel):
    customer_id: str
    reason: Annotated[str | None, Field(max_length=1000)] = None


@router.get("/v1/unmatched")
def list_unmatched(
    user: CurrentUser,
    session: SessionDep,
    status: api_models.UnmatchedStatus | None = None,
    source: api_models.Source | None = None,
    limit: Limit = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> dict[str, Any]:
    stmt = select(UnmatchedRecord).where(UnmatchedRecord.tenant_id == TENANT_ID)
    if status is not None:
        stmt = stmt.where(UnmatchedRecord.status == status)
    if source is not None:
        stmt = stmt.where(UnmatchedRecord.source == source)
    stmt = stmt.order_by(UnmatchedRecord.created_at.asc(), UnmatchedRecord.id.asc())
    return paginate(session, stmt, limit=limit, cursor=cursor, convert=unmatched_model)


def identity_key(key: str) -> tuple[str, str] | None:
    """`stripe_customer_id` -> `("stripe", "customer")`; None for keys that aren't an
    identity (`email_domain`, `display_name`, `customer_id`)."""
    if not key.endswith("_id"):
        return None
    stem = key.removesuffix("_id")
    for source in _SOURCES:
        id_type = stem.removeprefix(f"{source}_")
        if id_type != stem and id_type in _ID_TYPES:
            return source, id_type
    return None


def _link_candidate_keys(session: Session, record: UnmatchedRecord, target: Customer) -> None:
    for key, value in (record.candidate_keys or {}).items():
        parsed = identity_key(key)
        if parsed is None or not value:
            continue
        source, id_type = parsed
        lock_key(session, source, id_type, str(value))
        existing = find_identity(session, source, id_type, str(value))
        if existing is None:
            session.add(
                CustomerIdentity(
                    id=new_id("idn"),
                    tenant_id=TENANT_ID,
                    customer_id=target.id,
                    source=source,
                    id_type=id_type,
                    external_id=str(value),
                    linked_by="manual",
                )
            )
            session.flush()
            continue
        if existing.customer_id == target.id:
            continue
        holder = session.get(Customer, existing.customer_id)
        if holder is not None and holder.status in ("provisional", "merged"):
            existing.customer_id = target.id
            existing.linked_by = "manual"
            continue
        raise ProblemError(
            409,
            "identity_conflict",
            "Identity belongs to another customer",
            f"{source} {id_type} {value} already belongs to customer {existing.customer_id}.",
        )


def _move_case(
    session: Session,
    record: UnmatchedRecord,
    target: Customer,
    user: Principal,
    reason: str | None,
) -> tuple[Case, ContextChanged] | None:
    """Move the record's case to `target`. Returns the case and its signal, if it moved."""
    if record.case_id is None:
        return None
    case = session.get(Case, record.case_id, with_for_update=True)
    assert case is not None
    previous = session.get(Customer, case.customer_id)
    assert previous is not None
    if previous.id == target.id:
        return None
    now = datetime.now(UTC)
    if previous.status == "provisional":
        previous.status = "merged"
        previous.merged_into_id = target.id
        previous.updated_at = now
        # Anything else the provisional customer held is the target's now.
        for identity in session.scalars(
            select(CustomerIdentity).where(CustomerIdentity.customer_id == previous.id)
        ):
            identity.customer_id = target.id
            identity.linked_by = "manual"
    case.customer_id = target.id
    if target.account_owner_id:
        case.owner_id = target.account_owner_id
    case.updated_at = now
    session.flush()
    refresh_case_flags(session, case, target)
    append(
        session,
        case,
        [
            (
                "customer_linked",
                f"{user.display_name} linked this case to {target.display_name}",
                user.actor().model_dump(mode="json", exclude_none=True),
                {
                    "customer_id": target.id,
                    "previous_customer_id": previous.id,
                    "unmatched_id": record.id,
                    "reason": reason,
                },
            )
        ],
    )
    if case.state == "resolved":
        return None  # nothing running to tell
    return case, ContextChanged(
        customer_id=target.id, previous_customer_id=previous.id, reason=reason
    )


def _replay(session: Session, record: UnmatchedRecord, target: Customer, tally: Tally) -> None:
    """Run a fact, identity or roster row again, now that it has a customer."""
    payload = dict(record.payload or {})
    try:
        if record.record_kind in ("fact", "identity"):
            payload.pop("match", None)
            payload["customer_id"] = target.id
            handle = fact_row if record.record_kind == "fact" else identity_row
            handle(session, 0, payload, record.batch_id, tally)
        elif record.record_kind == "customer":
            row, errors = validate_row(payload)
            if row is None:
                field, message = errors[0]
                raise RowError(field, message)
            commit_row(session, row, record.batch_id, tally, customer=target, linked_by="manual")
    except ValidationError as exc:
        raise _replay_failed(validation_error(exc)) from exc
    except RowError as exc:
        raise _replay_failed(exc) from exc


def _replay_failed(exc: RowError) -> ProblemError:
    return ProblemError(
        422,
        "replay_failed",
        "The record can't be replayed",
        exc.message,
        [{"field": exc.field, "code": "invalid", "message": exc.message}],
    )


@router.post("/v1/unmatched/{unmatched_id}/link")
def link_unmatched(
    unmatched_id: str, body: LinkBody, request: Request, user: CurrentUser, session: SessionDep
) -> JSONResponse:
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
    record = session.get(UnmatchedRecord, unmatched_id, with_for_update=True)
    if record is None or record.tenant_id != TENANT_ID:
        raise ProblemError(404, title="Unmatched record not found")
    if record.status != "open":
        raise ProblemError(
            409,
            "already_resolved",
            "Record already resolved",
            f"This record is {record.status}.",
        )
    target = session.get(Customer, body.customer_id)
    if target is None or target.tenant_id != TENANT_ID or target.status != "active":
        raise ProblemError(
            422,
            "validation_failed",
            "Validation failed",
            "Pick an active customer to link to.",
            [{"field": "customer_id", "code": "not_found", "message": "No active customer"}],
        )

    _link_candidate_keys(session, record, target)
    moved = None
    tally = Tally()
    if record.record_kind == "event":
        moved = _move_case(session, record, target, user, body.reason)
    else:
        _replay(session, record, target, tally)
    to_signal = refresh_open_cases(session, tally, record.batch_id or record.id)

    now = datetime.now(UTC)
    record.status = "linked"
    record.linked_customer_id = target.id
    record.resolved_by = user.id
    record.resolved_at = now
    session.flush()
    record_audit(
        session,
        actor=user,
        action="unmatched.link",
        target_type="unmatched_record",
        target_id=record.id,
        request_id=request_id_of(request),
        reason=body.reason,
        before={"status": "open"},
        after={
            "status": "linked",
            "linked_customer_id": target.id,
            "case_id": moved[0].id if moved else record.case_id,
        },
    )
    result = unmatched_model(record).model_dump(mode="json")
    idempotency.finish(session, claim, 200, result)
    session.commit()

    if moved is not None:
        case, payload = moved
        try:
            anyio.from_thread.run(
                signal_context_changed,
                getattr(request.app.state, "temporal", None),
                case.workflow_id,
                payload,
            )
        except TemporalUnavailable as exc:
            log.warning("context_changed not delivered to %s: %s", case.workflow_id, exc)
    signal_facts_changed_all(request, to_signal)
    return JSONResponse(result)
