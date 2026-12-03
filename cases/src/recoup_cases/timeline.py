"""Appending to a case's timeline.

Who writes what: the Case API records what came in (provider events, people's actions);
the workflow records what it decided, through its state writes.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from recoup_shared import api_models

from .db import TENANT_ID
from .ids import new_id
from .models import Case, CaseTimelineEntry

# The Case API as a timeline actor, for entries it writes on its own account.
CASE_API_ACTOR = {"type": "service", "id": "case-api", "display_name": "Case API"}


def workflow_actor(case: Case) -> dict[str, Any]:
    return {"type": "workflow", "id": case.workflow_id, "display_name": "Recovery workflow"}


def append(
    session: Session,
    case: Case,
    entries: list[tuple[str, str, dict[str, Any], dict[str, Any] | None]],
    at: datetime | None = None,
) -> list[CaseTimelineEntry]:
    """Append `(type, summary, actor, data)` entries in order.

    Entries written together get times a microsecond apart, so they sort in the order
    given even though IDs created in the same millisecond don't.
    """
    at = at or datetime.now(UTC)
    rows = []
    for i, (type_, summary, actor, data) in enumerate(entries):
        when = at + timedelta(microseconds=i)
        api_models.TimelineEntryType(type_)  # reject an unknown type before it's stored
        row = CaseTimelineEntry(
            id=new_id("tle", when),
            tenant_id=TENANT_ID,
            case_id=case.id,
            at=when,
            type=type_,
            summary=summary,
            actor=actor,
            data=data,
        )
        session.add(row)
        rows.append(row)
    return rows
