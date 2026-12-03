"""A case's `flags`: the customer's derived flags under the case's pinned policy version,
plus flags only the opening event can tell (`hard_decline`).

The Case API stores them on the case (it is the only writer of the case store) when the
case opens and again whenever an ingest changes the customer's facts, so case reads stay
cheap and the list can filter on them.
"""

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from recoup_shared import api_models

from .models import Case, Customer
from .snapshot import customer_flags
from .timeline import CASE_API_ACTOR, append

DERIVED = frozenset(n.value for n in api_models.DerivedFlagName)


def refresh_case_flags(
    session: Session, case: Case, customer: Customer, *, record: bool = True
) -> bool:
    """Recompute `case.flags`. Returns True if they changed.

    With `record`, a change is written to the case's timeline with the reasons.
    """
    derived = customer_flags(session, customer, case.policy_version)
    current = list(case.flags or [])
    kept = [f for f in current if f not in DERIVED]
    new = kept + [f.name.value for f in derived]
    if new == current:
        return False
    case.flags = new
    if record:
        added = [f for f in derived if f.name.value not in current]
        removed = [f for f in current if f in DERIVED and f not in new]
        parts = [f"{f.name.value} ({f.reason})" for f in added]
        parts += [f"{name} cleared" for name in removed]
        append(
            session,
            case,
            [
                (
                    "facts_changed",
                    "Flags updated from new customer facts: " + "; ".join(parts),
                    CASE_API_ACTOR,
                    {
                        "flags": new,
                        "added": [f.name.value for f in added],
                        "removed": removed,
                        "rules_version": case.policy_version,
                    },
                )
            ],
            at=datetime.now(UTC),
        )
    return True
