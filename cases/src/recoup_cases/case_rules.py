"""Rules about what can happen to a case, shared by the case detail and the action endpoint."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from .auth import Principal
from .models import Action, Case


def allowed_actions(session: Session, user: Principal, case: Case) -> list[str]:
    """Action types the caller may take now (ported from the mock's `allowedActions`).

    The case detail shows these as buttons, and the action endpoint refuses anything else
    with a 409 before asking the workflow, whose validator then checks the finer rules
    (e.g. a promise date within the policy's limit).
    """
    if case.state == "resolved":
        return []
    out: list[str] = []
    if "cases:act" in user.scopes:
        if case.owner_id:
            outreach_started = session.scalar(
                select(Action.id).where(
                    Action.case_id == case.id,
                    Action.type == "start_outreach",
                    Action.status == "applied",
                )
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
