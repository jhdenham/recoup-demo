"""Case reads: list, detail (with the workflow's live next step) and timeline."""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import DateTime, cast, or_, select
from sqlalchemy.orm import Session

from recoup_shared import api_models
from recoup_shared.settings import Settings

from ..auth import CurrentUser, Principal, authorize, get_case_or_404, visible_cases
from ..db import TENANT_ID, SessionDep
from ..models import Action, Case, CaseTimelineEntry, Customer
from ..pagination import DEFAULT_LIMIT, MAX_LIMIT, escape_like, paginate
from ..serialize import case_dict, case_model, timeline_entry
from ..snapshot import latest_fact
from ..temporal import live_status

router = APIRouter(dependencies=[Depends(authorize)])

Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT)]
CaseSort = Literal["-created_at", "created_at", "-amount_due", "amount_due", "next_step_at"]


@router.get("/v1/cases")
def list_cases(
    user: CurrentUser,
    session: SessionDep,
    state: api_models.CaseState | None = None,
    mode: api_models.RecoveryMode | None = None,
    kind: api_models.CaseKind | None = None,
    segment: api_models.Segment | None = None,
    access_stage: api_models.AccessStage | None = None,
    owner_id: str | None = None,
    customer_id: str | None = None,
    amount_min: Annotated[int | None, Query(ge=0)] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    sort: CaseSort = "-created_at",
    limit: Limit = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> dict[str, Any]:
    stmt = (
        select(Case, Customer)
        .join(Customer, Customer.id == Case.customer_id)
        .where(Case.tenant_id == TENANT_ID)
    )
    stmt = visible_cases(stmt, user)
    for column, value in (
        (Case.state, state),
        (Case.mode, mode),
        (Case.kind, kind),
        (Customer.segment, segment),
        (Case.access_stage, access_stage),
        (Case.customer_id, customer_id),
    ):
        if value is not None:
            stmt = stmt.where(column == value)
    if owner_id is not None:
        stmt = stmt.where(Case.owner_id == (user.id if owner_id == "me" else owner_id))
    if amount_min is not None:
        stmt = stmt.where(Case.amount_due >= amount_min)
    if q:
        pattern = f"%{escape_like(q)}%"
        stmt = stmt.where(
            or_(
                Customer.display_name.ilike(pattern, escape="\\"),
                Case.invoice_id.ilike(pattern, escape="\\"),
                Case.id.ilike(pattern, escape="\\"),
            )
        )

    if sort == "next_step_at":
        next_at = cast(Case.next_step["at"].astext, DateTime(timezone=True))
        stmt = stmt.order_by(next_at.asc().nulls_last(), Case.id)
    else:
        column = Case.amount_due if sort.endswith("amount_due") else Case.created_at
        descending = sort.startswith("-")
        stmt = stmt.order_by(
            column.desc() if descending else column.asc(),
            Case.id.desc() if descending else Case.id.asc(),
        )

    return paginate(session, stmt, limit=limit, cursor=cursor, convert=lambda row: case_model(*row))


def allowed_actions(session: Session, user: Principal, case: Case) -> list[str]:
    """Action types the caller may take now (ported from the mock's `allowedActions`)."""
    if case.state == "resolved":
        return []
    out: list[str] = []
    if "cases:act" in user.scopes:
        if case.owner_id:
            outreach_started = session.scalar(
                select(Action.id).where(Action.case_id == case.id, Action.type == "start_outreach")
            )
            if not outreach_started:
                out.append("start_outreach")
            out.append("log_outcome")
        if case.mode != "suspended":
            out.append("pause")
        if case.mode == "suspended" and case.suspension_reason != "dispute":
            out.append("resume")
        if case.access_stage != "locked":
            out.append("extend_grace")
        out += ["waive", "assign_owner"]
    if "cases:write_off" in user.scopes:
        out.append("write_off")
    return out


def _load_case(session: Session, user: Principal, case_id: str) -> tuple[Case, Customer]:
    case = get_case_or_404(session, user, case_id)
    customer = session.get(Customer, case.customer_id)
    assert customer is not None  # foreign key
    return case, customer


def _case_detail(
    session: Session,
    user: Principal,
    case: Case,
    customer: Customer,
    status: dict[str, Any] | None,
) -> api_models.CaseDetail:
    support = latest_fact(session, customer.id, "support")
    ticket_url = (
        support.value.get("ticket_url")
        if support and support.value.get("open_billing_ticket")
        else None
    )
    recent = session.scalars(
        select(CaseTimelineEntry)
        .where(CaseTimelineEntry.case_id == case.id)
        .order_by(CaseTimelineEntry.at.desc(), CaseTimelineEntry.id.desc())
        .limit(5)
    )
    body = case_dict(case, customer)
    if status is not None:
        body["next_step"] = status.get("next_step")
    return api_models.CaseDetail.model_validate(
        {
            **body,
            "live": status is not None,
            "allowed_actions": allowed_actions(session, user, case),
            "open_billing_ticket_url": ticket_url,
            "recent_timeline": [timeline_entry(t) for t in recent],
        }
    )


@router.get("/v1/cases/{case_id}")
async def get_case(
    case_id: str,
    request: Request,
    user: CurrentUser,
    session: SessionDep,
) -> api_models.CaseDetail:
    """The stored case, with `next_step` from the workflow's `get_status` query if it's running."""
    case, customer = await run_in_threadpool(_load_case, session, user, case_id)
    status = await live_status(
        getattr(request.app.state, "temporal", None),
        case.workflow_id,
        Settings().temporal_timeout_seconds,
    )
    return await run_in_threadpool(_case_detail, session, user, case, customer, status)


@router.get("/v1/cases/{case_id}/timeline")
def list_case_timeline(
    case_id: str,
    user: CurrentUser,
    session: SessionDep,
    order: Literal["asc", "desc"] = "asc",
    limit: Limit = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> dict[str, Any]:
    case = get_case_or_404(session, user, case_id)
    at, tie = CaseTimelineEntry.at, CaseTimelineEntry.id
    stmt = (
        select(CaseTimelineEntry)
        .where(CaseTimelineEntry.case_id == case.id)
        .order_by(*((at.desc(), tie.desc()) if order == "desc" else (at.asc(), tie.asc())))
    )
    return paginate(session, stmt, limit=limit, cursor=cursor, convert=timeline_entry)
