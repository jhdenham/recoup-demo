"""Case actions: a person asks the case's workflow to do something.

The API checks what it can without the workflow (scopes, owner scoping, a resolved case,
actions not offered in the current state), then sends the `apply_action` Update. The
workflow's validator has the last word on the finer rules (e.g. a promise date within the
policy's limit); a rejection is stored and answered with 422.
"""

import hashlib
import json
from typing import Annotated, Any

import anyio.from_thread
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select

from recoup_shared import api_models
from recoup_shared.workflow_contract import ApplyActionInput

from .. import idempotency
from ..audit import record_audit
from ..auth import CurrentUser, Principal, authorize, get_case_or_404
from ..case_rules import allowed_actions
from ..db import TENANT_ID, SessionDep
from ..ids import new_id
from ..models import Action, Case, User
from ..pagination import DEFAULT_LIMIT, MAX_LIMIT, paginate
from ..problems import ProblemError, problem_response, request_id_of
from ..serialize import action_model
from ..temporal import ActionRejected, TemporalUnavailable, WorkflowNotRunning, apply_action
from ..timeline import append

router = APIRouter(dependencies=[Depends(authorize)])


def update_id_for(client_id: str, key: str) -> str:
    """The Temporal Update ID for a request: the same Idempotency-Key, the same Update."""
    digest = hashlib.sha256(f"{TENANT_ID}:{client_id}:{key}".encode()).hexdigest()
    return f"upd-{digest[:32]}"


def describe(action: Any, owner_name: str | None = None) -> str:
    """A timeline summary of an action, e.g. "logged an outcome: promise to pay by 2026-12-09"."""
    match action.type:
        case "start_outreach":
            return f"started outreach by {action.channel.value if action.channel else 'email'}"
        case "log_outcome":
            text = f"logged an outcome: {action.outcome.value.replace('_', ' ')}"
            return text + (f" by {action.promise_date}" if action.promise_date else "")
        case "pause":
            return f"paused collection for {action.pause_days} days"
        case "resume":
            return "resumed collection"
        case "extend_grace":
            return f"extended the grace period by {action.extra_days} days"
        case "waive":
            return f"waived the {action.waive.value.replace('_', ' ')}"
        case "assign_owner":
            return f"assigned the case to {owner_name or action.owner_id}"
    return action.type


def _not_allowed(case: Case, detail: str) -> ProblemError:
    return ProblemError(
        409, "action_not_allowed", "Action not allowed in the current state", detail
    )


def _precheck(session: Any, user: Principal, case: Case, action: Any) -> None:
    if (
        action.type == "log_outcome"
        and action.outcome == api_models.LogOutcomeActionOutcome.promise_to_pay
        and action.promise_date is None
    ):
        raise ProblemError(
            422,
            "validation_failed",
            "Validation failed",
            "A promise to pay needs a date.",
            [
                {
                    "field": "promise_date",
                    "code": "required",
                    "message": "A promise to pay needs a date.",
                }
            ],
        )
    if case.state == "resolved":
        raise _not_allowed(
            case,
            f"Case {case.id} is resolved ({case.resolution}); no further actions are accepted.",
        )
    if action.type == "write_off":
        raise ProblemError(
            501,
            "not_implemented",
            "Not implemented yet",
            "The write_off action is planned in the contract but not built.",
        )
    if action.type not in allowed_actions(session, user, case):
        reason = f" ({case.suspension_reason})" if case.suspension_reason else ""
        raise _not_allowed(
            case,
            f"{action.type} is not available while the case is {case.mode or case.state}{reason}.",
        )


def _new_owner(session: Any, owner_id: str) -> User:
    """The user an `assign_owner` names, who must be an account owner (the worker can't
    read users, so the API checks this before asking the workflow)."""
    user = session.scalar(select(User).where(User.tenant_id == TENANT_ID, User.id == owner_id))
    if user is None or user.role != "account_owner":
        message = f"{owner_id} is not an account owner."
        raise ProblemError(
            422,
            "unknown_owner",
            "Validation failed",
            message,
            [{"field": "owner_id", "code": "unknown_owner", "message": message}],
        )
    return user


