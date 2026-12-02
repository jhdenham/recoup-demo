"""The Case API's Temporal client and the live workflow status query.

One `Client` per process, created in the FastAPI lifespan and kept on `app.state.temporal`.
If Temporal isn't reachable at startup the API still starts: it keeps a lazy client that
connects on first use, and reads fall back to the case store.
"""

import asyncio
import logging
from datetime import timedelta
from typing import Any

from temporalio.client import Client, WorkflowExecutionStatus

from recoup_shared.settings import Settings

log = logging.getLogger(__name__)

STATUS_QUERY = "get_status"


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
