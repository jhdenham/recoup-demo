"""Policy versions and evaluation: which recovery path a customer's case starts on, and why.

Policies are rows in `policy_versions`, changed through the API, never in code. A case pins
the version that was live when it opened, and evaluation always uses the pinned version.
Evaluation is a port of the mock's (`console/mock/server.ts`, `POST /v1/policies/evaluate`).
"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from recoup_shared import api_models

from .db import TENANT_ID
from .models import Customer, PolicyVersion, User
from .problems import ProblemError
from .snapshot import latest_fact


def get_policy(session: Session, version: str | None = None) -> PolicyVersion:
    """A policy version by name, or the live version if `version` is None. 404 if missing."""
    if version is None:
        row = session.scalar(
            select(PolicyVersion).where(
                PolicyVersion.tenant_id == TENANT_ID, PolicyVersion.status == "live"
            )
        )
        if row is None:
            raise ProblemError(503, "no_live_policy", "No live policy", "Seed or publish one.")
        return row
    row = session.get(PolicyVersion, {"tenant_id": TENANT_ID, "version": version})
    if row is None:
        raise ProblemError(404, title="Policy version not found", detail=f"No version {version}.")
    return row


def format_money(amount: int, currency: str) -> str:
    """Minor units for a reason string: `$12,000.00` for USD, `1,234.50 EUR` otherwise."""
    major = f"{amount / 100:,.2f}"
    return f"${major}" if currency.lower() == "usd" else f"{major} {currency.upper()}"


def _segment_label(segment: str) -> str:
    return "Self-serve" if segment == "self_serve" else segment.capitalize()


def evaluate(
    session: Session,
    customer: Customer,
    amount_due: int,
    currency: str,
    policy: PolicyVersion,
) -> api_models.PolicyDecision:
    """The starting decision for a case under `policy`, with human-readable reasons."""
    provisional = customer.status == "provisional"
    segment = policy.default_segment if provisional else customer.segment
    sp = api_models.SegmentPolicy.model_validate(policy.segments[segment])

    support = latest_fact(session, customer.id, "support")
    open_ticket = bool(support and support.value.get("open_billing_ticket"))
    paused = bool(sp.pause_on_open_billing_ticket and open_ticket)
    high_value = bool(sp.high_value_threshold) and amount_due >= (sp.high_value_threshold or 0)
    owner_outreach = sp.owner_outreach and customer.account_owner_id is not None

    default_label = segment.replace("_", "-")
    reasons = [
        f"Provisional customer, so the cautious default ({default_label}) policy applies"
        if provisional
        else f"{_segment_label(segment)} segment starts {sp.start_mode.value}",
        f"{sp.grace_days}-day grace period before any access change",
    ]
    if high_value:
        reasons.append(
            f"Amount {format_money(amount_due, currency)} is at or above the high-value "
            f"threshold of {format_money(sp.high_value_threshold or 0, currency)}"
        )
    if owner_outreach:
        owner = session.get(User, customer.account_owner_id)
        name = owner.display_name if owner else customer.account_owner_id
        reasons.append(f"Owner {name} is alerted and automation backs off while they reach out")
    if paused:
        reasons.append("Open billing ticket, so collection is paused until it closes")

    return api_models.PolicyDecision.model_validate(
        {
            "policy_version": policy.version,
            "segment": segment,
            "start_mode": "suspended" if paused else sp.start_mode.value,
            "grace_days": sp.grace_days,
            "retry_schedule_days": (
                [d.root for d in sp.retry_schedule_days]
                if sp.retry_schedule_days is not None
                else None
            ),
            "access_stages": [s.model_dump(mode="json") for s in sp.access_stages],
            "owner_outreach": owner_outreach,
            "paused_for_billing_ticket": paused,
            "reasons": reasons,
        }
    )