@router.post("/v1/cases/{case_id}/actions")
def create_case_action(
    case_id: str,
    body: api_models.ActionRequest,
    request: Request,
    user: CurrentUser,
    session: SessionDep,
) -> JSONResponse:
    key = idempotency.key_from_header(request)
    dumped = body.model_dump(mode="json")
    claim = idempotency.begin(
        session,
        client_id=user.id,
        key=key,
        method="POST",
        path=request.url.path,
        fingerprint=idempotency.request_fingerprint("POST", request.url.path, dumped),
    )
    if isinstance(claim, JSONResponse):
        return claim

    case = get_case_or_404(session, user, case_id)
    action = body.root
    _precheck(session, user, case, action)
    owner_name = None
    if isinstance(action, api_models.AssignOwnerAction):
        owner_name = _new_owner(session, action.owner_id).display_name

    actor = user.actor()
    params = {k: v for k, v in dumped.items() if k not in ("type", "reason")}
    row = Action(
        id=new_id("act"),
        tenant_id=TENANT_ID,
        case_id=case.id,
        type=action.type,
        params=params,
        reason=action.reason,
        status="accepted",
        actor=actor.model_dump(mode="json", exclude_none=True),
        temporal_ref=update_id_for(user.id, key),
        idempotency_key=key,
    )
    payload = ApplyActionInput(action_id=row.id, action=body, actor=actor, owner_name=owner_name)
    audit = {
        "actor": user,
        "action": f"case.action.{action.type}",
        "target_type": "case",
        "target_id": case.id,
        "request_id": request_id_of(request),
        "reason": action.reason,
    }

    try:
        result = anyio.from_thread.run(
            apply_action,
            getattr(request.app.state, "temporal", None),
            case.workflow_id,
            payload,
            row.temporal_ref,
        )
    except ActionRejected as rejected:
        # Remembered like a success: the same request gets the same answer.
        row.status = "rejected"
        session.add(row)
        record_audit(
            session, **audit, outcome="rejected", after={**params, "rejection": rejected.message}
        )
        response = problem_response(
            request,
            ProblemError(
                422, rejected.code, "Validation failed", rejected.message, rejected.errors
            ),
        )
        idempotency.finish(session, claim, 422, json.loads(response.body))
        session.commit()
        return response
    except WorkflowNotRunning as exc:
        raise ProblemError(
            409,
            "workflow_not_running",
            "No running workflow",
            f"Case {case.id} has no running workflow to apply the action.",
        ) from exc
    except TemporalUnavailable as exc:
        raise ProblemError(
            503,
            "temporal_unavailable",
            "Workflow service unavailable",
            "The action wasn't applied; retry with the same Idempotency-Key.",
        ) from exc

    row.status = "applied"
    row.result = api_models.ActionResult.model_validate(result).model_dump(
        mode="json", exclude_none=True
    )
    session.add(row)
    append(
        session,
        case,
        [
            (
                "action_recorded",
                f"{user.display_name} {describe(action, owner_name)}",
                actor.model_dump(mode="json", exclude_none=True),
                {"action_id": row.id, "type": action.type, "reason": action.reason},
            )
        ],
    )
    record_audit(session, **audit, after={**params, "result": row.result})
    session.flush()
    out = action_model(row).model_dump(mode="json")
    idempotency.finish(session, claim, 200, out)
    session.commit()
    return JSONResponse(out)


@router.get("/v1/cases/{case_id}/actions")
def list_case_actions(
    case_id: str,
    user: CurrentUser,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> dict[str, Any]:
    case = get_case_or_404(session, user, case_id)
    stmt = (
        select(Action)
        .where(Action.tenant_id == TENANT_ID, Action.case_id == case.id)
        .order_by(Action.created_at.desc(), Action.id.desc())
    )
    return paginate(session, stmt, limit=limit, cursor=cursor, convert=action_model)


@router.get("/v1/actions/{action_id}")
def get_action(action_id: str, user: CurrentUser, session: SessionDep) -> api_models.Action:
    row = session.get(Action, action_id)
    if row is None or row.tenant_id != TENANT_ID:
        raise ProblemError(404, title="Action not found")
    get_case_or_404(session, user, row.case_id)  # owner scoping: 404 for others' cases
    return action_model(row)
