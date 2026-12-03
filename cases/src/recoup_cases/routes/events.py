"""`POST /v1/internal/events`: provider events from the gateway become cases and workflow signals.

How the database write and the workflow start stay consistent (prototype)
-------------------------------------------------------------------------
Intake writes to two systems that share no transaction: Postgres (customer, case,
timeline, audit, idempotency record) and Temporal (signal-with-start). It does them in
this order:

1. In one database transaction: claim the event's idempotency key, resolve the customer,
   create or find the case, append the timeline and audit rows.
2. Still inside that transaction, signal-with-start the case's workflow.
3. Commit, and store the response for replays.

If step 2 fails, the transaction rolls back (nothing was written, and the key isn't
remembered) and the API answers 503, so the gateway retries the delivery. If the commit
fails after step 2 succeeded, the workflow got the event but the case wasn't saved; the
retry saves it and signals again. That is safe because the workflow ID is deterministic
(`recovery-{provider}-{invoice_id}`), so a retry reaches the same workflow, and the
workflow ignores an `event_id` it has already seen.

Production (follow-up): a transactional outbox. Step 2 becomes "insert an outbox row in
the same transaction", and a relay process reads committed outbox rows and calls Temporal,
retrying until it succeeds. The request then never holds a database transaction open
across a network call, a Temporal outage no longer fails intake (events queue up instead),
and "the case exists" and "the workflow was told" can't disagree.
"""

from typing import Any

import anyio.from_thread
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import func, select

from recoup_shared import api_models
from recoup_shared.settings import Settings
from recoup_shared.workflow_contract import RecoveryStart, workflow_id

from .. import idempotency
from ..audit import record_audit
from ..auth import CurrentUser, authorize
from ..case_flags import refresh_case_flags
from ..db import TENANT_ID, SessionDep
from ..holdout import is_holdout
from ..ids import new_id
from ..matching import SourceRecord, resolve_customer
from ..models import Case, Customer
from ..policy import format_money, get_policy
from ..problems import ProblemError, request_id_of
from ..temporal import TemporalUnavailable, signal_with_start
from ..timeline import CASE_API_ACTOR, append

router = APIRouter(dependencies=[Depends(authorize)])

# Events that can open a case, and the kind of case they open.
OPENING_EVENTS = {
    api_models.DomainEventType.payment_failed: "failed_payment",
    api_models.DomainEventType.invoice_overdue: "overdue_invoice",
    api_models.DomainEventType.dispute_opened: "dispute",
}

_DESCRIPTIONS = {
    "payment_failed": "Payment failed",
    "payment_succeeded": "Payment succeeded",
    "payment_method_updated": "Payment method updated",
    "invoice_overdue": "Invoice overdue",
    "dispute_opened": "Dispute opened",
    "dispute_closed": "Dispute closed",
    "support_ticket_flagged": "Support ticket flagged",
}


def _event_summary(event: api_models.DomainEvent) -> str:
    text = f"{_DESCRIPTIONS[event.type.value]} ({event.provider})"
    if event.amount_due is not None:
        currency = event.currency.root if event.currency else "usd"
        text += f": {format_money(event.amount_due, currency)}"
    if event.decline_code:
        text += f", {event.decline_code}"
    return text


def _event_data(event: api_models.DomainEvent) -> dict[str, Any]:
    return event.model_dump(
        mode="json",
        include={"event_id", "amount_due", "currency", "decline_code", "attempt_count"},
        exclude_none=True,
    )


def _source(provider: str) -> str:
    try:
        return api_models.Source(provider).value
    except ValueError as exc:
        raise ProblemError(
            422,
            "unknown_provider",
            "Validation failed",
            f"{provider!r} is not a known source.",
            [{"field": "provider", "code": "enum", "message": "Unknown provider"}],
        ) from exc


