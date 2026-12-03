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
policy's `max_promise_days`, a pause while suspended, a resume while not suspended or
suspended for a dispute, a grace extension once access is locked or with no access change
pending, an owner change to the current owner, and action types not built yet). It
repeats the Case API's checks because the case row can lag behind the workflow. The handler
changes the workflow's state and returns its status; the main loop writes the change to the
case, so the Update never calls back into the Case API while the API is still waiting for it.
Each `action_id` is applied once: a duplicate gets the result the first one returned.

Promise to pay: the case is suspended until 15:00 UTC on the promise date (compressed like
every other wait), then collection resumes in managed mode with a charge attempt. A
payment in the meantime resolves the case as usual.

Support actions:
- `pause`: suspended (`support_pause`) for `pause_days`, on a durable timer; when it fires,
  collection resumes as for `resume`. Access changes and charges are held meanwhile.
- `resume`: cancels any pause or promise timer and switches to managed (until assumption
  A1 is verified) with a charge attempt an hour out.
- `extend_grace`: moves every pending access stage back by `extra_days`, keeping their order.
- `waive`: `access_downgrade` restores full access (`set_access`, called from the handler:
  it's entitlements, not the Case API) and cancels the next pending access stage;
  `late_fee` is recorded by the Case API only (no fee model yet).

Owner actions:
- `start_outreach`: suspended (`owner_outreach`), automated messages and charges held, and
  the owner silence timer (reminder, then escalation) restarted from now.
- `log_outcome`:
  - `card_updated`: as for `resume` (managed, a charge attempt an hour out), and the
    silence timer restarted.
  - `dispute`: suspended (`dispute`), access kept, support notified (simulated, on the
    timeline); the silence timer stops and the next step is `close`, with no time.
  - `churn_risk`: finance notified (simulated, on the timeline); nothing else changes.
  - `no_response`: back to delegated (the provider retries); the silence timer stops.
- `assign_owner`: the Case API has checked the user is an account owner and passes their
  name. The workflow writes the new `owner_id`, alerts the new owner, and points a pending
  silence timer at them (restarted from now).

Customer facts: the Case API sends `facts_changed` after an ingest adds facts for the
customer (it has already refreshed the case's `flags`). The workflow reads the snapshot
again under its pinned policy and notes the new flags and snapshot hash on the timeline.
Recovery doesn't change course on it: the assessment advises, a person decides.

Relinking: the Case API sends `context_changed` when someone links the unmatched payment
that opened the case to a real customer (the case was under a provisional one). The
workflow reads that customer's snapshot from then on, alerts their account owner (unless
an `assign_owner` already chose one), and notes the change. Like facts, it doesn't change
the pinned policy decision.

Assessment: when the case opens, and whenever the snapshot hash changes, the workflow asks
`assess_case` for an advisory recommendation from the snapshot it just read and stores it
with `store_recommendation` (keyed by run and snapshot hash). The workflow never acts on
it, and a failed assessment never stops recovery: it is logged and skipped.

Not here yet: `write_off`.
"""

import asyncio
import contextlib
import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, NoReturn

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError

with workflow.unsafe.imports_passed_through():
    from recoup_shared.api_models import (
        AssignOwnerAction,
        CustomerSnapshot,
        DomainEvent,
        DomainEventType,
        ExtendGraceAction,
        LogOutcomeAction,
        LogOutcomeActionOutcome,
        PauseAction,
        PolicyDecision,
        ResumeAction,
        SegmentPolicy,
        StartOutreachAction,
        WaiveAction,
        WaiveActionWaive,
    )
    from recoup_shared.workflow_contract import (
        APPLY_ACTION_UPDATE,
        CONTEXT_CHANGED_SIGNAL,
        EVENT_SIGNAL,
        FACTS_CHANGED_SIGNAL,
        STATUS_QUERY,
        WORKFLOW_TYPE,
        ApplyActionInput,
        ContextChanged,
        FactsChanged,
        RecoveryStart,
    )

    from .activities import RecoveryActivities

ACTIVITY_TIMEOUT = timedelta(seconds=30)
ACTIVITY_RETRY = RetryPolicy(maximum_interval=timedelta(seconds=30))
# The assessment is advisory: a few tries, then recovery carries on without it.
ASSESS_TIMEOUT = timedelta(seconds=90)
ASSESS_RETRY = RetryPolicy(maximum_interval=timedelta(seconds=10), maximum_attempts=3)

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
    "pause": "resume_collection",
}

# How soon a resume charges (as in the mock: an hour, compressed like a policy day).
RESUME_CHARGE_DAYS = 1 / 24

# When on the promise date a promise to pay falls due (as in the mock: 15:00 UTC).
PROMISE_TIME = time(15, 0, tzinfo=UTC)

# The owner silence period when the policy doesn't set one (as in the mock).
DEFAULT_SILENCE_DAYS = 3

_SILENCE = ("owner_reminder", "owner_escalation")

_STAGE_LABELS = {"full": "full", "read_only": "read-only", "locked": "locked"}

Entry = tuple[str, str, dict[str, Any] | None]  # (timeline type, summary, data)


@dataclass
class Step:
    """A timer: something the workflow does `day` policy days after the failure."""

    kind: str  # owner_reminder | owner_escalation | access | charge | promise | pause
    day: int
    at: datetime
    description: str
    stage: str | None = None
    cancelled: bool = False  # an access stage waived while it was about to run


def _money(amount: int | None, currency: str) -> str:
    major = f"{(amount or 0) / 100:,.2f}"
    return f"${major}" if currency.lower() == "usd" else f"{major} {currency.upper()}"


def _days(n: int) -> str:
    return f"{n} day" if n == 1 else f"{n} days"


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
        self._facts_changed: list[FactsChanged] = []  # ingests not looked at yet
        self._context_changed: list[ContextChanged] = []  # links not looked at yet
        self._customer_id = self._start.customer_id  # changes when the case is relinked
        self._snapshot_hash: str | None = None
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
        self._owner_id: str | None = None
        self._owner_assigned = False  # write `owner_id` once an assign_owner has changed it
        self._awaiting = "outreach"  # what the owner reminder says is missing
        self._silence_days = DEFAULT_SILENCE_DAYS
        self._customer_name = self._start.customer_id
        self._retry_days: list[int] = []
        self._steps: list[Step] = []
        self._started_at: datetime | None = None
        self._day_seconds = 86400.0
        self._segment = ""
        self._segment_policy: dict[str, Any] = {}  # the pinned terms, for the assessment
        self._max_promise_days = 0
        self._promise_date: date | None = None
        self._unwritten: list[Entry] = []  # changes made by an Update, for the main loop to write
        self._applied: dict[str, dict[str, Any]] = {}  # action_id -> the result it returned
        self._applying: set[str] = set()  # action_ids whose handler is still running
        # Access changes (a stage timer, a waive) run one at a time. `_access_due` is the
        # stage the main loop has taken off the timers but not applied yet.
        self._access_lock = asyncio.Lock()
        self._access_due: Step | None = None

    # ── Contract: signal and query ──

    @workflow.signal(name=EVENT_SIGNAL)
    def event(self, payload: dict[str, Any]) -> None:
        event = DomainEvent.model_validate(payload)
        if event.event_id in self._seen:
            return
        self._seen.add(event.event_id)
        self._pending.append(event)

    @workflow.signal(name=FACTS_CHANGED_SIGNAL)
    def facts_changed(self, payload: dict[str, Any]) -> None:
        self._facts_changed.append(FactsChanged.model_validate(payload))

    @workflow.signal(name=CONTEXT_CHANGED_SIGNAL)
    def context_changed(self, payload: dict[str, Any]) -> None:
        self._context_changed.append(ContextChanged.model_validate(payload))

    @workflow.update(name=APPLY_ACTION_UPDATE)
    async def apply_action(self, payload: dict[str, Any]) -> dict[str, Any]:
        # An Update can arrive before the policy is loaded; check again once it is.
        await workflow.wait_condition(lambda: self._state != "pending_start")
        request = ApplyActionInput.model_validate(payload)
        action_id = request.action_id
        if action_id in self._applying:  # the same action, still being applied
            await workflow.wait_condition(lambda: action_id in self._applied)
        if action_id in self._applied:
            return self._applied[action_id]
        self._check_action(payload)
        self._applying.add(action_id)
        action = request.action.root
        who = request.actor.display_name or request.actor.id
        if isinstance(action, PauseAction):
            self._pause(action.pause_days, who)
        elif isinstance(action, ResumeAction):
            self._resume(f"{who} resumed collection")
        elif isinstance(action, ExtendGraceAction):
            self._extend_grace(action.extra_days, who)
        elif isinstance(action, WaiveAction):
            await self._waive(action.waive, who)
        elif isinstance(action, StartOutreachAction):
            self._start_outreach(str(action.channel or "email"), who)
        elif isinstance(action, AssignOwnerAction):
            await self._assign_owner(action.owner_id, request.owner_name or action.owner_id, who)
        else:
            assert isinstance(action, LogOutcomeAction)
            self._log_outcome(action, who)
        result = self.get_status()
        self._applied[action_id] = result
        self._applying.discard(action_id)
        return result

    @apply_action.validator
    def validate_action(self, payload: dict[str, Any]) -> None:
        self._check_action(payload)

    def _check_action(self, payload: dict[str, Any]) -> None:
        request = ApplyActionInput.model_validate(payload)
        action = request.action.root
        if request.action_id in self._applied or request.action_id in self._applying:
            return  # a duplicate: the handler answers with the first result
        if self._state == "resolved":
            _reject(
                "action_not_allowed",
                f"Case {self._start.case_id} is resolved ({self._resolution}); "
                "no further actions are accepted.",
            )
        if isinstance(action, PauseAction | ResumeAction | ExtendGraceAction | WaiveAction):
            if self._state != "pending_start":  # else the handler checks once it's known
                self._check_support_action(action)
            return
        if isinstance(action, StartOutreachAction):
            return
        if isinstance(action, AssignOwnerAction):
            if self._state != "pending_start" and action.owner_id == self._owner_id:
                _reject(
                    "action_not_allowed",
                    f"{self._owner_name} already owns case {self._start.case_id}.",
                )
            return
        if not isinstance(action, LogOutcomeAction):
            _reject("action_not_supported", f"The recovery workflow can't apply {action.type} yet.")
        if action.outcome != LogOutcomeActionOutcome.promise_to_pay:
            return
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

    def _check_support_action(
        self, action: PauseAction | ResumeAction | ExtendGraceAction | WaiveAction
    ) -> None:
        """The Case API's `allowed_actions` rules, against the workflow's own state, plus
        the ones only the workflow can check (is there an access change to move?)."""
        reason = f" ({self._suspension_reason})" if self._suspension_reason else ""
        if isinstance(action, PauseAction) and self._mode == "suspended":
            _reject(
                "action_not_allowed",
                f"pause is not available while the case is suspended{reason}.",
            )
        if isinstance(action, ResumeAction) and (
            self._mode != "suspended" or self._suspension_reason == "dispute"
        ):
            _reject(
                "action_not_allowed",
                f"resume is not available while the case is {self._mode}{reason}.",
            )
        if isinstance(action, ExtendGraceAction):
            if self._access == "locked":
                _reject(
                    "action_not_allowed", "extend_grace is not available once access is locked."
                )
            if self._next_access() is None:
                message = "There's no pending access change to extend."
                _reject("nothing_to_extend", message, ("extra_days", "nothing_pending", message))
        if (
            isinstance(action, WaiveAction)
            and action.waive == WaiveActionWaive.access_downgrade
            and self._access == "full"
            and self._next_access() is None
        ):
            message = "Access is full and no downgrade is pending, so there's nothing to waive."
            _reject("nothing_to_waive", message, ("waive", "nothing_pending", message))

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
            if self._context_changed:
                await self._relink()
                continue
            if self._facts_changed:
                await self._reread_facts()
                continue
            step = self._next_due()
            if step is not None and step.at <= workflow.now():
                self._steps.remove(step)
                await self._run_step(step)
                continue
            timeout = (step.at - workflow.now()) if step is not None else None
            with contextlib.suppress(TimeoutError):  # a timer is due
                await workflow.wait_condition(
                    lambda: bool(
                        self._pending
                        or self._unwritten
                        or self._facts_changed
                        or self._context_changed
                    ),
                    timeout=timeout,
                )
        await workflow.wait_condition(workflow.all_handlers_finished)
        return {"resolution": self._resolution, **self.get_status()}

    async def _begin(self) -> None:
        start = self._start
        snapshot = CustomerSnapshot.model_validate(
            await self._act(
                RecoveryActivities.get_snapshot, self._customer_id, start.policy_version
            )
        )
        decision = PolicyDecision.model_validate(
            await self._act(
                RecoveryActivities.evaluate_policy,
                self._customer_id,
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
        self._segment_policy = terms["segment_policy"]
        self._day_seconds = float(terms["day_seconds"])
        self._segment = decision.segment.value
        self._max_promise_days = segment_policy.max_promise_days
        self._silence_days = segment_policy.owner_silence_days or DEFAULT_SILENCE_DAYS
        self._started_at = workflow.now()

        self._snapshot_hash = snapshot.snapshot_hash
        customer = snapshot.customer
        self._customer_name = customer.display_name
        self._owner_id = customer.account_owner_id
        if snapshot.account_owner is not None:
            self._owner_id = snapshot.account_owner.id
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
        await self._assess(snapshot)

    # ── Events ──

    async def _reread_facts(self) -> None:
        """Read the snapshot again after ingests, and note what it now says."""
        batches, self._facts_changed = self._facts_changed, []
        snapshot = CustomerSnapshot.model_validate(
            await self._act(
                RecoveryActivities.get_snapshot, self._customer_id, self._start.policy_version
            )
        )
        self._customer_name = snapshot.customer.display_name  # a roster may have renamed them
        if snapshot.snapshot_hash == self._snapshot_hash:
            return  # nothing the snapshot says has changed
        self._snapshot_hash = snapshot.snapshot_hash
        flags = [f.name.value for f in snapshot.flags or []]
        new_facts = sum(len(b.fact_ids) for b in batches)
        summary = (
            f"Customer facts changed ({new_facts} new); flags now "
            f"{', '.join(flags) if flags else 'none'}"
        )
        if snapshot.stale:
            summary += "; some facts are stale"
        await self._write(
            [
                (
                    "facts_changed",
                    summary,
                    {
                        "snapshot_hash": snapshot.snapshot_hash,
                        "flags": flags,
                        "stale": snapshot.stale,
                        "batch_ids": [b.batch_id for b in batches],
                        "policy_version": snapshot.policy_version,
                    },
                )
            ]
        )
        await self._assess(snapshot)

    async def _relink(self) -> None:
        """The case moved to another customer: read their snapshot, take their account
        owner (unless someone assigned one), and note it. The pinned policy decision
        stands; a person decides whether the new customer changes the course."""
        change = self._context_changed[-1]
        self._context_changed = []
        if change.customer_id == self._customer_id:
            return
        self._customer_id = change.customer_id
        self._facts_changed = []  # the new snapshot covers them
        snapshot = CustomerSnapshot.model_validate(
            await self._act(
                RecoveryActivities.get_snapshot, self._customer_id, self._start.policy_version
            )
        )
        previous_name = self._customer_name
        self._customer_name = snapshot.customer.display_name
        self._snapshot_hash = snapshot.snapshot_hash
        flags = [f.name.value for f in snapshot.flags or []]
        summary = (
            f"Now recovering for {self._customer_name} (was {previous_name}); flags now "
            f"{', '.join(flags) if flags else 'none'}"
        )
        if snapshot.stale:
            summary += "; some facts are stale"
        self._unwritten.append(
            (
                "facts_changed",
                summary,
                {
                    "customer_id": self._customer_id,
                    "previous_customer_id": change.previous_customer_id,
                    "snapshot_hash": snapshot.snapshot_hash,
                    "flags": flags,
                    "stale": snapshot.stale,
                    "policy_version": snapshot.policy_version,
                },
            )
        )
        owner = snapshot.account_owner
        if not self._owner_assigned and owner is not None and owner.id != self._owner_id:
            # The Case API already wrote the case's `owner_id`; alert the new owner.
            self._owner_id, self._owner_name = owner.id, owner.display_name
            if any(s.kind in _SILENCE for s in self._steps):
                self._restart_silence()
            channels = await self._notify(
                f"{owner.display_name}: {self._customer_name}'s case was linked to your "
                f"account ({_money(self._amount_due, self._currency)} due, invoice "
                f"{self._start.event.invoice_id}). Recovery is {self._mode}. "
                f"Case {self._start.case_id}."
            )
            self._unwritten.append(
                (
                    "owner_alerted",
                    f"{owner.display_name} alerted by {_join(channels)}: the case is now "
                    f"under their account",
                    {"channels": channels, "owner_id": owner.id},
                )
            )
        await self._assess(snapshot)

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
        now = workflow.now()
        due = datetime.combine(promise_date, PROMISE_TIME)
        wait = max((due - now).total_seconds(), 0.0) * self._day_seconds / 86400
        at = now + timedelta(seconds=wait)
        # The owner has acted, so no reminders; charges wait for the promise, which also
        # replaces a support pause.
        self._steps = [
            s
            for s in self._steps
            if s.kind not in ("owner_reminder", "owner_escalation", "charge", "promise", "pause")
        ]
        self._steps.append(
            Step(
                "promise",
                self._day_of(at),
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

    def _pause(self, days: int, who: str) -> None:
        """Support pause: suspended for `days`, then collection resumes as for `resume`."""
        at = self._at(days)
        # Nothing may end the pause early: no owner escalation, no charges. Access stages
        # stay scheduled but are held while suspended.
        self._steps = [
            s
            for s in self._steps
            if s.kind not in ("owner_reminder", "owner_escalation", "charge", "pause")
        ]
        self._steps.append(
            Step("pause", self._day_of(at), at, "Pause ends; resume collection in managed mode")
        )
        previous = (self._mode, self._suspension_reason)
        self._mode, self._suspension_reason = "suspended", "support_pause"
        self._unwritten.append(
            (
                "mode_changed",
                f"Collection paused by {who} for {_days(days)}. Durable timer set.",
                {
                    "from": previous[0],
                    "to": "suspended",
                    "previous_suspension_reason": previous[1],
                    "suspension_reason": "support_pause",
                    "pause_days": days,
                    "resume_at": at.isoformat(),
                },
            )
        )

    def _resume(self, cause: str) -> None:
        """Back to managed (until assumption A1 is verified) with a charge attempt an hour
        out, then the rest of the retry schedule. Cancels any pause or promise timer."""
        self._steps = [
            s
            for s in self._steps
            if s.kind not in ("pause", "promise", "owner_reminder", "owner_escalation", "charge")
        ]
        previous = (self._mode, self._suspension_reason)
        self._mode, self._suspension_reason = "managed", None
        self._paused = False
        self._promise_date = None
        at = self._at(RESUME_CHARGE_DAYS)
        today = self._day_of(at)
        self._steps.append(
            Step("charge", today, at, "Charge by API (managed mode until A1 is verified)")
        )
        self._schedule_charges(after_day=today)
        self._unwritten.append(
            (
                "mode_changed",
                f"{cause}: switched from {previous[0]} to managed; charge attempt in an hour",
                {
                    "from": previous[0],
                    "to": "managed",
                    "previous_suspension_reason": previous[1],
                    "charge_at": at.isoformat(),
                },
            )
        )

    def _extend_grace(self, days: int, who: str) -> None:
        """Move every pending access stage back by `days`, so they keep their order."""
        shift = timedelta(seconds=days * self._day_seconds)
        moved = []
        for step in self._access_steps():
            moved.append({"stage": step.stage, "from_day": step.day, "to_day": step.day + days})
            step.day += days
            step.at += shift
            step.description = f"{step.description} (grace +{days}d)"
        first = moved[0]  # the validator made sure there is one
        self._unwritten.append(
            (
                "access_changed",
                f"Grace extended by {_days(days)} by {who}: "
                f"{_STAGE_LABELS[first['stage']]} access now on day {first['to_day']}",
                {"from": self._access, "to": self._access, "extra_days": days, "moved": moved},
            )
        )

    async def _waive(self, waive: WaiveActionWaive, who: str) -> None:
        """`access_downgrade`: restore full access and cancel the next pending stage.
        `late_fee`: nothing to change (no fee model yet); the Case API records it."""
        if waive != WaiveActionWaive.access_downgrade:
            return
        async with self._access_lock:
            cancelled = self._next_access()
            if cancelled is not None:
                cancelled.cancelled = True
                if cancelled in self._steps:
                    self._steps.remove(cancelled)
            data = {"cancelled_stage": cancelled.stage if cancelled else None, "waived": True}
            if self._access == "full":
                # The validator made sure a downgrade was pending.
                assert cancelled is not None and cancelled.stage is not None
                summary = (
                    f"{who} waived the {_STAGE_LABELS[cancelled.stage]} downgrade due on "
                    f"day {cancelled.day}; access stays full"
                )
                self._unwritten.append(
                    ("access_changed", summary, {"from": "full", "to": "full", **data})
                )
                return
            await self._act(RecoveryActivities.set_access, self._start.case_id, "full")
            previous, self._access = self._access, "full"
        self._unwritten.append(
            (
                "access_changed",
                f"Access restored to full: {who} waived the {_STAGE_LABELS[previous]} downgrade",
                {"from": previous, "to": "full", **data},
            )
        )

    def _log_outcome(self, action: LogOutcomeAction, who: str) -> None:
        outcome = action.outcome
        if outcome == LogOutcomeActionOutcome.promise_to_pay:
            assert action.promise_date is not None  # the validator made sure
            self._promise(action.promise_date, who)
        elif outcome == LogOutcomeActionOutcome.card_updated:
            self._resume(f"{who} logged that the card was updated")
            self._restart_silence()
        elif outcome == LogOutcomeActionOutcome.dispute:
            self._dispute(who)
        elif outcome == LogOutcomeActionOutcome.churn_risk:
            # Nothing changes but the record: finance hears about it (simulated).
            self._unwritten.append(
                (
                    "notice_sent",
                    f"{who} flagged churn risk; finance notified (simulated)",
                    {"outcome": "churn_risk", "notified": "finance", "simulated": True},
                )
            )
        else:
            self._no_response(who)

    def _start_outreach(self, channel: str, who: str) -> None:
        """The owner is reaching out: hold automated messages and charges, and remind them
        if no outcome is logged within the silence period."""
        self._drop("charge", "pause", "promise")
        self._paused = False
        self._promise_date = None
        previous = (self._mode, self._suspension_reason)
        self._mode, self._suspension_reason = "suspended", "owner_outreach"
        self._awaiting = "outcome"
        self._restart_silence()
        self._unwritten.append(
            (
                "mode_changed",
                f"{who} started outreach by {channel}. Automated messages are held.",
                {
                    "from": previous[0],
                    "to": "suspended",
                    "previous_suspension_reason": previous[1],
                    "suspension_reason": "owner_outreach",
                    "channel": channel,
                },
            )
        )

    def _dispute(self, who: str) -> None:
        """Support takes over: collection suspended, access kept, no owner reminders."""
        self._drop(*_SILENCE, "charge", "pause", "promise")
        self._paused = False
        self._promise_date = None
        previous = (self._mode, self._suspension_reason)
        self._mode, self._suspension_reason = "suspended", "dispute"
        self._unwritten += [
            (
                "mode_changed",
                f"Collection suspended: {who} logged a dispute. Access is kept while disputed.",
                {
                    "from": previous[0],
                    "to": "suspended",
                    "previous_suspension_reason": previous[1],
                    "suspension_reason": "dispute",
                },
            ),
            (
                "notice_sent",
                "Support notified of the dispute (simulated)",
                {"outcome": "dispute", "notified": "support", "simulated": True},
            ),
        ]

    def _no_response(self, who: str) -> None:
        """Back to delegated: the payment provider retries on its own schedule."""
        self._drop(*_SILENCE, "charge", "pause", "promise")
        self._paused = False
        self._promise_date = None
        previous = (self._mode, self._suspension_reason)
        self._mode, self._suspension_reason = "delegated", None
        self._unwritten.append(
            (
                "mode_changed",
                f"{who} logged no response: switched from {previous[0]} to delegated; "
                "the payment provider retries",
                {
                    "from": previous[0],
                    "to": "delegated",
                    "previous_suspension_reason": previous[1],
                },
            )
        )

    async def _assign_owner(self, owner_id: str, name: str, who: str) -> None:
        """Make `owner_id` the case's owner, alert them, and point the silence timer at them."""
        previous_id, previous_name = self._owner_id, self._owner_name
        self._owner_id, self._owner_name = owner_id, name
        self._owner_assigned = True
        if any(s.kind in _SILENCE for s in self._steps):
            self._restart_silence()
        channels = await self._notify(
            f"{name}: {who} assigned you {self._customer_name}'s case "
            f"({_money(self._amount_due, self._currency)} due, invoice "
            f"{self._start.event.invoice_id}). Recovery is {self._mode}. "
            f"Case {self._start.case_id}."
        )
        self._unwritten.append(
            (
                "owner_alerted",
                f"{name} alerted by {_join(channels)}: now owns the case (was {previous_name})",
                {
                    "channels": channels,
                    "owner_id": owner_id,
                    "previous_owner_id": previous_id,
                },
            )
        )

    # ── Timers ──

    async def _run_step(self, step: Step) -> None:
        if step.kind == "owner_reminder":
            channels = await self._notify(
                f"Reminder for {self._owner_name}: no {self._awaiting} logged for "
                f"{self._customer_name} after {step.day} days. Case {self._start.case_id}."
            )
            await self._write(
                [
                    (
                        "owner_alerted",
                        f"{self._owner_name} reminded by {_join(channels)}: "
                        f"no {self._awaiting} logged after {step.day} days",
                        {"channels": channels, "day": step.day},
                    )
                ]
            )
        elif step.kind == "owner_escalation":
            await self._escalate(step)
        elif step.kind == "access":
            assert step.stage is not None
            self._access_due = step
            async with self._access_lock:
                self._access_due = None
                if step.cancelled:  # waived while this waited for the lock
                    return
                if step.at > workflow.now():  # grace extended meanwhile
                    self._steps.append(step)
                    return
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
        elif step.kind == "pause":
            self._resume("Support pause ended")  # written by the main loop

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

    def _drop(self, *kinds: str) -> None:
        self._steps = [s for s in self._steps if s.kind not in kinds]

    def _restart_silence(self) -> None:
        """Remind the owner after the silence period from now, and escalate after twice it."""
        self._drop(*_SILENCE)
        reminder, escalation = self._at(self._silence_days), self._at(2 * self._silence_days)
        self._steps += [
            Step(
                "owner_reminder",
                self._day_of(reminder),
                reminder,
                f"Remind {self._owner_name} if no {self._awaiting} is logged",
            ),
            Step(
                "owner_escalation",
                self._day_of(escalation),
                escalation,
                f"Escalate to finance and resume collection if {self._owner_name} stays silent",
            ),
        ]

    def _day_of(self, at: datetime) -> int:
        """The policy day (counted from the start) that `at` falls on."""
        assert self._started_at is not None
        return math.ceil((at - self._started_at).total_seconds() / self._day_seconds)

    def _at(self, days: float) -> datetime:
        """`days` policy days from now."""
        return workflow.now() + timedelta(seconds=days * self._day_seconds)

    def _access_steps(self) -> list[Step]:
        """Access stages not applied yet, earliest first, including one the main loop has
        taken off the timers but is still waiting to apply."""
        steps = [s for s in self._steps if s.kind == "access"]
        if self._access_due is not None and not self._access_due.cancelled:
            steps.append(self._access_due)
        return sorted(steps, key=lambda s: (s.at, s.day))

    def _next_access(self) -> Step | None:
        steps = self._access_steps()
        return steps[0] if steps else None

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
        if self._mode == "suspended" and self._suspension_reason == "dispute":
            return {
                "type": "close",
                "at": None,
                "description": "Routed to support; access kept while disputed",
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

    async def _assess(self, snapshot: CustomerSnapshot) -> None:
        """Ask for an advisory recommendation from `snapshot` and store it on the case.

        Patched in, so workflows started before the assessment existed replay as they ran.
        A failure is logged, never raised: recovery doesn't depend on advice.
        """
        if not workflow.patched("assess-case"):
            return
        case_id = self._start.case_id
        try:
            recommendation = await workflow.execute_activity_method(
                RecoveryActivities.assess_case,
                args=[case_id, snapshot.model_dump(mode="json"), self._segment_policy],
                start_to_close_timeout=ASSESS_TIMEOUT,
                retry_policy=ASSESS_RETRY,
            )
            # Keyed by run and snapshot: a retry replays, a new snapshot stores a new one.
            key = f"{workflow.info().run_id}:rec:{snapshot.snapshot_hash}"
            await workflow.execute_activity_method(
                RecoveryActivities.store_recommendation,
                args=[case_id, key, recommendation],
                start_to_close_timeout=ACTIVITY_TIMEOUT,
                retry_policy=ASSESS_RETRY,
            )
        except ActivityError as exc:
            workflow.logger.warning("Assessment of %s skipped: %s", case_id, exc.cause or exc)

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
        if self._owner_assigned:
            body["owner_id"] = self._owner_id
        # Deterministic per run and version: a retried write replays instead of conflicting.
        key = f"{workflow.info().run_id}:{self._expected_version}"
        case = await self._act(RecoveryActivities.write_state, self._start.case_id, key, body)
        self._expected_version = int(case["version"])
