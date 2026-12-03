"""Test support for the Case API's Temporal calls: a dev server, a worker and a stand-in workflow.

The stand-in implements the shared workflow contract (`recoup_shared.workflow_contract`)
the way the real recovery workflow must: it accepts the start input, the `event` signal
(ignoring an `event_id` it has seen), the `facts_changed` and `context_changed` signals,
the `get_status` query and the `apply_action` Update with a validator. It records what it
received so tests can check it.
"""

import asyncio
import shutil
import socket
import subprocess
import threading
import time
from collections.abc import Awaitable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any, TypeVar

from temporalio import workflow
from temporalio.client import Client
from temporalio.exceptions import ApplicationError
from temporalio.worker import UnsandboxedWorkflowRunner, Worker

from recoup_shared.workflow_contract import (
    APPLY_ACTION_UPDATE,
    CONTEXT_CHANGED_SIGNAL,
    EVENT_SIGNAL,
    FACTS_CHANGED_SIGNAL,
    STATUS_QUERY,
    TASK_QUEUE,
    WORKFLOW_TYPE,
)

T = TypeVar("T")

# A promise date at or after this is "past the policy limit" for the stand-in's validator.
PROMISE_LIMIT = "2030-01-01"


@workflow.defn(name=WORKFLOW_TYPE)
class StandInRecoveryWorkflow:
    def __init__(self) -> None:
        self.start: dict[str, Any] | None = None
        self.event_ids: list[str] = []
        self.applied: list[str] = []
        self.facts_changed: list[dict[str, Any]] = []
        self.context_changed: list[dict[str, Any]] = []
        self.done = False

    @workflow.run
    async def run(self, start: dict[str, Any]) -> None:
        self.start = start
        await workflow.wait_condition(lambda: self.done)

    @workflow.signal(name=EVENT_SIGNAL)
    def event(self, event: dict[str, Any]) -> None:
        if event["event_id"] in self.event_ids:
            return
        self.event_ids.append(event["event_id"])
        if event["type"] == "payment_succeeded":
            self.done = True

    @workflow.signal(name=FACTS_CHANGED_SIGNAL)
    def on_facts_changed(self, payload: dict[str, Any]) -> None:
        self.facts_changed.append(payload)

    @workflow.signal(name=CONTEXT_CHANGED_SIGNAL)
    def on_context_changed(self, payload: dict[str, Any]) -> None:
        self.context_changed.append(payload)

    @workflow.query(name=STATUS_QUERY)
    def get_status(self) -> dict[str, Any]:
        return {
            "mode": "suspended",
            "access_stage": "full",
            "next_step": None,
            "start": self.start,
            "event_ids": self.event_ids,
            "applied": self.applied,
            "facts_changed": self.facts_changed,
            "context_changed": self.context_changed,
        }

    @workflow.update(name=APPLY_ACTION_UPDATE)
    def apply_action(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.applied.append(payload["action_id"])
        return {
            "mode": "suspended",
            "access_stage": "full",
            "next_step": {
                "type": "resume_collection",
                "at": "2026-12-09T00:00:00Z",
                "description": "Resume if the promise isn't kept",
            },
        }

    @apply_action.validator
    def validate_action(self, payload: dict[str, Any]) -> None:
        action = payload["action"]
        if (action.get("promise_date") or "") >= PROMISE_LIMIT:
            raise ApplicationError(
                "The promise date is past the policy limit.",
                {
                    "errors": [
                        {
                            "field": "promise_date",
                            "code": "max_days_exceeded",
                            "message": "At most 14 days for the enterprise segment.",
                        }
                    ]
                },
                type="promise_date_beyond_limit",
            )


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_for_port(port: int, timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.2)
    raise TimeoutError(f"Temporal dev server didn't open port {port}")


class TemporalHarness:
    """A dev server plus a worker running the stand-in workflow on its own event loop."""

    def __init__(self, address: str) -> None:
        self.address = address
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self._thread.start()
        self.client: Client = self.run(Client.connect(address))
        self._worker = Worker(
            self.client,
            task_queue=TASK_QUEUE,
            workflows=[StandInRecoveryWorkflow],
            workflow_runner=UnsandboxedWorkflowRunner(),
        )
        self._worker_task = asyncio.run_coroutine_threadsafe(self._worker.run(), self.loop)

    def run(self, coro: Awaitable[T]) -> T:
        """Run a coroutine on the harness loop (where its client lives) and wait for it."""
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout=30)  # type: ignore[arg-type]

    def status(self, workflow_id: str) -> dict[str, Any]:
        return self.run(
            self.client.get_workflow_handle(workflow_id).query(
                STATUS_QUERY, rpc_timeout=timedelta(seconds=10)
            )
        )

    def close(self) -> None:
        self.run(self._worker.shutdown())
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(timeout=10)


@contextmanager
def temporal_dev_server() -> Iterator[str | None]:
    """Start `temporal server start-dev` on a free port; yields its address (None: no CLI)."""
    binary = shutil.which("temporal")
    if binary is None:
        yield None
        return
    port = _free_port()
    proc = subprocess.Popen(
        [binary, "server", "start-dev", "--headless", "--ip", "127.0.0.1"]
        + ["--port", str(port), "--log-level", "error"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _wait_for_port(port)
        yield f"127.0.0.1:{port}"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
