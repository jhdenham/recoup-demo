"""The Case API's Temporal client and every call it makes to the recovery workflow.

One `Client` per process, created in the FastAPI lifespan and kept on `app.state.temporal`.
If Temporal isn't reachable at startup the API still starts: it keeps a lazy client that
connects on first use, reads fall back to the case store, and writes answer 503.

Names and payloads come from `recoup_shared.workflow_contract`, which the worker shares.
"""

import asyncio
import logging
from datetime import timedelta
from typing import Any

from temporalio.client import (
    Client,
    WorkflowExecutionStatus,
    WorkflowUpdateFailedError,
)
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import ApplicationError, WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode

from recoup_shared.api_models import DomainEvent
from recoup_shared.settings import Settings
from recoup_shared.workflow_contract import (
    APPLY_ACTION_UPDATE,
    CONTEXT_CHANGED_SIGNAL,
    DEFAULT_REJECTION_CODE,
    EVENT_SIGNAL,
    FACTS_CHANGED_SIGNAL,
    STATUS_QUERY,
    TASK_QUEUE,
    WORKFLOW_TYPE,
    ApplyActionInput,
    ContextChanged,
    FactsChanged,
    RecoveryStart,
)

log = logging.getLogger(__name__)


class TemporalUnavailable(Exception):
    """Temporal couldn't be reached or didn't answer in time (the API answers 503)."""


class WorkflowNotRunning(Exception):
    """The case's workflow doesn't exist or has finished."""


class ActionRejected(Exception):
    """The workflow's `apply_action` validator (or handler) refused the action."""

    def __init__(self, code: str, message: str, errors: list[dict[str, str]] | None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.errors = errors


async def connect_temporal(settings: Settings) -> Client:
    try:
        return await asyncio.wait_for(
            Client.connect(settings.temporal_address, namespace=settings.temporal_namespace),
            timeout=settings.temporal_timeout_seconds,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "Temporal not reachable at %s (%s); continuing with a lazy client",
            settings.temporal_address,
            type(exc).__name__,
        )
        return await Client.connect(
            settings.temporal_address, namespace=settings.temporal_namespace, lazy=True
        )


def _require(client: Client | None) -> Client:
    if client is None:
        raise TemporalUnavailable("No Temporal client")
    return client


async def signal_with_start(
    client: Client | None, workflow_id: str, start: RecoveryStart, event: DomainEvent
) -> bool:
    """Deliver `event` to the case's workflow, starting it with `start` if it isn't running.

    Returns False if the workflow already finished: a completed run is never restarted
    (`ALLOW_DUPLICATE_FAILED_ONLY`), so a late event can't reopen recovery on a resolved
    case. A failed or terminated run may be started again by the next event.
    """
    client = _require(client)
    timeout = Settings().temporal_timeout_seconds
    try:
        await client.start_workflow(
            WORKFLOW_TYPE,
            start.model_dump(mode="json"),
            id=workflow_id,
            task_queue=TASK_QUEUE,
            id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE_FAILED_ONLY,
            start_signal=EVENT_SIGNAL,
            start_signal_args=[event.model_dump(mode="json")],
            rpc_timeout=timedelta(seconds=timeout),
        )
    except WorkflowAlreadyStartedError:
        return False
    except Exception as exc:
        raise TemporalUnavailable(f"{type(exc).__name__}: {exc}") from exc
    return True


async def _signal_running(
    client: Client | None, workflow_id: str, signal: str, payload: dict[str, Any]
) -> bool:
    """Signal a running workflow. Returns False if it isn't running (nothing to tell).
    Raises `TemporalUnavailable` if Temporal can't be reached."""
    client = _require(client)
    timeout = Settings().temporal_timeout_seconds
    handle = client.get_workflow_handle(workflow_id)
    try:
        await handle.signal(signal, payload, rpc_timeout=timedelta(seconds=timeout))
    except RPCError as exc:
        if exc.status == RPCStatusCode.NOT_FOUND:
            return False
        raise TemporalUnavailable(f"{exc.status.name}: {exc.message}") from exc
    except Exception as exc:
        raise TemporalUnavailable(f"{type(exc).__name__}: {exc}") from exc
    return True


async def signal_facts_changed(
    client: Client | None, workflow_id: str, payload: FactsChanged
) -> bool:
    """Tell a running case workflow its customer's facts changed."""
    return await _signal_running(
        client, workflow_id, FACTS_CHANGED_SIGNAL, payload.model_dump(mode="json")
    )


async def signal_context_changed(
    client: Client | None, workflow_id: str, payload: ContextChanged
) -> bool:
    """Tell a running case workflow its case now belongs to another customer."""
    return await _signal_running(
        client, workflow_id, CONTEXT_CHANGED_SIGNAL, payload.model_dump(mode="json")
    )


def _rejection(error: BaseException | None) -> ActionRejected:
    if isinstance(error, ApplicationError):
        details = error.details[0] if error.details else None
        errors = details.get("errors") if isinstance(details, dict) else None
        return ActionRejected(error.type or DEFAULT_REJECTION_CODE, error.message, errors)
    return ActionRejected(DEFAULT_REJECTION_CODE, str(error or "The workflow rejected it."), None)


async def apply_action(
    client: Client | None, workflow_id: str, payload: ApplyActionInput, update_id: str
) -> dict[str, Any]:
    """Send the `apply_action` Update and return the workflow's result.

    `update_id` comes from the request's Idempotency-Key, so Temporal applies a retried
    request once even if the API crashed after the Update succeeded.
    """
    client = _require(client)
    timeout = Settings().temporal_update_timeout_seconds
    handle = client.get_workflow_handle(workflow_id)
    try:
        result = await handle.execute_update(
            APPLY_ACTION_UPDATE,
            payload.model_dump(mode="json"),
            id=update_id,
            rpc_timeout=timedelta(seconds=timeout),
        )
    except WorkflowUpdateFailedError as exc:
        raise _rejection(exc.cause) from exc
    except RPCError as exc:
        if exc.status in (RPCStatusCode.NOT_FOUND, RPCStatusCode.FAILED_PRECONDITION):
            raise WorkflowNotRunning(exc.message) from exc
        raise TemporalUnavailable(f"{exc.status.name}: {exc.message}") from exc
    except Exception as exc:
        raise TemporalUnavailable(f"{type(exc).__name__}: {exc}") from exc
    return result if isinstance(result, dict) else {}


async def live_status(
    client: Client | None, workflow_id: str, timeout_seconds: float
) -> dict[str, Any] | None:
    """The running workflow's `get_status` result, or None if it isn't running or can't be asked."""
    if client is None:
        return None
    rpc_timeout = timedelta(seconds=timeout_seconds)

    async def ask() -> dict[str, Any] | None:
        handle = client.get_workflow_handle(workflow_id)
        description = await handle.describe(rpc_timeout=rpc_timeout)
        if description.status != WorkflowExecutionStatus.RUNNING:
            return None
        result = await handle.query(STATUS_QUERY, rpc_timeout=rpc_timeout)
        return result if isinstance(result, dict) else None

    try:
        return await asyncio.wait_for(ask(), timeout=timeout_seconds)
    except Exception as exc:  # noqa: BLE001
        log.info("No live status for %s (%s)", workflow_id, type(exc).__name__)
        return None
