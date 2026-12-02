"""`live_status`: ask a running workflow, never fail the read."""

from typing import Any

from temporalio.client import WorkflowExecutionStatus

from recoup_cases.temporal import STATUS_QUERY, live_status


class FakeHandle:
    def __init__(self, status: WorkflowExecutionStatus, result: Any = None, error: bool = False):
        self.status, self.result, self.error = status, result, error
        self.queries: list[str] = []

    async def describe(self, **_: Any) -> Any:
        if self.error:
            raise RuntimeError("unreachable")
        return type("Description", (), {"status": self.status})()

    async def query(self, name: str, **_: Any) -> Any:
        self.queries.append(name)
        return self.result


class FakeClient:
    def __init__(self, handle: FakeHandle):
        self.handle = handle

    def get_workflow_handle(self, workflow_id: str) -> FakeHandle:
        return self.handle


async def test_running_workflow_is_queried() -> None:
    handle = FakeHandle(WorkflowExecutionStatus.RUNNING, {"next_step": None})
    assert await live_status(FakeClient(handle), "wf", 1) == {"next_step": None}  # type: ignore[arg-type]
    assert handle.queries == [STATUS_QUERY]


async def test_finished_workflow_is_not_queried() -> None:
    handle = FakeHandle(WorkflowExecutionStatus.COMPLETED)
    assert await live_status(FakeClient(handle), "wf", 1) is None  # type: ignore[arg-type]
    assert handle.queries == []


async def test_errors_and_no_client_give_none() -> None:
    handle = FakeHandle(WorkflowExecutionStatus.RUNNING, error=True)
    assert await live_status(FakeClient(handle), "wf", 1) is None  # type: ignore[arg-type]
    assert await live_status(None, "wf", 1) is None
