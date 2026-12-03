"""`RecoveryWorkflow` on Temporal's time-skipping test server, with fake activities.

The fakes record every call, so the tests check what the workflow would send to the Case
API, Slack and entitlements. Policy days are real days (86400 s); the tests skip time.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from temporalio import activity
from temporalio.client import WorkflowHandle, WorkflowUpdateFailedError
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from recoup_shared.api_models import CaseStateWrite
from recoup_shared.workflow_contract import (
    APPLY_ACTION_UPDATE,
    CONTEXT_CHANGED_SIGNAL,
    EVENT_SIGNAL,
    FACTS_CHANGED_SIGNAL,
    STATUS_QUERY,
    TASK_QUEUE,
    WORKFLOW_TYPE,
    RecoveryStart,
)
from recoup_worker.workflows import RecoveryWorkflow

DAY = timedelta(days=1)
CASE_ID = "cas_01JDEMO0000000000000000000"
CUSTOMER_ID = "cus_01JDEMO0000000000000000000"

ENTERPRISE = {
    "policy_version": "2026-11-28.1",
    "segment": "enterprise",
    "start_mode": "suspended",
    "grace_days": 30,
    "retry_schedule_days": [7, 14, 21],
    "access_stages": [{"stage": "read_only", "after_days": 60}],
    "owner_outreach": True,
    "paused_for_billing_ticket": False,
    "reasons": ["Enterprise segment starts suspended"],
}
SELF_SERVE = {
    **ENTERPRISE,
    "segment": "self_serve",
    "start_mode": "delegated",
    "grace_days": 7,
    "retry_schedule_days": [1, 3, 5, 7],
    "access_stages": [
        {"stage": "read_only", "after_days": 7},
        {"stage": "locked", "after_days": 21},
    ],
    "owner_outreach": False,
}
PAUSED = {**ENTERPRISE, "paused_for_billing_ticket": True}


class FakeActivities:
    """Stand-ins for `RecoveryActivities`, under the same activity names."""

    def __init__(self, decision: dict[str, Any], owner_silence_days: int | None = 3) -> None:
        self.decision = decision
        self.owner_silence_days = owner_silence_days
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.writes: list[dict[str, Any]] = []
        self.keys: list[str] = []
        self.charge_status = "declined"
        self.snapshot_hash = "sha256:test"
        self.snapshot_flags: list[dict[str, Any]] = []
        self.stored: list[tuple[str, dict[str, Any]]] = []  # (key, recommendation)
        self.store_fails = False
        # Customers other than Northwind: ID -> (display name, account owner or None).
        self.customers: dict[str, tuple[str, dict[str, str] | None]] = {}

    @activity.defn(name="get_snapshot")
    async def get_snapshot(self, customer_id: str, policy_version: str) -> dict[str, Any]:
        self.calls.append(("get_snapshot", (customer_id, policy_version)))
        now = datetime.now(UTC).isoformat()
        name, owner = self.customers.get(
            customer_id,
            ("Northwind Analytics", {"id": "usr_owner_dana", "display_name": "Dana Ortiz"}),
        )
        return {
            "customer": {
                "id": customer_id,
                "display_name": name,
                "segment": self.decision["segment"],
                "account_owner_id": owner["id"] if owner else None,
                "status": "active",
                "created_at": now,
                "updated_at": now,
            },
            "as_of": now,
            "snapshot_hash": self.snapshot_hash,
            "policy_version": policy_version,
            "flags": self.snapshot_flags,
            "facts": [],
            "account_owner": owner,
            "stale": False,
        }

    @activity.defn(name="evaluate_policy")
    async def evaluate_policy(self, *args: Any) -> dict[str, Any]:
        self.calls.append(("evaluate_policy", args))
        return self.decision

    @activity.defn(name="get_segment_policy")
    async def get_segment_policy(self, policy_version: str, segment: str) -> dict[str, Any]:
        self.calls.append(("get_segment_policy", (policy_version, segment)))
        return {
            "segment_policy": {
                "start_mode": self.decision["start_mode"],
                "grace_days": self.decision["grace_days"],
                "access_stages": self.decision["access_stages"],
                "owner_outreach": self.decision["owner_outreach"],
                "owner_silence_days": self.owner_silence_days,
                "max_promise_days": 14,
            },
            "day_seconds": DAY.total_seconds(),
        }

    @activity.defn(name="write_state")
    async def write_state(
        self, case_id: str, idempotency_key: str, body: dict[str, Any]
    ) -> dict[str, Any]:
        CaseStateWrite.model_validate(body)  # what the real activity checks
        self.writes.append(body)
        self.keys.append(idempotency_key)
        return {"id": case_id, "version": body["expected_version"] + 1}

    @activity.defn(name="notify_owner")
    async def notify_owner(self, case_id: str, text: str) -> list[str]:
        self.calls.append(("notify_owner", (case_id, text)))
        return ["email", "Slack"]

    @activity.defn(name="set_access")
    async def set_access(self, case_id: str, stage: str) -> None:
        self.calls.append(("set_access", (case_id, stage)))

    @activity.defn(name="charge")
    async def charge(self, invoice_id: str, amount: int, currency: str) -> dict[str, Any]:
        self.calls.append(("charge", (invoice_id, amount, currency)))
        if self.charge_status == "succeeded":
            return {"status": "succeeded", "decline_code": None}
        return {"status": "declined", "decline_code": "requires_payment_method"}

    @activity.defn(name="assess_case")
    async def assess_case(
        self, case_id: str, snapshot: dict[str, Any], segment_policy: dict[str, Any]
    ) -> dict[str, Any]:
        self.calls.append(("assess_case", (case_id, snapshot["snapshot_hash"], segment_policy)))
        return {
            "suggestion": {"grace_days": 0, "route_to": "account_owner"},
            "reasons": ["No model is configured, so this uses rules only."],
            "facts_as_of": snapshot["as_of"],
            "snapshot_hash": snapshot["snapshot_hash"],
            "policy_version": snapshot["policy_version"],
            "model": "rules",
        }

    @activity.defn(name="store_recommendation")
    async def store_recommendation(
        self, case_id: str, idempotency_key: str, body: dict[str, Any]
    ) -> dict[str, Any]:
        if self.store_fails:
            raise ApplicationError("Case not found", type="http_404", non_retryable=True)
        self.stored.append((idempotency_key, body))
        return {"id": "rec_01JDEMO0000000000000000000", **body}

    def all(self) -> list[Any]:
        return [
            self.assess_case,
            self.store_recommendation,
            self.get_snapshot,
            self.evaluate_policy,
            self.get_segment_policy,
            self.write_state,
            self.notify_owner,
            self.set_access,
            self.charge,
        ]

    def called(self, name: str) -> list[tuple[Any, ...]]:
        return [args for n, args in self.calls if n == name]

    def entries(self) -> list[tuple[str, str]]:
        return [(e["type"], e["summary"]) for w in self.writes for e in w["timeline"]]


def _event(event_type: str = "payment_failed", **fields: Any) -> dict[str, Any]:
    return {
        "event_id": f"evt_{uuid.uuid4().hex[:16]}",
        "type": event_type,
        "provider": "stripe",
        "occurred_at": datetime.now(UTC).isoformat(),
        "invoice_id": "in_hero",
        "provider_customer_id": "cus_Qx81NwAnLy7ix",
        "amount_due": 1_200_000,
        "currency": "usd",
        **fields,
    }


async def _settle() -> None:
    """Let any activity a timer started finish, before asserting that nothing happened."""
    await asyncio.sleep(0.5)


async def _until(check: Callable[[], bool], what: str) -> None:
    for _ in range(200):
        if check():
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"Timed out waiting for {what}")


@pytest.fixture
async def env() -> AsyncIterator[WorkflowEnvironment]:
    async with await WorkflowEnvironment.start_time_skipping() as env:
        yield env


class Run:
    def __init__(self, env: WorkflowEnvironment, fakes: FakeActivities) -> None:
        self.env = env
        self.fakes = fakes
        self.handle: WorkflowHandle[Any, Any]

    async def start(self, first: dict[str, Any]) -> None:
        """Start the way the Case API does: signal-with-start, the event in both places."""
        start = RecoveryStart.model_validate(
            {
                "case_id": CASE_ID,
                "customer_id": CUSTOMER_ID,
                "policy_version": "2026-11-28.1",
                "version": 1,
                "event": first,
            }
        )
        self.handle = await self.env.client.start_workflow(
            WORKFLOW_TYPE,
            start.model_dump(mode="json"),
            id=f"recovery-stripe-{uuid.uuid4().hex}",
            task_queue=TASK_QUEUE,
            start_signal=EVENT_SIGNAL,
            start_signal_args=[first],
        )
        await self.writes(1)

    async def writes(self, count: int) -> None:
        await _until(lambda: len(self.fakes.writes) >= count, f"{count} state writes")

    async def signal(self, event: dict[str, Any]) -> None:
        await self.handle.signal(EVENT_SIGNAL, event)

    async def act(
        self, action: dict[str, Any], action_id: str | None = None, **extra: Any
    ) -> dict[str, Any]:
        """Send `apply_action` the way the Case API does (a new Update ID every time)."""
        payload = {
            "action_id": action_id or f"act_{uuid.uuid4().hex[:16]}",
            "action": {"reason": "Logged from the test", **action},
            "actor": {"type": "user", "id": "usr_owner_dana", "display_name": "Dana Ortiz"},
            **extra,
        }
        return await self.handle.execute_update(APPLY_ACTION_UPDATE, payload)

    async def rejection(self, action: dict[str, Any]) -> ApplicationError:
        with pytest.raises(WorkflowUpdateFailedError) as failed:
            await self.act(action)
        assert isinstance(failed.value.cause, ApplicationError)
        return failed.value.cause

    async def today(self) -> date:
        return (await self.env.get_current_time()).astimezone(UTC).date()

    async def status(self) -> dict[str, Any]:
        return await self.handle.query(STATUS_QUERY)

    @property
    def last(self) -> dict[str, Any]:
        return self.fakes.writes[-1]


async def _run(env: WorkflowEnvironment, fakes: FakeActivities, test: Callable[[Run], Any]) -> None:
    async with Worker(
        env.client, task_queue=TASK_QUEUE, workflows=[RecoveryWorkflow], activities=fakes.all()
    ):
        await test(Run(env, fakes))


async def test_hero_failure_suspends_alerts_counts_and_recovers(env: WorkflowEnvironment) -> None:
    fakes = FakeActivities(ENTERPRISE)

    async def test(run: Run) -> None:
        first = _event()
        await run.start(first)
        write = run.last
        assert write["expected_version"] == 1
        assert write["state"] == "active"
        assert write["mode"] == "suspended"
        assert write["suspension_reason"] == "owner_outreach"
        assert write["access_stage"] == "full"
        assert write["attempt_count"] == 1
        assert [e["type"] for e in write["timeline"]] == ["mode_changed", "owner_alerted"]
        assert write["timeline"][1]["summary"] == "Dana Ortiz alerted by email and Slack"
        assert write["timeline"][0]["data"]["reasons"] == ENTERPRISE["reasons"]
        assert write["next_step"]["type"] == "owner_reminder"
        assert len(fakes.called("notify_owner")) == 1
        # The pinned version goes to both reads.
        assert fakes.called("get_snapshot")[0] == (CUSTOMER_ID, "2026-11-28.1")
        assert fakes.called("evaluate_policy")[0][1] == "2026-11-28.1"

        status = await run.status()
        assert status["mode"] == "suspended"
        assert status["access_stage"] == "full"
        assert status["next_step"]["type"] == "owner_reminder"
        assert status["next_step"]["at"] is not None

        # A redelivered event is ignored; a new failure counts.
        await run.signal(first)
        await run.signal(_event(amount_due=1_250_000))
        await run.writes(2)
        assert run.last["attempt_count"] == 2
        assert run.last["amount_due"] == 1_250_000
        assert run.last["expected_version"] == 2

        await run.signal(_event("payment_succeeded"))
        result = await run.handle.result()
        assert result["resolution"] == "recovered"
        assert len(fakes.writes) == 3
        final = run.last
        assert final["state"] == "resolved"
        assert final["resolution"] == "recovered"
        assert final["access_stage"] == "full"
        assert final["next_step"] is None
        assert final["timeline"][-1]["type"] == "case_resolved"

        run_id = run.handle.result_run_id
        assert fakes.keys == [f"{run_id}:1", f"{run_id}:2", f"{run_id}:3"]

    await _run(env, fakes, test)


async def test_open_billing_ticket_holds_outreach(env: WorkflowEnvironment) -> None:
    fakes = FakeActivities(PAUSED)

    async def test(run: Run) -> None:
        await run.start(_event())
        assert run.last["mode"] == "suspended"
        assert run.last["suspension_reason"] == "support_pause"
        assert any("open billing ticket" in s for _, s in fakes.entries())
        assert run.last["next_step"]["type"] == "resume_collection"

        await run.env.sleep(70 * DAY)  # past every policy timer
        await _settle()
        assert fakes.called("notify_owner") == []
        assert fakes.called("set_access") == []
        assert fakes.called("charge") == []
        assert len(fakes.writes) == 1

    await _run(env, fakes, test)


async def test_owner_silence_reminds_then_escalates_to_managed(env: WorkflowEnvironment) -> None:
    fakes = FakeActivities(ENTERPRISE, owner_silence_days=3)

    async def test(run: Run) -> None:
        await run.start(_event())

        await run.env.sleep(3 * DAY + timedelta(hours=1))
        await run.writes(2)
        assert run.last["timeline"][0]["type"] == "owner_alerted"
        assert "reminded" in run.last["timeline"][0]["summary"]
        assert run.last["mode"] == "suspended"
        assert len(fakes.called("notify_owner")) == 2

        await run.env.sleep(3 * DAY)
        await run.writes(3)
        assert [e["type"] for e in run.last["timeline"]] == ["owner_alerted", "mode_changed"]
        assert "escalated to finance" in run.last["timeline"][0]["summary"]
        assert run.last["mode"] == "managed"
        assert run.last["suspension_reason"] is None
        assert run.last["next_step"]["type"] == "charge_attempt"

        # Day 7: the first managed charge attempt.
        await run.env.sleep(DAY)
        await run.writes(4)
        assert run.last["attempt_count"] == 2
        assert run.last["timeline"][0]["type"] == "notice_sent"
        assert fakes.called("charge") == [("in_hero", 1_200_000, "usd")]

    await _run(env, fakes, test)


async def test_access_never_reduced_while_suspended(env: WorkflowEnvironment) -> None:
    fakes = FakeActivities(ENTERPRISE, owner_silence_days=None)

    async def test(run: Run) -> None:
        await run.start(_event())
        await run.env.sleep(90 * DAY)  # read-only is due on day 60
        await _settle()
        assert fakes.called("set_access") == []
        assert (await run.status())["access_stage"] == "full"
        assert len(fakes.writes) == 1

    await _run(env, fakes, test)


async def test_delegated_access_stages_and_restore_on_payment(env: WorkflowEnvironment) -> None:
    fakes = FakeActivities(SELF_SERVE)

    async def test(run: Run) -> None:
        await run.start(_event())
        assert run.last["mode"] == "delegated"
        assert run.last["next_step"]["type"] == "access_downgrade"
        assert fakes.called("notify_owner") == []  # no owner outreach for this segment
        assert fakes.called("charge") == []  # the provider retries in delegated mode

        await run.env.sleep(7 * DAY + timedelta(hours=1))
        await run.writes(2)
        assert run.last["access_stage"] == "read_only"
        assert run.last["timeline"][0]["type"] == "access_changed"
        assert fakes.called("set_access") == [(CASE_ID, "read_only")]

        await run.signal(_event("payment_succeeded"))
        await run.handle.result()
        assert fakes.called("set_access")[-1] == (CASE_ID, "full")
        assert run.last["access_stage"] == "full"
        assert [e["type"] for e in run.last["timeline"]] == ["access_changed", "case_resolved"]

    await _run(env, fakes, test)


def _promise(promise_date: date) -> dict[str, Any]:
    return {
        "type": "log_outcome",
        "outcome": "promise_to_pay",
        "promise_date": promise_date.isoformat(),
    }


async def test_promise_suspends_then_resumes_managed_and_charges(env: WorkflowEnvironment) -> None:
    fakes = FakeActivities(ENTERPRISE, owner_silence_days=3)

    async def test(run: Run) -> None:
        await run.start(_event())
        promised = await run.today() + timedelta(days=5)
        due = datetime(promised.year, promised.month, promised.day, 15, tzinfo=UTC)

        result = await run.act(_promise(promised))
        assert result["mode"] == "suspended"
        assert result["next_step"]["type"] == "resume_collection"
        assert datetime.fromisoformat(result["next_step"]["at"]) == due

        await run.writes(2)
        assert run.last["mode"] == "suspended"
        assert run.last["suspension_reason"] == "promise_to_pay"
        assert run.last["next_step"]["type"] == "resume_collection"
        assert datetime.fromisoformat(run.last["next_step"]["at"]) == due
        assert run.last["timeline"][0]["type"] == "mode_changed"
        assert "promise to pay by" in run.last["timeline"][0]["summary"]

        # The owner acted: no reminder on day 3, and nothing else before the promise is due.
        await run.env.sleep(4 * DAY)
        await _settle()
        assert len(fakes.called("notify_owner")) == 1
        assert len(fakes.writes) == 2

        await run.env.sleep(2 * DAY)
        await run.writes(4)
        mode_change, charge = fakes.writes[-2], fakes.writes[-1]
        assert mode_change["mode"] == "managed"
        assert mode_change["suspension_reason"] is None
        assert "passed unpaid" in mode_change["timeline"][0]["summary"]
        assert fakes.called("charge") == [("in_hero", 1_200_000, "usd")]
        assert charge["timeline"][0]["type"] == "notice_sent"
        assert charge["attempt_count"] == 2
        assert charge["next_step"]["type"] == "charge_attempt"  # the retry schedule resumes

    await _run(env, fakes, test)


async def test_payment_during_promise_resolves_without_charging(env: WorkflowEnvironment) -> None:
    fakes = FakeActivities(ENTERPRISE, owner_silence_days=3)

    async def test(run: Run) -> None:
        await run.start(_event())
        await run.act(_promise(await run.today() + timedelta(days=5)))
        await run.writes(2)

        await run.env.sleep(2 * DAY)
        await run.signal(_event("payment_succeeded"))
        result = await run.handle.result()
        assert result["resolution"] == "recovered"
        assert run.last["state"] == "resolved"
        assert fakes.called("charge") == []

    await _run(env, fakes, test)


async def test_validator_rejects_bad_promises_and_unbuilt_actions(env: WorkflowEnvironment) -> None:
    fakes = FakeActivities(ENTERPRISE)  # max_promise_days = 14

    async def test(run: Run) -> None:
        await run.start(_event())
        today = await run.today()

        beyond = await run.rejection(_promise(today + timedelta(days=20)))
        assert beyond.type == "promise_date_beyond_limit"
        assert beyond.message == "The promise date is past the policy limit."
        assert beyond.details[0]["errors"] == [
            {
                "field": "promise_date",
                "code": "max_days_exceeded",
                "message": "Policy 2026-11-28.1 allows at most 14 days for the "
                "enterprise segment (this is 20).",
            }
        ]

        past = await run.rejection(_promise(today - timedelta(days=1)))
        assert past.type == "promise_date_in_past"

        write_off = await run.rejection({"type": "write_off", "amount": 100})
        assert write_off.type == "action_not_supported"
        assert write_off.message == "The recovery workflow can't apply write_off yet."

        # The limit itself is fine, and nothing rejected reached the case.
        assert len(fakes.writes) == 1
        await run.act(_promise(today + timedelta(days=14)))
        await run.writes(2)

    await _run(env, fakes, test)


# ── Support actions ──

NO_STAGES = {**SELF_SERVE, "access_stages": []}


def _at(step: dict[str, Any]) -> datetime:
    return datetime.fromisoformat(step["at"])


def _close(a: datetime, b: datetime) -> bool:
    """Equal but for the real seconds that pass between the test's reads and the workflow's."""
    return abs(a - b) < timedelta(minutes=1)


def _mode_changes(fakes: FakeActivities) -> list[str]:
    return [s for t, s in fakes.entries() if t == "mode_changed"]


async def test_pause_suspends_then_resumes_on_its_own(env: WorkflowEnvironment) -> None:
    fakes = FakeActivities(SELF_SERVE)

    async def test(run: Run) -> None:
        await run.start(_event())
        now = await run.env.get_current_time()

        result = await run.act({"type": "pause", "pause_days": 3})
        assert result["mode"] == "suspended"
        assert result["next_step"]["type"] == "resume_collection"
        assert _close(_at(result["next_step"]), now + 3 * DAY)

        await run.writes(2)
        assert run.last["mode"] == "suspended"
        assert run.last["suspension_reason"] == "support_pause"
        assert run.last["next_step"] == result["next_step"]
        assert run.last["timeline"][0]["type"] == "mode_changed"
        assert run.last["timeline"][0]["summary"] == (
            "Collection paused by Dana Ortiz for 3 days. Durable timer set."
        )

        await run.env.sleep(3 * DAY + timedelta(minutes=5))
        await run.writes(3)
        assert run.last["mode"] == "managed"
        assert run.last["suspension_reason"] is None
        assert run.last["next_step"]["type"] == "charge_attempt"
        assert run.last["timeline"][0]["summary"].startswith("Support pause ended: switched")

        await run.env.sleep(timedelta(hours=1))
        await run.writes(4)
        assert fakes.called("charge") == [("in_hero", 1_200_000, "usd")]
        assert fakes.called("set_access") == []  # read-only isn't due until day 7

    await _run(env, fakes, test)


async def test_resume_switches_to_managed_and_cancels_the_pause(env: WorkflowEnvironment) -> None:
    fakes = FakeActivities(SELF_SERVE)

    async def test(run: Run) -> None:
        await run.start(_event())
        await run.act({"type": "pause", "pause_days": 10})
        await run.writes(2)

        # Read-only is due on day 7, but access is never reduced while paused.
        await run.env.sleep(8 * DAY)
        await _settle()
        assert fakes.called("set_access") == []
        assert fakes.called("charge") == []
        assert len(fakes.writes) == 2

        now = await run.env.get_current_time()
        result = await run.act({"type": "resume"})
        assert result["mode"] == "managed"
        # The overdue read-only stage runs first; then the charge an hour out.
        await run.writes(4)
        resumed = next(w for w in fakes.writes if w["mode"] == "managed")
        assert resumed["suspension_reason"] is None
        assert resumed["timeline"][0]["summary"].startswith("Dana Ortiz resumed collection")
        assert resumed["next_step"]["type"] in ("access_downgrade", "charge_attempt")
        status = await run.status()
        assert status["next_step"]["type"] == "charge_attempt"
        assert _close(_at(status["next_step"]), now + timedelta(hours=1))

        # The pause timer (day 10) never fires.
        await run.env.sleep(5 * DAY)
        await _settle()
        assert not any("pause ended" in s for s in _mode_changes(fakes))
        assert len(_mode_changes(fakes)) == 3  # started, paused, resumed

    await _run(env, fakes, test)


async def test_extend_grace_moves_the_access_stages(env: WorkflowEnvironment) -> None:
    fakes = FakeActivities(SELF_SERVE)

    async def test(run: Run) -> None:
        await run.start(_event())
        before = run.last["next_step"]
        assert before["type"] == "access_downgrade"

        result = await run.act({"type": "extend_grace", "extra_days": 5})
        assert result["next_step"]["type"] == "access_downgrade"
        assert _at(result["next_step"]) == _at(before) + 5 * DAY
        assert result["next_step"]["description"].endswith("(grace +5d)")
        await run.writes(2)
        assert run.last["next_step"] == result["next_step"]
        entry = run.last["timeline"][0]
        assert entry["type"] == "access_changed"
        assert entry["summary"] == (
            "Grace extended by 5 days by Dana Ortiz: read-only access now on day 12"
        )
        assert entry["data"]["moved"] == [
            {"stage": "read_only", "from_day": 7, "to_day": 12},
            {"stage": "locked", "from_day": 21, "to_day": 26},
        ]

        await run.env.sleep(8 * DAY)
        await _settle()
        assert fakes.called("set_access") == []

        await run.env.sleep(4 * DAY + timedelta(hours=1))  # day 12
        await run.writes(3)
        assert fakes.called("set_access") == [(CASE_ID, "read_only")]
        assert "on day 12" in run.last["timeline"][0]["summary"]
        assert run.last["next_step"]["type"] == "access_downgrade"  # locked, now day 26
        assert _at(run.last["next_step"]) == _at(before) + 19 * DAY

    await _run(env, fakes, test)


async def test_waive_restores_full_access_and_cancels_the_next_stage(
    env: WorkflowEnvironment,
) -> None:
    fakes = FakeActivities(SELF_SERVE)

    async def test(run: Run) -> None:
        await run.start(_event())
        await run.env.sleep(7 * DAY + timedelta(hours=1))
        await run.writes(2)
        assert run.last["access_stage"] == "read_only"

        result = await run.act({"type": "waive", "waive": "access_downgrade"})
        assert result["access_stage"] == "full"
        assert fakes.called("set_access") == [(CASE_ID, "read_only"), (CASE_ID, "full")]
        await run.writes(3)
        assert run.last["access_stage"] == "full"
        entry = run.last["timeline"][0]
        assert entry["type"] == "access_changed"
        assert (
            entry["summary"] == "Access restored to full: Dana Ortiz waived the read-only downgrade"
        )
        assert entry["data"] == {
            "from": "read_only",
            "to": "full",
            "cancelled_stage": "locked",
            "waived": True,
        }

        # Locked (day 21) was cancelled.
        await run.env.sleep(20 * DAY)
        await _settle()
        assert len(fakes.called("set_access")) == 2
        assert (await run.status())["access_stage"] == "full"

    await _run(env, fakes, test)


async def test_waive_before_a_downgrade_cancels_it(env: WorkflowEnvironment) -> None:
    fakes = FakeActivities(SELF_SERVE)

    async def test(run: Run) -> None:
        await run.start(_event())
        result = await run.act({"type": "waive", "waive": "access_downgrade"})
        assert result["access_stage"] == "full"
        assert result["next_step"]["description"] == "Reduce access to locked"
        await run.writes(2)
        assert run.last["timeline"][0]["summary"] == (
            "Dana Ortiz waived the read-only downgrade due on day 7; access stays full"
        )
        assert fakes.called("set_access") == []

        await run.env.sleep(8 * DAY)
        await _settle()
        assert fakes.called("set_access") == []

    await _run(env, fakes, test)


async def test_waive_late_fee_changes_nothing(env: WorkflowEnvironment) -> None:
    fakes = FakeActivities(SELF_SERVE)

    async def test(run: Run) -> None:
        await run.start(_event())
        result = await run.act({"type": "waive", "waive": "late_fee"})
        assert result == await run.status()
        await _settle()
        assert len(fakes.writes) == 1

    await _run(env, fakes, test)


async def test_duplicate_action_id_applies_once(env: WorkflowEnvironment) -> None:
    fakes = FakeActivities(SELF_SERVE)

    async def test(run: Run) -> None:
        await run.start(_event())
        pause = {"type": "pause", "pause_days": 3}
        first = await run.act(pause, action_id="act_dup")
        second = await run.act(pause, action_id="act_dup")
        assert second == first
        await run.writes(2)
        await _settle()
        assert len(fakes.writes) == 2

        # Still the first answer once the state has moved on, not a rejection.
        await run.act({"type": "resume"})
        await run.writes(3)
        assert await run.act(pause, action_id="act_dup") == first

    await _run(env, fakes, test)


async def test_validator_rejects_support_actions_the_state_does_not_allow(
    env: WorkflowEnvironment,
) -> None:
    fakes = FakeActivities(SELF_SERVE)

    async def test(run: Run) -> None:
        await run.start(_event())
        resume = await run.rejection({"type": "resume"})
        assert resume.type == "action_not_allowed"
        assert resume.message == "resume is not available while the case is delegated."

        await run.act({"type": "pause", "pause_days": 2})
        pause = await run.rejection({"type": "pause", "pause_days": 2})
        assert pause.type == "action_not_allowed"
        assert pause.message == (
            "pause is not available while the case is suspended (support_pause)."
        )
        await run.act({"type": "resume"})

        await run.env.sleep(22 * DAY)  # read-only on day 7, locked on day 21
        await _until(lambda: (CASE_ID, "locked") in fakes.called("set_access"), "locked")
        locked = await run.rejection({"type": "extend_grace", "extra_days": 5})
        assert locked.type == "action_not_allowed"
        assert locked.message == "extend_grace is not available once access is locked."

        writes = len(fakes.writes)
        await _settle()
        assert len(fakes.writes) == writes  # nothing rejected reached the case

    await _run(env, fakes, test)


async def test_validator_rejects_pause_while_suspended_for_owner_outreach(
    env: WorkflowEnvironment,
) -> None:
    fakes = FakeActivities(ENTERPRISE)

    async def test(run: Run) -> None:
        await run.start(_event())
        pause = await run.rejection({"type": "pause", "pause_days": 3})
        assert pause.type == "action_not_allowed"
        assert pause.message == (
            "pause is not available while the case is suspended (owner_outreach)."
        )
        # Resume is allowed: owner outreach isn't a dispute.
        assert (await run.act({"type": "resume"}))["mode"] == "managed"

    await _run(env, fakes, test)


async def test_validator_rejects_when_no_access_change_is_pending(
    env: WorkflowEnvironment,
) -> None:
    fakes = FakeActivities(NO_STAGES)

    async def test(run: Run) -> None:
        await run.start(_event())
        extend = await run.rejection({"type": "extend_grace", "extra_days": 5})
        assert extend.type == "nothing_to_extend"
        assert extend.details[0]["errors"][0]["field"] == "extra_days"
        waive = await run.rejection({"type": "waive", "waive": "access_downgrade"})
        assert waive.type == "nothing_to_waive"
        await _settle()
        assert len(fakes.writes) == 1

    await _run(env, fakes, test)


# ── Owner actions ──

NO_STAGES_ENTERPRISE = {**ENTERPRISE, "access_stages": []}
MARCO = {"type": "assign_owner", "owner_id": "usr_owner_marco"}


def _outcome(outcome: str) -> dict[str, Any]:
    return {"type": "log_outcome", "outcome": outcome}


async def test_start_outreach_holds_and_restarts_the_reminder(env: WorkflowEnvironment) -> None:
    fakes = FakeActivities(ENTERPRISE, owner_silence_days=3)

    async def test(run: Run) -> None:
        await run.start(_event())
        await run.env.sleep(DAY)
        now = await run.env.get_current_time()

        result = await run.act({"type": "start_outreach", "channel": "phone"})
        assert result["mode"] == "suspended"
        assert result["next_step"]["type"] == "owner_reminder"
        assert _close(_at(result["next_step"]), now + 3 * DAY)
        assert "no outcome is logged" in result["next_step"]["description"]

        await run.writes(2)
        assert run.last["mode"] == "suspended"
        assert run.last["suspension_reason"] == "owner_outreach"
        assert run.last["next_step"] == result["next_step"]
        assert run.last["timeline"][0]["type"] == "mode_changed"
        assert run.last["timeline"][0]["summary"] == (
            "Dana Ortiz started outreach by phone. Automated messages are held."
        )
        assert "owner_id" not in run.last  # the owner didn't change

        # The day-3 reminder was restarted: nothing on day 3, a reminder on day 4.
        await run.env.sleep(2 * DAY + timedelta(hours=12))
        await _settle()
        assert len(fakes.called("notify_owner")) == 1
        await run.env.sleep(DAY)
        await run.writes(3)
        assert "no outcome logged" in run.last["timeline"][0]["summary"]
        assert len(fakes.called("notify_owner")) == 2
        assert fakes.called("charge") == []

    await _run(env, fakes, test)


async def test_card_updated_switches_to_managed_and_a_charge_recovers(
    env: WorkflowEnvironment,
) -> None:
    fakes = FakeActivities(ENTERPRISE, owner_silence_days=3)
    fakes.charge_status = "succeeded"

    async def test(run: Run) -> None:
        await run.start(_event())
        now = await run.env.get_current_time()

        result = await run.act(_outcome("card_updated"))
        assert result["mode"] == "managed"
        assert result["next_step"]["type"] == "charge_attempt"
        assert _close(_at(result["next_step"]), now + timedelta(hours=1))
        await run.writes(2)
        assert run.last["mode"] == "managed"
        assert run.last["suspension_reason"] is None
        assert run.last["timeline"][0]["summary"].startswith(
            "Dana Ortiz logged that the card was updated: switched from suspended to managed"
        )

        await run.env.sleep(timedelta(hours=1, minutes=5))
        result = await run.handle.result()
        assert result["resolution"] == "recovered"
        assert fakes.called("charge") == [("in_hero", 1_200_000, "usd")]
        assert run.last["state"] == "resolved"
        assert run.last["timeline"][-1]["type"] == "case_resolved"

    await _run(env, fakes, test)


async def test_card_updated_restarts_the_silence_timer(env: WorkflowEnvironment) -> None:
    fakes = FakeActivities(ENTERPRISE, owner_silence_days=3)

    async def test(run: Run) -> None:
        await run.start(_event())
        await run.env.sleep(2 * DAY)
        await run.act(_outcome("card_updated"))
        await run.writes(2)

        # The charge (an hour out) is declined; the day-3 reminder moved to day 5.
        await run.env.sleep(2 * DAY)
        await _settle()
        assert len(fakes.called("charge")) == 1
        assert len(fakes.called("notify_owner")) == 1
        await run.env.sleep(DAY + timedelta(hours=1))
        await _until(lambda: len(fakes.called("notify_owner")) == 2, "the reminder")

    await _run(env, fakes, test)


async def test_dispute_suspends_keeps_access_and_notifies_support(
    env: WorkflowEnvironment,
) -> None:
    fakes = FakeActivities(SELF_SERVE)  # read-only due on day 7

    async def test(run: Run) -> None:
        await run.start(_event())
        result = await run.act(_outcome("dispute"))
        close = {
            "type": "close",
            "at": None,
            "description": "Routed to support; access kept while disputed",
        }
        assert result == {"mode": "suspended", "access_stage": "full", "next_step": close}

        await run.writes(2)
        assert run.last["suspension_reason"] == "dispute"
        assert run.last["next_step"] == close
        assert [e["type"] for e in run.last["timeline"]] == ["mode_changed", "notice_sent"]
        assert "logged a dispute" in run.last["timeline"][0]["summary"]
        assert run.last["timeline"][1]["summary"] == "Support notified of the dispute (simulated)"

        # Access is kept and nothing is charged while disputed; resume isn't offered.
        await run.env.sleep(10 * DAY)
        await _settle()
        assert fakes.called("set_access") == []
        assert fakes.called("charge") == []
        assert len(fakes.writes) == 2
        resume = await run.rejection({"type": "resume"})
        assert resume.type == "action_not_allowed"

    await _run(env, fakes, test)


async def test_dispute_stops_the_owner_reminders(env: WorkflowEnvironment) -> None:
    fakes = FakeActivities(ENTERPRISE, owner_silence_days=3)

    async def test(run: Run) -> None:
        await run.start(_event())
        await run.act(_outcome("dispute"))
        await run.writes(2)
        await run.env.sleep(10 * DAY)
        await _settle()
        assert len(fakes.called("notify_owner")) == 1  # only the first alert
        assert (await run.status())["mode"] == "suspended"

    await _run(env, fakes, test)


async def test_churn_risk_notifies_finance_and_changes_nothing(env: WorkflowEnvironment) -> None:
    fakes = FakeActivities(ENTERPRISE, owner_silence_days=3)

    async def test(run: Run) -> None:
        await run.start(_event())
        before = await run.status()
        assert await run.act(_outcome("churn_risk")) == before

        await run.writes(2)
        assert [(e["type"], e["summary"]) for e in run.last["timeline"]] == [
            ("notice_sent", "Dana Ortiz flagged churn risk; finance notified (simulated)")
        ]
        first = fakes.writes[0]
        for field in ("mode", "suspension_reason", "access_stage", "next_step"):
            assert run.last[field] == first[field]

        # The timers didn't move: the day-3 reminder still fires.
        await run.env.sleep(3 * DAY + timedelta(hours=1))
        await _until(lambda: len(fakes.called("notify_owner")) == 2, "the reminder")

    await _run(env, fakes, test)


async def test_no_response_returns_to_delegated(env: WorkflowEnvironment) -> None:
    fakes = FakeActivities(NO_STAGES_ENTERPRISE, owner_silence_days=3)

    async def test(run: Run) -> None:
        await run.start(_event())
        result = await run.act(_outcome("no_response"))
        assert result["mode"] == "delegated"
        assert result["next_step"]["type"] == "provider_retry"
        await run.writes(2)
        assert run.last["mode"] == "delegated"
        assert run.last["suspension_reason"] is None
        assert run.last["timeline"][0]["summary"] == (
            "Dana Ortiz logged no response: switched from suspended to delegated; "
            "the payment provider retries"
        )

        # No owner reminder or escalation, and the workflow doesn't charge.
        await run.env.sleep(10 * DAY)
        await _settle()
        assert len(fakes.called("notify_owner")) == 1
        assert fakes.called("charge") == []
        assert len(fakes.writes) == 2

    await _run(env, fakes, test)


async def test_assign_owner_writes_the_owner_and_alerts_them(env: WorkflowEnvironment) -> None:
    fakes = FakeActivities(ENTERPRISE, owner_silence_days=3)

    async def test(run: Run) -> None:
        await run.start(_event())
        assert "owner_id" not in run.last
        await run.env.sleep(DAY)
        now = await run.env.get_current_time()

        result = await run.act(MARCO, owner_name="Marco Bianchi")
        assert result["next_step"]["type"] == "owner_reminder"
        assert "Marco Bianchi" in result["next_step"]["description"]
        assert _close(_at(result["next_step"]), now + 3 * DAY)
        [_, (_, alert)] = fakes.called("notify_owner")
        assert alert.startswith("Marco Bianchi: Dana Ortiz assigned you Northwind Analytics's")

        await run.writes(2)
        assert run.last["owner_id"] == "usr_owner_marco"
        entry = run.last["timeline"][0]
        assert entry["type"] == "owner_alerted"
        assert entry["summary"] == (
            "Marco Bianchi alerted by email and Slack: now owns the case (was Dana Ortiz)"
        )
        assert entry["data"]["previous_owner_id"] == "usr_owner_dana"

        # The reminder goes to Marco, three days after he got the case.
        await run.env.sleep(3 * DAY + timedelta(hours=1))
        await run.writes(3)
        assert run.last["timeline"][0]["summary"].startswith("Marco Bianchi reminded")
        assert run.last["owner_id"] == "usr_owner_marco"

        again = await run.rejection(MARCO)
        assert again.type == "action_not_allowed"
        assert again.message == f"Marco Bianchi already owns case {CASE_ID}."

    await _run(env, fakes, test)


async def test_duplicate_owner_action_applies_once(env: WorkflowEnvironment) -> None:
    fakes = FakeActivities(ENTERPRISE, owner_silence_days=3)

    async def test(run: Run) -> None:
        await run.start(_event())
        first = await run.act(MARCO, action_id="act_dup", owner_name="Marco Bianchi")
        assert await run.act(MARCO, action_id="act_dup", owner_name="Marco Bianchi") == first
        await run.writes(2)
        await _settle()
        assert len(fakes.writes) == 2
        assert len(fakes.called("notify_owner")) == 2  # the first alert, then Marco's

    await _run(env, fakes, test)


async def test_facts_changed_rereads_the_snapshot(env: WorkflowEnvironment) -> None:
    fakes = FakeActivities(ENTERPRISE)

    async def test(run: Run) -> None:
        await run.start(_event())
        before = run.last

        # An ingest that changes nothing the snapshot says: read, but nothing written.
        await run.handle.signal(
            FACTS_CHANGED_SIGNAL,
            {"customer_id": CUSTOMER_ID, "batch_id": "bat_1", "fact_ids": []},
        )
        await _until(lambda: len(fakes.called("get_snapshot")) == 2, "a second snapshot read")
        await _settle()
        assert len(fakes.writes) == 1

        fakes.snapshot_hash = "sha256:after"
        fakes.snapshot_flags = [
            {
                "name": "usage_declining",
                "reason": "Active users down 40%",
                "derived_from": [],
                "rules_version": "2026-11-28.1",
            }
        ]
        await run.handle.signal(
            FACTS_CHANGED_SIGNAL,
            {"customer_id": CUSTOMER_ID, "batch_id": "bat_2", "fact_ids": ["fct_1"]},
        )
        await run.writes(2)
        [entry] = run.last["timeline"]
        assert entry["type"] == "facts_changed"
        assert entry["summary"] == "Customer facts changed (1 new); flags now usage_declining"
        assert entry["data"]["snapshot_hash"] == "sha256:after"
        assert entry["data"]["batch_ids"] == ["bat_2"]
        # Read under the case's pinned policy; recovery carries on as it was.
        assert fakes.called("get_snapshot")[-1] == (CUSTOMER_ID, "2026-11-28.1")
        assert run.last["mode"] == before["mode"]
        assert run.last["next_step"] == before["next_step"]

    await _run(env, fakes, test)


async def test_context_changed_follows_the_linked_customer(env: WorkflowEnvironment) -> None:
    linked = "cus_01JLINK0000000000000000000"
    fakes = FakeActivities(ENTERPRISE)
    fakes.customers = {
        CUSTOMER_ID: ("acme-labs.io (provisional)", None),
        linked: ("Acme Labs", {"id": "usr_owner_marco", "display_name": "Marco Bianchi"}),
    }

    async def test(run: Run) -> None:
        await run.start(_event())
        before = run.last
        fakes.snapshot_hash = "sha256:linked"
        await run.handle.signal(
            CONTEXT_CHANGED_SIGNAL,
            {"customer_id": linked, "previous_customer_id": CUSTOMER_ID, "reason": None},
        )
        await run.writes(2)
        moved, alerted = run.last["timeline"]
        assert moved["type"] == "facts_changed"
        assert moved["summary"] == (
            "Now recovering for Acme Labs (was acme-labs.io (provisional)); flags now none"
        )
        assert moved["data"]["customer_id"] == linked
        assert alerted["type"] == "owner_alerted"
        assert alerted["summary"].startswith("Marco Bianchi alerted by email and Slack")
        assert "owner_id" not in run.last  # the Case API already wrote the new owner
        assert "Marco Bianchi: Acme Labs's case" in fakes.called("notify_owner")[-1][1]
        assert fakes.called("get_snapshot")[-1] == (linked, "2026-11-28.1")
        assert run.last["mode"] == before["mode"]

        # Later ingests read the linked customer.
        await run.handle.signal(
            FACTS_CHANGED_SIGNAL, {"customer_id": linked, "batch_id": "bat_1", "fact_ids": []}
        )
        await _until(lambda: len(fakes.called("get_snapshot")) == 3, "a third snapshot read")
        assert fakes.called("get_snapshot")[-1] == (linked, "2026-11-28.1")

    await _run(env, fakes, test)


async def test_assesses_on_open_and_when_the_snapshot_changes(env: WorkflowEnvironment) -> None:
    fakes = FakeActivities(ENTERPRISE)

    async def test(run: Run) -> None:
        await run.start(_event())
        await _until(lambda: len(fakes.stored) == 1, "a recommendation on open")
        key, body = fakes.stored[0]
        assert body["snapshot_hash"] == "sha256:test"
        assert key.endswith(":rec:sha256:test")
        # The assessment sees the pinned segment terms.
        [(case_id, _, terms)] = fakes.called("assess_case")
        assert (case_id, terms["grace_days"]) == (CASE_ID, 30)

        # Same snapshot: no new assessment.
        await run.handle.signal(
            FACTS_CHANGED_SIGNAL,
            {"customer_id": CUSTOMER_ID, "batch_id": "bat_1", "fact_ids": []},
        )
        await _until(lambda: len(fakes.called("get_snapshot")) == 2, "a second snapshot read")
        await _settle()
        assert len(fakes.stored) == 1

        # A new snapshot hash: a new recommendation, under a new key.
        fakes.snapshot_hash = "sha256:after"
        await run.handle.signal(
            FACTS_CHANGED_SIGNAL,
            {"customer_id": CUSTOMER_ID, "batch_id": "bat_2", "fact_ids": ["fct_1"]},
        )
        await _until(lambda: len(fakes.stored) == 2, "a second recommendation")
        key, body = fakes.stored[1]
        assert body["snapshot_hash"] == "sha256:after"
        assert key.endswith(":rec:sha256:after")
        # Advice only: the recovery itself is unchanged.
        assert run.last["mode"] == "suspended"

    await _run(env, fakes, test)


async def test_a_failed_assessment_does_not_stop_recovery(env: WorkflowEnvironment) -> None:
    fakes = FakeActivities(ENTERPRISE)
    fakes.store_fails = True

    async def test(run: Run) -> None:
        await run.start(_event())
        await _until(lambda: bool(fakes.called("assess_case")), "an assessment")
        await _settle()
        await run.signal(_event("payment_succeeded"))
        result = await run.handle.result()
        assert result["resolution"] == "recovered"
        assert fakes.stored == []

    await _run(env, fakes, test)
