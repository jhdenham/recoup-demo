"""The contract between the Case API and the recovery workflow.

The Case API starts, signals, queries and updates the workflow; the worker implements it.
They never import each other, so the names, payloads and error conventions both sides
rely on live here, in one place.

Payloads cross Temporal as plain JSON objects (`model_dump(mode="json")` on the way in,
`model_validate` on the way out), so neither side depends on a custom data converter.
"""

from pydantic import BaseModel

from .api_models import ActionRequest, Actor, DomainEvent

WORKFLOW_TYPE = "RecoveryWorkflow"
TASK_QUEUE = "recovery"

# Signal: a provider event for the case (`DomainEvent`). The workflow ignores an
# `event_id` it has already seen, because the first event arrives both in the start input
# and as the signal of the signal-with-start, and because intake retries are allowed.
EVENT_SIGNAL = "event"

# Signal: new facts about the case's customer were ingested (`FactsChanged`). The workflow
# reads the snapshot again. Sent after the ingest commits, so the facts are there to read.
FACTS_CHANGED_SIGNAL = "facts_changed"

# Signal: the case moved to another customer (`ContextChanged`), e.g. someone linked the
# unmatched payment that opened it under a provisional customer. The workflow reads the
# new customer's snapshot from then on.
CONTEXT_CHANGED_SIGNAL = "context_changed"

# Update: a person's action on the case (`ApplyActionInput`), with a validator. Returns an
# `ActionResult`-shaped object: the workflow's mode, access stage and next step afterwards.
APPLY_ACTION_UPDATE = "apply_action"

# Query: the workflow's current mode, access stage and next step (`ActionResult` shape).
STATUS_QUERY = "get_status"

# A validator rejects an Update by raising
#     ApplicationError(message, {"errors": [{"field", "code", "message"}]}, type=<code>)
# The Case API answers 422 with `code` = the error type (default below), `detail` = the
# message and `errors` from the details, if any.
DEFAULT_REJECTION_CODE = "action_rejected"


def workflow_id(provider: str, invoice_id: str) -> str:
    """One workflow per invoice: the ID that makes event intake idempotent in Temporal."""
    return f"recovery-{provider}-{invoice_id}"


class RecoveryStart(BaseModel):
    """The workflow's start input. The worker can't read the case store, so the start
    carries what the workflow needs to begin: who the customer is, the policy version the
    case is pinned to, and the case version for its first state write."""

    case_id: str
    customer_id: str
    policy_version: str
    version: int
    event: DomainEvent


class ApplyActionInput(BaseModel):
    """The `apply_action` Update's argument.

    `owner_name` is the new owner's display name for an `assign_owner` action: the Case API
    checks the user exists and fills it in, because the worker can't read users.
    """

    action_id: str
    action: ActionRequest
    actor: Actor
    owner_name: str | None = None


class FactsChanged(BaseModel):
    """The `facts_changed` signal's argument: an ingest batch added facts for the case's
    customer. The workflow reads the snapshot again (under its pinned policy) to see them."""

    customer_id: str
    batch_id: str
    fact_ids: list[str] = []


class ContextChanged(BaseModel):
    """The `context_changed` signal's argument: the case now belongs to `customer_id`.

    The workflow keeps its pinned policy decision (mode, schedule); it reads the new
    customer's snapshot, takes their account owner unless an `assign_owner` already set
    one, and notes the change on the timeline.
    """

    customer_id: str
    previous_customer_id: str
    reason: str | None = None
