"""`RecoveryWorkflow`: one durable workflow per failed invoice.

It sets the starting mode from the case's pinned policy, alerts the account owner, keeps
the case's access stage and attempt count, and resolves the case when payment succeeds.
Every change is written to the case through the Case API (`write_state`), with the case
version the workflow last wrote as `expected_version`.

Names and payloads come from `recoup_shared.workflow_contract`. Payloads arrive as plain
JSON objects and are validated with the contract models.

Timers: the policy speaks in days after the failure. A policy day lasts `DEMO_DAY_SECONDS`
seconds (read once, by an activity, so replay never depends on the worker's settings).

Actions: the `apply_action` Update. Its validator refuses what the workflow can't do in
its current state (any action on a resolved case, a promise date in the past or beyond the
policy's `max_promise_days`, and action types not built yet). The handler changes the
workflow's state and returns its status; the main loop writes the change to the case, so
the Update never calls back into the Case API while the API is still waiting for it.

Promise to pay: the case is suspended until 15:00 UTC on the promise date (compressed like
every other wait), then collection resumes in managed mode with a charge attempt. A
payment in the meantime resolves the case as usual.

Not here yet: the other actions, and the `facts_changed` signal and assessment.
"""

import contextlib
import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, NoReturn

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError

with workflow.unsafe.imports_passed_through():
    from recoup_shared.api_models import (
        CustomerSnapshot,
        DomainEvent,
        DomainEventType,
        LogOutcomeAction,
        LogOutcomeActionOutcome,
        PolicyDecision,
        SegmentPolicy,
    )
    from recoup_shared.workflow_contract import (
        APPLY_ACTION_UPDATE,
        EVENT_SIGNAL,
        STATUS_QUERY,
        WORKFLOW_TYPE,
        ApplyActionInput,
        RecoveryStart,
    )

    from .activities import RecoveryActivities

ACTIVITY_TIMEOUT = timedelta(seconds=30)
ACTIVITY_RETRY = RetryPolicy(maximum_interval=timedelta(seconds=30))

# The case kind a first event opens (mirrors the Case API's intake).
_KINDS = {
    DomainEventType.payment_failed: "failed_payment",
    DomainEventType.invoice_overdue: "overdue_invoice",
    DomainEventType.dispute_opened: "dispute",
}

# What each kind of timer shows as the case's `next_step.type`.
_NEXT_STEP_TYPES = {
    "owner_reminder": "owner_reminder",
    "owner_escalation": "resume_collection",
    "access": "access_downgrade",
    "charge": "charge_attempt",
    "promise": "resume_collection",
}

# When on the promise date a promise to pay falls due (as in the mock: 15:00 UTC).
PROMISE_TIME = time(15, 0, tzinfo=UTC)

_STAGE_LABELS = {"full": "full", "read_only": "read-only", "locked": "locked"}

Entry = tuple[str, str, dict[str, Any] | None]  # (timeline type, summary, data)


@dataclass
class Step:
    """A timer: something the workflow does `day` policy days after the failure."""

    kind: str  # owner_reminder | owner_escalation | access | charge | promise
    day: int
    at: datetime
    description: str
    stage: str | None = None


def _money(amount: int | None, currency: str) -> str:
    major = f"{(amount or 0) / 100:,.2f}"
    return f"${major}" if currency.lower() == "usd" else f"{major} {currency.upper()}"


def _join(channels: list[str]) -> str:
    return " and ".join(channels) if len(channels) <= 2 else ", ".join(channels)


def _reject(code: str, message: str, error: tuple[str, str, str] | None = None) -> NoReturn:
    """Refuse an Update the way the contract says: the Case API answers 422 with `code`,
    `message` as its detail, and `error` (field, code, message) in its `errors`."""
    errors = [dict(zip(("field", "code", "message"), error, strict=True))] if error else []
    raise ApplicationError(message, {"errors": errors}, type=code)