@router.post("/v1/internal/events")
def ingest_provider_event(
    event: api_models.DomainEvent, request: Request, user: CurrentUser, session: SessionDep
) -> JSONResponse:
    # The provider's event ID is the idempotency key. A header, if sent, must agree.
    header = request.headers.get(idempotency.HEADER)
    if header is not None and header != event.event_id:
        raise ProblemError(
            400,
            "idempotency_key_mismatch",
            "Idempotency-Key doesn't match",
            "For provider events the Idempotency-Key is the event_id.",
        )
    body = event.model_dump(mode="json")
    claim = idempotency.begin(
        session,
        client_id=user.id,
        key=event.event_id,
        method="POST",
        path=request.url.path,
        fingerprint=idempotency.request_fingerprint("POST", request.url.path, body),
    )
    if isinstance(claim, JSONResponse):
        return claim

    source = _source(event.provider)
    # One intake at a time per invoice, so two first events can't open two cases.
    case_lock = f"case:{TENANT_ID}:{event.provider}:{event.invoice_id}"
    session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(case_lock, 0))))
    case = session.scalar(
        select(Case).where(
            Case.tenant_id == TENANT_ID,
            Case.provider == event.provider,
            Case.invoice_id == event.invoice_id,
        )
    )
    gateway = user.actor().model_dump(mode="json", exclude_none=True)
    unmatched_id = None

    if case is None:
        if event.type not in OPENING_EVENTS:
            raise ProblemError(
                409,
                "no_case",
                "No case for this invoice",
                f"A {event.type.value} event can't open a case, and there is none for "
                f"{event.provider} invoice {event.invoice_id}.",
            )
        match = resolve_customer(
            session,
            SourceRecord(
                source=source,
                id_type="customer",
                external_id=event.provider_customer_id,
                fields=body,
                record_kind="event",
                summary=_event_summary(event),
                display_hint=(event.metadata or {}).get("email_domain"),
            ),
        )
        customer, matched_by = match.customer, match.matched_by
        policy = get_policy(session)  # the live version, pinned for the case's life
        flags = []
        if matched_by == api_models.EventResultMatchedBy.provisional:
            flags.append("provisional_customer")
        if event.hard_decline:
            flags.append("hard_decline")
        case = Case(
            id=new_id("cas"),
            tenant_id=TENANT_ID,
            kind=OPENING_EVENTS[event.type],
            customer_id=customer.id,
            provider=event.provider,
            invoice_id=event.invoice_id,
            amount_due=event.amount_due or 0,
            currency=event.currency.root if event.currency else "usd",
            state="pending_start",
            access_stage="full",
            owner_id=customer.account_owner_id,
            attempt_count=event.attempt_count
            if event.attempt_count is not None
            else int(event.type == api_models.DomainEventType.payment_failed),
            flags=flags,
            policy_version=policy.version,
            holdout=is_holdout(customer.id, Settings().holdout_percent),
            workflow_id=workflow_id(event.provider, event.invoice_id),
            version=1,
        )
        session.add(case)
        session.flush()
        # The customer's derived flags under the pinned policy (repeat_late_payer, ...).
        refresh_case_flags(session, case, customer, record=False)
        if match.unmatched is not None:
            match.unmatched.case_id = case.id
            unmatched_id = match.unmatched.id
        opened = f"Case opened under policy {policy.version}"
        if case.holdout:
            opened += " (holdout)"
        entries = [
            (event.type.value, _event_summary(event), gateway, _event_data(event)),
            (
                "case_opened",
                opened,
                CASE_API_ACTOR,
                {"matched_by": matched_by.value, "customer_id": customer.id},
            ),
        ]
        if matched_by == api_models.EventResultMatchedBy.provisional:
            entries.append(
                (
                    "case_opened",
                    f"No customer matched {event.provider_customer_id}; "
                    "opened under a provisional customer",
                    CASE_API_ACTOR,
                    {"unmatched_id": unmatched_id},
                )
            )
        append(session, case, entries)
        record_audit(
            session,
            actor=user,
            action="case.open",
            target_type="case",
            target_id=case.id,
            request_id=request_id_of(request),
            after={
                "customer_id": customer.id,
                "matched_by": matched_by.value,
                "policy_version": policy.version,
                "event_id": event.event_id,
            },
        )
        created = True
    else:
        customer = session.get(Customer, case.customer_id)
        assert customer is not None
        matched_by = (
            api_models.EventResultMatchedBy.provisional
            if customer.status == "provisional"
            else api_models.EventResultMatchedBy.identity
        )
        created = False

    # Tell the workflow, unless the case is already over.
    delivered = False
    if case.state != "resolved":
        start = RecoveryStart(
            case_id=case.id,
            customer_id=customer.id,
            policy_version=case.policy_version,
            version=case.version,
            event=event,
        )
        try:
            delivered = anyio.from_thread.run(
                signal_with_start,
                getattr(request.app.state, "temporal", None),
                case.workflow_id,
                start,
                event,
            )
        except TemporalUnavailable as exc:
            raise ProblemError(
                503,
                "temporal_unavailable",
                "Workflow service unavailable",
                "The event wasn't recorded; retry the delivery.",
            ) from exc

    if not created:
        summary = _event_summary(event)
        if not delivered:
            summary += " (the case is closed; recorded only)"
        data = {**_event_data(event), "delivered": delivered}
        append(session, case, [(event.type.value, summary, gateway, data)])

    result = api_models.EventResult(
        case_id=case.id,
        workflow_id=case.workflow_id,
        customer_id=customer.id,
        matched_by=matched_by,
        case_created=created,
        unmatched_id=unmatched_id,
    ).model_dump(mode="json")
    status = 201 if created else 200
    idempotency.finish(session, claim, status, result)
    session.commit()
    return JSONResponse(result, status_code=status)