@workflow.defn(name=WORKFLOW_TYPE)
class RecoveryWorkflow:
    @workflow.init
    def __init__(self, start: dict[str, Any]) -> None:
        # Runs before any signal is handled, so the start event is already "seen" when the
        # signal-with-start delivers it again.
        self._start = RecoveryStart.model_validate(start)
        first = self._start.event
        self._seen: set[str] = {first.event_id}
        self._pending: list[DomainEvent] = []
        self._expected_version = self._start.version
        self._state = "pending_start"
        self._mode: str | None = None
        self._suspension_reason: str | None = None
        self._access = "full"
        self._resolution: str | None = None
        self._attempts = (
            first.attempt_count
            if first.attempt_count is not None
            else int(first.type == DomainEventType.payment_failed)
        )
        self._amount_due = first.amount_due
        self._currency = first.currency.root if first.currency else "usd"
        self._paused = False
        self._owner_outreach = False
        self._owner_name = "The account owner"
        self._customer_name = self._start.customer_id
        self._retry_days: list[int] = []
        self._steps: list[Step] = []
        self._started_at: datetime | None = None
        self._day_seconds = 86400.0
        self._segment = ""
        self._max_promise_days = 0
        self._promise_date: date | None = None
        self._unwritten: list[Entry] = []  # changes made by an Update, for the main loop to write

    # ── Contract: signal and query ──

    @workflow.signal(name=EVENT_SIGNAL)
    def event(self, payload: dict[str, Any]) -> None:
        event = DomainEvent.model_validate(payload)
        if event.event_id in self._seen:
            return
        self._seen.add(event.event_id)
        self._pending.append(event)

    @workflow.update(name=APPLY_ACTION_UPDATE)
    async def apply_action(self, payload: dict[str, Any]) -> dict[str, Any]:
        # An Update can arrive before the policy is loaded; check again once it is.
        await workflow.wait_condition(lambda: self._state != "pending_start")
        self._check_action(payload)
        request = ApplyActionInput.model_validate(payload)
        action = request.action.root
        assert isinstance(action, LogOutcomeAction) and action.promise_date is not None
        self._promise(action.promise_date, request.actor.display_name or request.actor.id)
        return self.get_status()

    @apply_action.validator
    def validate_action(self, payload: dict[str, Any]) -> None:
        self._check_action(payload)

    def _check_action(self, payload: dict[str, Any]) -> None:
        request = ApplyActionInput.model_validate(payload)
        action = request.action.root
        if self._state == "resolved":
            _reject(
                "action_not_allowed",
                f"Case {self._start.case_id} is resolved ({self._resolution}); "
                "no further actions are accepted.",
            )
        if not (
            isinstance(action, LogOutcomeAction)
            and action.outcome == LogOutcomeActionOutcome.promise_to_pay
        ):
            name = action.type
            if isinstance(action, LogOutcomeAction):
                name = f"log_outcome ({action.outcome.value})"
            _reject("action_not_supported", f"The recovery workflow can't apply {name} yet.")
        if action.promise_date is None:
            _reject(
                "promise_date_required",
                "A promise to pay needs a date.",
                ("promise_date", "required", "A promise to pay needs a date."),
            )
        if self._state == "pending_start":
            return  # the limit isn't known yet; the handler checks again
        days = (action.promise_date - workflow.now().date()).days
        if days < 0:
            _reject(
                "promise_date_in_past",
                "The promise date must be today or later.",
                ("promise_date", "in_past", "The promise date must be today or later."),
            )
        if days > self._max_promise_days:
            _reject(
                "promise_date_beyond_limit",
                "The promise date is past the policy limit.",
                (
                    "promise_date",
                    "max_days_exceeded",
                    f"Policy {self._start.policy_version} allows at most "
                    f"{self._max_promise_days} days for the "
                    f"{self._segment.replace('_', '-')} segment (this is {days}).",
                ),
            )

    @workflow.query(name=STATUS_QUERY)
    def get_status(self) -> dict[str, Any]:
        return {"mode": self._mode, "access_stage": self._access, "next_step": self._next_step()}

    # ── Main loop ──

    @workflow.run
    async def run(self, start: dict[str, Any]) -> dict[str, Any]:
        await self._begin()
        while self._state != "resolved":
            if self._unwritten:
                timeline, self._unwritten = self._unwritten, []
                await self._write(timeline)
                continue
            if self._pending:
                await self._handle(self._pending.pop(0))
                continue
            step = self._next_due()
            if step is not None and step.at <= workflow.now():
                self._steps.remove(step)
                await self._run_step(step)
                continue
            timeout = (step.at - workflow.now()) if step is not None else None
            with contextlib.suppress(TimeoutError):  # a timer is due
                await workflow.wait_condition(
                    lambda: bool(self._pending or self._unwritten), timeout=timeout
                )
        await workflow.wait_condition(workflow.all_handlers_finished)
        return {"resolution": self._resolution, **self.get_status()}

    async def _begin(self) -> None:
        start = self._start
        snapshot = CustomerSnapshot.model_validate(
            await self._act(
                RecoveryActivities.get_snapshot, start.customer_id, start.policy_version
            )
        )
        decision = PolicyDecision.model_validate(
            await self._act(
                RecoveryActivities.evaluate_policy,
                start.customer_id,
                start.policy_version,
                self._amount_due or 0,
                self._currency,
                _KINDS.get(start.event.type, "failed_payment"),
            )
        )
        terms = await self._act(
            RecoveryActivities.get_segment_policy, start.policy_version, decision.segment.value
        )
        segment_policy = SegmentPolicy.model_validate(terms["segment_policy"])
        self._day_seconds = float(terms["day_seconds"])
        self._segment = decision.segment.value
        self._max_promise_days = segment_policy.max_promise_days
        self._started_at = workflow.now()

        customer = snapshot.customer
        self._customer_name = customer.display_name
        if snapshot.account_owner is not None:
            self._owner_name = snapshot.account_owner.display_name
        elif customer.account_owner_id:
            self._owner_name = customer.account_owner_id

        self._state = "active"
        self._mode = decision.start_mode.value
        self._paused = bool(decision.paused_for_billing_ticket)
        self._owner_outreach = decision.owner_outreach and not self._paused
        self._retry_days = list(decision.retry_schedule_days or [])

        timeline: list[Entry] = [
            (
                "mode_changed",
                f"Recovery started {self._mode} under policy {decision.policy_version}",
                {
                    "mode": self._mode,
                    "segment": decision.segment.value,
                    "policy_version": decision.policy_version,
                    "reasons": decision.reasons,
                },
            )
        ]
        if self._paused:
            self._suspension_reason = "support_pause"
            timeline.append(
                (
                    "mode_changed",
                    "Automated outreach held: the customer has an open billing ticket, "
                    "so collection is paused until it closes",
                    {"paused_for_billing_ticket": True},
                )
            )
        elif self._owner_outreach:
            if self._mode == "suspended":
                self._suspension_reason = "owner_outreach"
            channels = await self._notify(
                f"{self._owner_name}: {self._customer_name}'s payment of "
                f"{_money(self._amount_due, self._currency)} failed "
                f"(invoice {start.event.invoice_id}). Recovery is {self._mode} while you "
                f"reach out. Case {start.case_id}."
            )
            timeline.append(
                (
                    "owner_alerted",
                    f"{self._owner_name} alerted by {_join(channels)}",
                    {"channels": channels},
                )
            )
            silence = segment_policy.owner_silence_days
            if silence:
                self._schedule(
                    "owner_reminder",
                    silence,
                    f"Remind {self._owner_name} if no outreach is logged",
                )
                self._schedule(
                    "owner_escalation",
                    2 * silence,
                    f"Escalate to finance and resume collection if {self._owner_name} stays silent",
                )

        # Access stages, never before the grace period ends. Held while suspended.
        stages = decision.access_stages.root if decision.access_stages else []
        for stage in stages:
            day = max(stage.after_days, decision.grace_days)
            label = _STAGE_LABELS[stage.stage.value]
            self._schedule("access", day, f"Reduce access to {label}", stage=stage.stage.value)
        if self._mode == "managed" and not self._paused:
            self._schedule_charges(after_day=-1)

        await self._write(timeline)

    # ── Events ──

    async def _handle(self, event: DomainEvent) -> None:
        if event.type == DomainEventType.payment_succeeded:
            await self._resolve_recovered("Recovered: payment succeeded", event.event_id)
        elif event.type == DomainEventType.payment_failed:
            self._attempts = max(self._attempts + 1, event.attempt_count or 0)
            if event.amount_due is not None:
                self._amount_due = event.amount_due
            await self._write(
                [
                    (
                        "payment_failed",
                        f"Attempt {self._attempts} counted; recovery continues {self._mode}",
                        {"attempt_count": self._attempts, "event_id": event.event_id},
                    )
                ]
            )
        else:
            workflow.logger.info("No handling for %s events yet", event.type.value)

    async def _resolve_recovered(self, summary: str, cause: str) -> None:
        timeline: list[Entry] = []
        if self._access != "full":
            await self._act(RecoveryActivities.set_access, self._start.case_id, "full")
            timeline.append(
                ("access_changed", "Access restored to full", {"from": self._access, "to": "full"})
            )
            self._access = "full"
        self._state = "resolved"
        self._resolution = "recovered"
        self._steps.clear()
        timeline.append(("case_resolved", summary, {"resolution": "recovered", "cause": cause}))
        await self._write(timeline)

    # ── Actions ──

    def _promise(self, promise_date: date, who: str) -> None:
        """Suspend collection until the promise date. Writes happen in the main loop."""
        assert self._started_at is not None
        now = workflow.now()
        due = datetime.combine(promise_date, PROMISE_TIME)
        wait = max((due - now).total_seconds(), 0.0) * self._day_seconds / 86400
        at = now + timedelta(seconds=wait)
        # The owner has acted, so no reminders; charges wait for the promise.
        self._steps = [
            s
            for s in self._steps
            if s.kind not in ("owner_reminder", "owner_escalation", "charge", "promise")
        ]
        day = math.ceil((at - self._started_at).total_seconds() / self._day_seconds)
        self._steps.append(
            Step(
                "promise",
                day,
                at,
                f"Resume collection in managed mode if {promise_date.isoformat()} passes unpaid",
            )
        )
        previous = (self._mode, self._suspension_reason)
        self._mode, self._suspension_reason = "suspended", "promise_to_pay"
        self._promise_date = promise_date
        self._unwritten.append(
            (
                "mode_changed",
                f"Collection suspended: {who} logged a promise to pay by "
                f"{promise_date.isoformat()}. Durable timer set.",
                {
                    "from": previous[0],
                    "to": "suspended",
                    "previous_suspension_reason": previous[1],
                    "suspension_reason": "promise_to_pay",
                    "promise_date": promise_date.isoformat(),
                    "resume_at": at.isoformat(),
                },
            )
        )

    async def _promise_due(self, step: Step) -> None:
        promised = self._promise_date.isoformat() if self._promise_date else "the promise date"
        previous, self._mode = self._mode, "managed"
        self._suspension_reason = None
        self._promise_date = None
        self._schedule_charges(after_day=step.day)
        await self._write(
            [
                (
                    "mode_changed",
                    f"Promise to pay by {promised} passed unpaid: "
                    f"switched from {previous} to managed and charging now",
                    {"from": previous, "to": "managed", "day": step.day},
                )
            ]
        )
        await self._charge(step)

    # ── Timers ──

    async def _run_step(self, step: Step) -> None:
        if step.kind == "owner_reminder":
            channels = await self._notify(
                f"Reminder for {self._owner_name}: no outreach logged for "
                f"{self._customer_name} after {step.day} days. Case {self._start.case_id}."
            )
            await self._write(
                [
                    (
                        "owner_alerted",
                        f"{self._owner_name} reminded by {_join(channels)}: "
                        f"no outreach logged after {step.day} days",
                        {"channels": channels, "day": step.day},
                    )
                ]
            )
        elif step.kind == "owner_escalation":
            await self._escalate(step)
        elif step.kind == "access":
            assert step.stage is not None
            await self._act(RecoveryActivities.set_access, self._start.case_id, step.stage)
            previous, self._access = self._access, step.stage
            await self._write(
                [
                    (
                        "access_changed",
                        f"Access reduced to {_STAGE_LABELS[step.stage]} on day {step.day}",
                        {"from": previous, "to": step.stage, "day": step.day},
                    )
                ]
            )
        elif step.kind == "charge":
            await self._charge(step)
        elif step.kind == "promise":
            await self._promise_due(step)

    async def _escalate(self, step: Step) -> None:
        channels = await self._notify(
            f"Escalated to finance: {self._owner_name} has logged no outreach for "
            f"{self._customer_name} in {step.day} days. Recoup is resuming collection. "
            f"Case {self._start.case_id}."
        )
        timeline: list[Entry] = [
            (
                "owner_alerted",
                f"{self._owner_name} silent for {step.day} days; "
                f"escalated to finance by {_join(channels)}",
                {"channels": channels, "day": step.day, "escalated": True},
            )
        ]
        if self._mode != "managed":
            previous, self._mode = self._mode, "managed"
            self._suspension_reason = None
            self._schedule_charges(after_day=step.day)
            timeline.append(
                (
                    "mode_changed",
                    f"Switched from {previous} to managed: Recoup resumes collection",
                    {"from": previous, "to": "managed"},
                )
            )
        await self._write(timeline)

    async def _charge(self, step: Step) -> None:
        result = await self._act(
            RecoveryActivities.charge,
            self._start.event.invoice_id,
            self._amount_due or 0,
            self._currency,
        )
        self._attempts += 1
        if result["status"] == "succeeded":
            await self._resolve_recovered(
                f"Recovered: charge attempt {self._attempts} succeeded", f"charge_day_{step.day}"
            )
            return
        await self._write(
            [
                (
                    "notice_sent",
                    f"Charge attempt {self._attempts} declined "
                    f"({result.get('decline_code') or 'no reason given'}); "
                    "customer asked to update their payment method",
                    {"attempt_count": self._attempts, "day": step.day, **result},
                )
            ]
        )

    def _schedule(self, kind: str, day: int, description: str, stage: str | None = None) -> None:
        assert self._started_at is not None
        at = self._started_at + timedelta(seconds=day * self._day_seconds)
        self._steps.append(Step(kind, day, at, description, stage))

    def _schedule_charges(self, after_day: int) -> None:
        for day in self._retry_days:
            if day > after_day:
                self._schedule("charge", day, "Charge the saved payment method")

    def _next_due(self) -> Step | None:
        """The earliest timer that can run now. Access changes and charges wait while suspended."""
        held = ("access", "charge") if self._mode == "suspended" else ()
        active = [s for s in self._steps if s.kind not in held]
        return min(active, key=lambda s: (s.at, s.day), default=None)

    def _next_step(self) -> dict[str, Any] | None:
        if self._state == "resolved" or self._mode is None:
            return None
        step = self._next_due()
        if step is not None:
            return {
                "type": _NEXT_STEP_TYPES[step.kind],
                "at": step.at.isoformat(),
                "description": step.description,
            }
        if self._paused:
            return {
                "type": "resume_collection",
                "at": None,
                "description": "Held until the billing ticket closes",
            }
        if self._mode == "delegated":
            return {
                "type": "provider_retry",
                "at": None,
                "description": "The payment provider retries on its own schedule",
            }
        return None

    # ── Activities ──

    async def _act(self, method: Any, *args: Any) -> Any:
        return await workflow.execute_activity_method(
            method,
            args=list(args),
            start_to_close_timeout=ACTIVITY_TIMEOUT,
            retry_policy=ACTIVITY_RETRY,
        )

    async def _notify(self, text: str) -> list[str]:
        return await self._act(RecoveryActivities.notify_owner, self._start.case_id, text)

    async def _write(self, timeline: list[Entry]) -> None:
        """Write the workflow's state and `timeline` to the case, then track its version."""
        body: dict[str, Any] = {
            "expected_version": self._expected_version,
            "state": self._state,
            "mode": self._mode,
            "suspension_reason": self._suspension_reason,
            "access_stage": self._access,
            "next_step": self._next_step(),
            "attempt_count": self._attempts,
            "timeline": [{"type": t, "summary": s, "data": d} for t, s, d in timeline],
        }
        if self._amount_due is not None:
            body["amount_due"] = self._amount_due
        if self._resolution is not None:
            body["resolution"] = self._resolution
        # Deterministic per run and version: a retried write replays instead of conflicting.
        key = f"{workflow.info().run_id}:{self._expected_version}"
        case = await self._act(RecoveryActivities.write_state, self._start.case_id, key, body)
        self._expected_version = int(case["version"])
