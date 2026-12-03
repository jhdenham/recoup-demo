# Generated from openapi.yaml by datamodel-codegen. Do not edit by hand.
# Regenerate with: uv run datamodel-codegen

from __future__ import annotations

from datetime import date
from enum import Enum, StrEnum
from typing import Annotated, Any, Literal

from pydantic import AnyUrl, AwareDatetime, BaseModel, ConfigDict, EmailStr, Field, RootModel


class ProblemError(BaseModel):
    field: str
    code: str
    message: str


class Problem(BaseModel):
    """
    RFC 9457 problem details.
    """

    type: AnyUrl
    title: str
    status: int
    detail: str | None = None
    code: Annotated[
        str,
        Field(
            description="Stable, machine-readable error code.",
            examples=[
                "validation_failed",
                "not_found",
                "scope_missing",
                "idempotency_key_reused",
                "version_conflict",
                "action_not_allowed",
                "not_implemented",
            ],
        ),
    ]
    errors: list[ProblemError] | None = None
    request_id: str


class Page(BaseModel):
    next_cursor: str | None
    has_more: bool


class Currency(RootModel[str]):
    root: Annotated[
        str, Field(description="ISO 4217, lower case.", examples=["usd"], pattern="^[a-z]{3}$")
    ]


class ActorType(StrEnum):
    user = "user"
    service = "service"
    workflow = "workflow"
    policy = "policy"


class Actor(BaseModel):
    type: ActorType
    id: Annotated[str, Field(examples=["usr_owner_dana"])]
    display_name: str | None = None


class Segment(StrEnum):
    self_serve = "self_serve"
    managed = "managed"
    enterprise = "enterprise"


class Source(StrEnum):
    stripe = "stripe"
    zendesk = "zendesk"
    crm = "crm"
    product = "product"
    csv = "csv"
    api = "api"


class CaseId(RootModel[str]):
    root: Annotated[
        str, Field(examples=["cas_01JF3Q8Z7K2M4P6R8T0V2X4Z6B"], pattern="^cas_[0-9A-Z]{26}$")
    ]


class CustomerId(RootModel[str]):
    root: Annotated[
        str, Field(examples=["cus_01JF2A7M3N5P7Q9R1S3T5V7W9X"], pattern="^cus_[0-9A-Z]{26}$")
    ]


class ActionId(RootModel[str]):
    root: Annotated[
        str, Field(examples=["act_01JF3QD4E6G8J0K2M4N6P8R0S2"], pattern="^act_[0-9A-Z]{26}$")
    ]


class WebhookEventId(RootModel[str]):
    root: Annotated[
        str, Field(examples=["evt_01JF3QH2K4M6N8P0R2S4T6V8W0"], pattern="^evt_[0-9A-Z]{26}$")
    ]


class CaseKind(StrEnum):
    """
    `failed_payment` is P1 (self-serve cards), `overdue_invoice` is P2 (invoiced accounts), `dispute` is P3 (chargebacks).
    """

    failed_payment = "failed_payment"
    overdue_invoice = "overdue_invoice"
    dispute = "dispute"


class CaseState(StrEnum):
    pending_start = "pending_start"
    active = "active"
    resolved = "resolved"


class RecoveryMode(StrEnum):
    delegated = "delegated"
    managed = "managed"
    suspended = "suspended"


class SuspensionReason(StrEnum):
    owner_outreach = "owner_outreach"
    promise_to_pay = "promise_to_pay"
    dispute = "dispute"
    support_pause = "support_pause"


class AccessStage(StrEnum):
    full = "full"
    read_only = "read_only"
    locked = "locked"


class Resolution(StrEnum):
    recovered = "recovered"
    account_suspended = "account_suspended"
    written_off = "written_off"
    canceled = "canceled"


class NextStepType(StrEnum):
    provider_retry = "provider_retry"
    charge_attempt = "charge_attempt"
    owner_reminder = "owner_reminder"
    resume_collection = "resume_collection"
    access_downgrade = "access_downgrade"
    close = "close"


class NextStep(BaseModel):
    type: NextStepType
    at: AwareDatetime | None
    description: Annotated[
        str | None, Field(examples=["Resume collection on Dec 9 if no payment"])
    ] = None


class CaseFlag(StrEnum):
    open_billing_ticket = "open_billing_ticket"
    provisional_customer = "provisional_customer"
    hard_decline = "hard_decline"
    high_value = "high_value"
    repeat_late_payer = "repeat_late_payer"
    usage_declining = "usage_declining"


class TimelineEntryType(StrEnum):
    case_opened = "case_opened"
    payment_failed = "payment_failed"
    payment_succeeded = "payment_succeeded"
    payment_method_updated = "payment_method_updated"
    invoice_overdue = "invoice_overdue"
    dispute_opened = "dispute_opened"
    dispute_closed = "dispute_closed"
    support_ticket_flagged = "support_ticket_flagged"
    mode_changed = "mode_changed"
    access_changed = "access_changed"
    notice_sent = "notice_sent"
    owner_alerted = "owner_alerted"
    action_recorded = "action_recorded"
    recommendation_added = "recommendation_added"
    customer_linked = "customer_linked"
    facts_changed = "facts_changed"
    case_resolved = "case_resolved"


class TimelineEntry(BaseModel):
    id: Annotated[str, Field(pattern="^tle_[0-9A-Z]{26}$")]
    case_id: CaseId
    at: AwareDatetime
    type: TimelineEntryType
    summary: Annotated[str, Field(examples=["Collection suspended: promise to pay by Dec 9"])]
    actor: Actor
    data: dict[str, Any] | None = None


class ActionType(StrEnum):
    start_outreach = "start_outreach"
    log_outcome = "log_outcome"
    pause = "pause"
    resume = "resume"
    extend_grace = "extend_grace"
    waive = "waive"
    assign_owner = "assign_owner"
    write_off = "write_off"


class ActionBase(BaseModel):
    reason: Annotated[
        str,
        Field(description="Recorded in the audit log and timeline.", max_length=1000, min_length=3),
    ]


class StartOutreachActionChannel(StrEnum):
    phone = "phone"
    email = "email"
    meeting = "meeting"
    other = "other"


class StartOutreachAction(ActionBase):
    type: Literal["start_outreach"]
    channel: StartOutreachActionChannel | None = "email"


class LogOutcomeActionOutcome(StrEnum):
    promise_to_pay = "promise_to_pay"
    card_updated = "card_updated"
    dispute = "dispute"
    churn_risk = "churn_risk"
    no_response = "no_response"


class LogOutcomeAction(ActionBase):
    type: Literal["log_outcome"]
    outcome: LogOutcomeActionOutcome
    promise_date: Annotated[
        date | None, Field(description="Required when `outcome` is `promise_to_pay`.")
    ] = None


class PauseAction(ActionBase):
    type: Literal["pause"]
    pause_days: Annotated[int, Field(ge=1, le=30)]


class ResumeAction(ActionBase):
    type: Literal["resume"]


class ExtendGraceAction(ActionBase):
    type: Literal["extend_grace"]
    extra_days: Annotated[int, Field(ge=1, le=30)]


class WaiveActionWaive(StrEnum):
    late_fee = "late_fee"
    access_downgrade = "access_downgrade"


class WaiveAction(ActionBase):
    type: Literal["waive"]
    waive: WaiveActionWaive


class AssignOwnerAction(ActionBase):
    type: Literal["assign_owner"]
    owner_id: str


class WriteOffAction(ActionBase):
    type: Literal["write_off"]
    amount: Annotated[int, Field(description="Minor units; at most the amount due.", ge=1)]


class ActionStatus(StrEnum):
    """
    `accepted` = signal sent; `applied` = Update succeeded; `rejected` = validator refused it.
    """

    accepted = "accepted"
    applied = "applied"
    rejected = "rejected"


class ActionResult(BaseModel):
    """
    The workflow's status after an Update.
    """

    mode: RecoveryMode | None = None
    access_stage: AccessStage | None = None
    next_step: NextStep | None = None


class Action(BaseModel):
    id: ActionId
    case_id: CaseId
    type: ActionType
    params: Annotated[
        dict[str, Any], Field(description="The type-specific fields from the request.")
    ]
    reason: str
    status: Annotated[
        ActionStatus,
        Field(
            description="`accepted` = signal sent; `applied` = Update succeeded; `rejected` = validator refused it."
        ),
    ]
    result: Annotated[
        ActionResult | None, Field(description="The workflow's status after an Update.")
    ] = None
    actor: Actor
    temporal_ref: Annotated[str | None, Field(description="Signal name or Update ID")] = None
    created_at: AwareDatetime


class RecommendationSuggestionRouteTo(StrEnum):
    automation = "automation"
    account_owner = "account_owner"
    support = "support"


class RecommendationSuggestion(BaseModel):
    mode: RecoveryMode | None = None
    grace_days: Annotated[int | None, Field(ge=0)] = None
    offer_extension: bool | None = None
    route_to: RecommendationSuggestionRouteTo | None = None


class RecommendationDecision(Enum):
    accepted = "accepted"
    overridden = "overridden"
    NoneType_None = None


class Recommendation(BaseModel):
    id: Annotated[str, Field(pattern="^rec_[0-9A-Z]{26}$")]
    case_id: CaseId
    suggestion: RecommendationSuggestion
    reasons: list[str]
    facts_as_of: AwareDatetime
    snapshot_hash: str
    policy_version: str
    model: Annotated[
        str | None,
        Field(
            description="What produced it, `rules` or a model ID. A rules recommendation says in its reasons why the model wasn't used.",
            examples=["rules"],
        ),
    ] = None
    within_policy_limits: Annotated[
        bool,
        Field(
            description="Whether the suggestion stays within the pinned policy's terms (grace no longer than the segment's). Checked by the Case API."
        ),
    ]
    decision: RecommendationDecision | None = None
    decided_by: str | None = None
    decided_at: AwareDatetime | None = None
    created_at: AwareDatetime


class LlmCallInputOutcome(StrEnum):
    """
    `rejected`: the model answered but the caller's checks refused the answer.
    """

    ok = "ok"
    rejected = "rejected"
    timeout = "timeout"
    refusal = "refusal"
    invalid_output = "invalid_output"
    error = "error"


class LlmCallInput(BaseModel):
    """
    One model call. Cost is captured at call time from the prices then in effect, so it stays right when prices change; tokens are kept so it can be recomputed.
    """

    purpose: Annotated[
        str,
        Field(
            description="What the call was for, e.g. `case_assessment`.",
            examples=["case_assessment"],
            max_length=60,
        ),
    ]
    provider: Annotated[str, Field(examples=["openai"], max_length=40)]
    model: Annotated[str, Field(examples=["gpt-6-luna"], max_length=100)]
    case_id: CaseId | None = None
    subject_ref: Annotated[
        str | None,
        Field(
            description="What the call was about, e.g. the snapshot hash an assessment read.",
            max_length=200,
        ),
    ] = None
    outcome: Annotated[
        LlmCallInputOutcome,
        Field(
            description="`rejected`: the model answered but the caller's checks refused the answer."
        ),
    ]
    error: Annotated[str | None, Field(max_length=500)] = None
    started_at: AwareDatetime
    latency_ms: Annotated[int, Field(ge=0)]
    input_tokens: Annotated[int | None, Field(ge=0)] = None
    output_tokens: Annotated[int | None, Field(ge=0)] = None
    provider_request_id: Annotated[str | None, Field(max_length=200)] = None
    input_price_micros_per_mtok: Annotated[
        int | None, Field(description="Price per million input tokens at call time", ge=0)
    ] = None
    output_price_micros_per_mtok: Annotated[int | None, Field(ge=0)] = None
    cost_micros: Annotated[
        int | None,
        Field(
            description="Estimated cost in millionths of the currency unit; null if no price was configured. Ignores provider discounts such as cached input.",
            ge=0,
        ),
    ] = None
    currency: Annotated[str | None, Field(examples=["usd"])] = None


class LlmCall(LlmCallInput):
    id: Annotated[str, Field(pattern="^llm_[0-9A-Z]{26}$")]
    created_at: AwareDatetime


class DisputeStatus(StrEnum):
    needs_response = "needs_response"
    evidence_ready = "evidence_ready"
    submitted = "submitted"
    won = "won"
    lost = "lost"


class DisputeEvidenceItemKind(StrEnum):
    invoice = "invoice"
    usage = "usage"
    contract = "contract"
    communication = "communication"


class DisputeEvidenceItem(BaseModel):
    kind: DisputeEvidenceItemKind | None = None
    ref: str | None = None
    approved_by: str | None = None


class Dispute(BaseModel):
    case_id: CaseId
    provider_dispute_id: Annotated[str, Field(examples=["dp_1QXz9aLkdIwHu7ix"])]
    reason: Annotated[str, Field(examples=["product_not_received"])]
    amount: int
    currency: Currency
    status: DisputeStatus
    respond_by: AwareDatetime
    evidence: list[DisputeEvidenceItem] | None = None


class CustomerStatus(StrEnum):
    active = "active"
    provisional = "provisional"
    merged = "merged"


class Customer(BaseModel):
    id: CustomerId
    display_name: str
    segment: Segment
    account_owner_id: str | None = None
    status: CustomerStatus
    merged_into_id: CustomerId | None = None
    open_case_count: Annotated[int | None, Field(ge=0)] = None
    created_at: AwareDatetime
    updated_at: AwareDatetime


class IdType(StrEnum):
    customer = "customer"
    org = "org"
    account = "account"
    email_domain = "email_domain"


class IdentityLinkedBy(StrEnum):
    rule = "rule"
    manual = "manual"
    import_ = "import"


class Identity(BaseModel):
    id: Annotated[str, Field(pattern="^idn_[0-9A-Z]{26}$")]
    customer_id: CustomerId
    source: Source
    id_type: IdType
    external_id: Annotated[str, Field(examples=["cus_Qx81LkdIwHu7ix"])]
    linked_by: IdentityLinkedBy
    batch_id: str | None = None


class FactType(StrEnum):
    payment = "payment"
    usage_daily = "usage_daily"
    account = "account"
    support = "support"


class PaymentFactValueEvent(StrEnum):
    paid_on_time = "paid_on_time"
    paid_late = "paid_late"
    failed = "failed"
    refunded = "refunded"


class PaymentFactValue(BaseModel):
    event: PaymentFactValueEvent
    invoice_id: str | None = None
    amount: int | None = None
    currency: Currency | None = None
    days_late: Annotated[int | None, Field(ge=0)] = None


class SupportFactValueCategory(StrEnum):
    billing_complaint = "billing_complaint"
    cancellation = "cancellation"
    refund_request = "refund_request"
    other = "other"


class SupportFactValue(BaseModel):
    """
    Ticket text is never stored, only the category, date and link. Other fields are rejected.
    """

    model_config = ConfigDict(
        extra="forbid",
    )
    open_billing_ticket: Annotated[
        bool, Field(description="`true` while a billing ticket is open.")
    ]
    category: SupportFactValueCategory | None = None
    ticket_url: AnyUrl | None = None
    opened_at: AwareDatetime | None = None


class UsageDailyFactValue(BaseModel):
    """
    One day of product usage.
    """

    active_users: Annotated[int, Field(ge=0)]
    last_login_at: AwareDatetime | None = None


class AccountFactValue(BaseModel):
    """
    The commercial account, from the CRM.
    """

    plan: Annotated[str, Field(examples=["enterprise-annual"])]
    contract_value: Annotated[int, Field(description="Annual contract value in minor units.", ge=0)]
    currency: Currency
    renewal_date: date | None = None


class DerivedFlagName(StrEnum):
    repeat_late_payer = "repeat_late_payer"
    usage_declining = "usage_declining"
    open_billing_ticket = "open_billing_ticket"
    high_value = "high_value"
    provisional_customer = "provisional_customer"


class DerivedFlagDerivedFromItem(BaseModel):
    fact_id: str
    fact_type: FactType
    as_of: AwareDatetime


class DerivedFlag(BaseModel):
    """
    A flag derived from the customer's facts in the snapshot, with the reason and the facts it came from.
    """

    name: DerivedFlagName
    reason: Annotated[
        str, Field(examples=["3 failed or late payments in the last 365 days (policy: 2 or more)"])
    ]
    derived_from: list[DerivedFlagDerivedFromItem]
    rules_version: Annotated[
        str, Field(description="The policy version whose thresholds were used.")
    ]


class FactStaleness(BaseModel):
    stale: Annotated[
        bool,
        Field(
            description="`true` if the newest fact of this type is older than `limit_days`, or there is none."
        ),
    ]
    as_of: AwareDatetime | None = None
    age_days: Annotated[float | None, Field(ge=0.0)] = None
    limit_days: Annotated[int, Field(ge=1)]


class IngestCustomerIdentity(BaseModel):
    source: Source
    id_type: IdType
    external_id: str


class IngestCustomer(BaseModel):
    external_id: Annotated[str, Field(description="The customer's ID in the sending system.")]
    display_name: Annotated[str, Field(max_length=200)]
    segment: Segment
    account_owner_email: EmailStr | None = None
    identities: Annotated[
        list[IngestCustomerIdentity] | None,
        Field(description="Extra outside IDs, e.g. the Stripe customer ID."),
    ] = None


class IngestIdentityMatch(BaseModel):
    """
    Find the customer by an identity they already have, when `customer_id` is not known.
    """

    source: Source
    id_type: IdType
    external_id: str


class IngestIdentity(BaseModel):
    customer_id: CustomerId | None = None
    match: Annotated[
        IngestIdentityMatch | None,
        Field(
            description="Find the customer by an identity they already have, when `customer_id` is not known."
        ),
    ] = None
    source: Source
    id_type: IdType
    external_id: str


class BatchKind(StrEnum):
    api = "api"
    csv = "csv"
    stream = "stream"
    crm_sync = "crm_sync"
    backfill = "backfill"


class BatchStatus(StrEnum):
    validating = "validating"
    dry_run_ready = "dry_run_ready"
    committing = "committing"
    committed = "committed"
    failed = "failed"
    rolled_back = "rolled_back"


class BatchError(BaseModel):
    row: int
    field: str
    message: str


class Batch(BaseModel):
    id: Annotated[str, Field(pattern="^bat_[0-9A-Z]{26}$")]
    kind: BatchKind
    status: BatchStatus
    dry_run: bool
    filename: str | None = None
    rows_in: Annotated[int, Field(ge=0)]
    rows_matched: Annotated[int, Field(ge=0)]
    rows_unmatched: Annotated[int, Field(ge=0)]
    rows_errored: Annotated[int, Field(ge=0)]
    match_rate: Annotated[float | None, Field(ge=0.0, le=1.0)] = None
    errors: Annotated[
        list[BatchError] | None, Field(description="The first 100 row errors.", max_length=100)
    ] = None
    workflow_id: Annotated[
        str | None, Field(examples=["import-bat_01JF3Q5V7X9Z1B3D5F7H9K1M3P"])
    ] = None
    created_by: Actor | None = None
    created_at: AwareDatetime
    committed_at: AwareDatetime | None = None


class UnmatchedStatus(StrEnum):
    open = "open"
    linked = "linked"
    ignored = "ignored"


class UnmatchedRecordRecordKind(StrEnum):
    event = "event"
    customer = "customer"
    identity = "identity"
    fact = "fact"


class UnmatchedRecord(BaseModel):
    id: Annotated[str, Field(pattern="^unm_[0-9A-Z]{26}$")]
    source: Source
    record_kind: UnmatchedRecordRecordKind | None = None
    candidate_keys: Annotated[
        dict[str, str],
        Field(
            examples=[{"stripe_customer_id": "cus_Qx99ZzUnknown", "email_domain": "acme-labs.io"}]
        ),
    ]
    summary: Annotated[
        str | None, Field(examples=["Stripe invoice.payment_failed for $480.00"])
    ] = None
    case_id: Annotated[
        CaseId | None,
        Field(description="Set when the record opened a case under a provisional customer."),
    ] = None
    status: UnmatchedStatus
    linked_customer_id: CustomerId | None = None
    resolved_by: str | None = None
    batch_id: str | None = None
    created_at: AwareDatetime
    resolved_at: AwareDatetime | None = None


class MappingRuleInput(BaseModel):
    source: Source
    field_path: Annotated[str, Field(examples=["metadata.crm_account_id"])]
    id_type: IdType
    priority: Annotated[int, Field(ge=1, le=100)]
    active: bool | None = True


class MappingRule(MappingRuleInput):
    id: Annotated[str, Field(pattern="^mpr_[0-9A-Z]{26}$")]


class PolicySummaryStatus(StrEnum):
    draft = "draft"
    live = "live"
    retired = "retired"


class PolicySummary(BaseModel):
    version: Annotated[str, Field(examples=["2026-11-28.1"])]
    status: PolicySummaryStatus
    notes: str | None = None
    created_by: str | None = None
    created_at: AwareDatetime
    published_at: AwareDatetime | None = None


class SegmentPolicyRetryScheduleDay(RootModel[int]):
    root: Annotated[int, Field(ge=0)]


class SegmentPolicyAccessStage(BaseModel):
    stage: AccessStage
    after_days: Annotated[int, Field(ge=0)]


class SegmentPolicy(BaseModel):
    start_mode: RecoveryMode
    grace_days: Annotated[int, Field(ge=0)]
    retry_schedule_days: Annotated[
        list[SegmentPolicyRetryScheduleDay] | None,
        Field(description="Days after failure for managed-mode attempts."),
    ] = None
    access_stages: Annotated[
        list[SegmentPolicyAccessStage],
        Field(description="When each access stage starts, in days after failure."),
    ]
    owner_outreach: Annotated[
        bool, Field(description="Alert the account owner and suspend automation.")
    ]
    owner_silence_days: Annotated[int | None, Field(ge=1)] = None
    max_promise_days: Annotated[int, Field(ge=0)]
    pause_on_open_billing_ticket: bool | None = True
    high_value_threshold: Annotated[
        int | None,
        Field(
            description="Minor units. Amounts and contract values at or above it are `high_value`.",
            ge=0,
        ),
    ] = None
    late_payment_count: Annotated[
        int | None,
        Field(
            description="Failed or late payments within `late_payment_window_days` that make a customer a `repeat_late_payer`.",
            ge=1,
        ),
    ] = 2
    late_payment_window_days: Annotated[int | None, Field(ge=1)] = 365
    usage_decline_pct: Annotated[
        int | None,
        Field(
            description="Drop in average daily active users, last window against the one before, that sets `usage_declining`.",
            ge=1,
            le=100,
        ),
    ] = 30
    usage_window_days: Annotated[int | None, Field(ge=1)] = 30


class Policy(PolicySummary):
    default_segment: Annotated[
        Segment, Field(description="The cautious policy used for provisional customers.")
    ]
    segments: dict[Segment, SegmentPolicy]


class AuditEventTargetType(StrEnum):
    case = "case"
    customer = "customer"
    batch = "batch"
    unmatched_record = "unmatched_record"
    policy = "policy"
    webhook_subscription = "webhook_subscription"
    recommendation = "recommendation"


class AuditEventTarget(BaseModel):
    type: AuditEventTargetType
    id: str


class AuditEventOutcome(StrEnum):
    success = "success"
    rejected = "rejected"
    error = "error"


class AuditEvent(BaseModel):
    id: Annotated[str, Field(pattern="^aud_[0-9A-Z]{26}$")]
    at: AwareDatetime
    actor: Actor
    client_id: Annotated[str | None, Field(examples=["ops-console"])] = None
    action: Annotated[
        str,
        Field(
            examples=[
                "case.action.log_outcome",
                "ingest.batch.commit",
                "unmatched.link",
                "webhook_subscription.create",
            ]
        ),
    ]
    target: AuditEventTarget
    reason: str | None = None
    outcome: AuditEventOutcome | None = None
    request_id: str
    changes: dict[str, Any] | None = None


class MetricCell(BaseModel):
    cases: int
    recovered: int
    recovery_rate: float
    recovered_amount: Annotated[int, Field(description="Minor units.")]


class RecoveryMetricsGroup(BaseModel):
    key: str
    treatment: MetricCell
    holdout: MetricCell | None = None
    lift_pts: Annotated[
        float | None, Field(description="Recovery rate difference in percentage points.")
    ] = None


class RecoveryMetrics(BaseModel):
    from_: Annotated[date, Field(alias="from")]
    to: date
    currency: Currency
    groups: list[RecoveryMetricsGroup]


class WebhookEventType(StrEnum):
    case_opened = "case.opened"
    case_mode_changed = "case.mode_changed"
    case_access_changed = "case.access_changed"
    case_action_recorded = "case.action_recorded"
    case_owner_assigned = "case.owner_assigned"
    case_resolved = "case.resolved"
    customer_unmatched = "customer.unmatched"
    ping = "ping"


class WebhookSubscription(BaseModel):
    id: Annotated[str, Field(pattern="^whs_[0-9A-Z]{26}$")]
    url: AnyUrl
    events: list[WebhookEventType]
    description: str | None = None
    active: bool
    created_at: AwareDatetime


class DeliveryStatus(StrEnum):
    pending = "pending"
    succeeded = "succeeded"
    failed = "failed"
    retrying = "retrying"


class WebhookDelivery(BaseModel):
    id: Annotated[str, Field(pattern="^whd_[0-9A-Z]{26}$")]
    subscription_id: str
    event_id: WebhookEventId
    event_type: WebhookEventType
    status: DeliveryStatus
    attempts: Annotated[int, Field(ge=0)]
    last_response_status: int | None = None
    last_error: str | None = None
    next_attempt_at: AwareDatetime | None = None
    created_at: AwareDatetime


class DomainEventType(StrEnum):
    payment_failed = "payment_failed"
    payment_succeeded = "payment_succeeded"
    payment_method_updated = "payment_method_updated"
    invoice_overdue = "invoice_overdue"
    dispute_opened = "dispute_opened"
    dispute_closed = "dispute_closed"
    support_ticket_flagged = "support_ticket_flagged"


class DomainEvent(BaseModel):
    """
    A provider or support event after the gateway has verified, deduplicated and normalized it.
    """

    event_id: Annotated[
        str,
        Field(
            description="The provider's event ID; also the Idempotency-Key.",
            examples=["evt_1QXyZ5LkdIwHu7ix"],
        ),
    ]
    type: DomainEventType
    provider: Annotated[str, Field(examples=["stripe"])]
    occurred_at: AwareDatetime
    invoice_id: str
    provider_customer_id: Annotated[str, Field(examples=["cus_Qx81LkdIwHu7ix"])]
    amount_due: Annotated[int | None, Field(ge=0)] = None
    currency: Currency | None = None
    decline_code: Annotated[str | None, Field(examples=["insufficient_funds"])] = None
    hard_decline: bool | None = False
    attempt_count: Annotated[int | None, Field(ge=0)] = None
    metadata: Annotated[
        dict[str, str] | None,
        Field(description="Provider metadata used by mapping rules, e.g. `crm_account_id`."),
    ] = None


class EventResultMatchedBy(StrEnum):
    identity = "identity"
    mapping_rule = "mapping_rule"
    provisional = "provisional"


class EventResult(BaseModel):
    case_id: CaseId
    workflow_id: str
    customer_id: CustomerId
    matched_by: EventResultMatchedBy
    case_created: bool
    unmatched_id: str | None = None


class CustomerSnapshotAccountOwner(BaseModel):
    """
    The customer's account owner, so the workflow can name them on the timeline.
    """

    id: Annotated[str, Field(examples=["usr_owner_dana"])]
    display_name: Annotated[str, Field(examples=["Dana Ortiz"])]


class MeRole(StrEnum):
    account_owner = "account_owner"
    support_agent = "support_agent"
    finance = "finance"
    admin = "admin"
    service = "service"


class Me(BaseModel):
    id: Annotated[str, Field(examples=["usr_owner_dana"])]
    display_name: Annotated[str, Field(examples=["Dana Ortiz"])]
    role: MeRole
    scopes: list[str]
    owner_scoped: Annotated[
        bool | None,
        Field(
            description="`true` if case and customer lists are limited to the accounts this user owns."
        ),
    ] = None


class HealthStatus(StrEnum):
    ok = "ok"
    degraded = "degraded"
    down = "down"


class HealthChecksPostgres(StrEnum):
    ok = "ok"
    down = "down"


class HealthChecksTemporal(StrEnum):
    ok = "ok"
    down = "down"


class HealthChecks(BaseModel):
    postgres: HealthChecksPostgres | None = None
    temporal: HealthChecksTemporal | None = None


class Health(BaseModel):
    status: HealthStatus
    checks: HealthChecks
    version: str | None = None


class Value(
    RootModel[
        PaymentFactValue
        | SupportFactValue
        | UsageDailyFactValue
        | AccountFactValue
        | dict[str, Any]
    ]
):
    root: Annotated[
        PaymentFactValue
        | SupportFactValue
        | UsageDailyFactValue
        | AccountFactValue
        | dict[str, Any],
        Field(description="Shape depends on `fact_type` and `schema_version`."),
    ]


class Match(BaseModel):
    """
    Find the customer by an identity they already have, when `customer_id` is not known.
    """

    source: Source
    id_type: IdType
    external_id: str


class SuggestionRouteTo(StrEnum):
    automation = "automation"
    account_owner = "account_owner"
    support = "support"


class Suggestion(BaseModel):
    mode: RecoveryMode | None = None
    grace_days: Annotated[int | None, Field(ge=0)] = None
    offer_extension: bool | None = None
    route_to: SuggestionRouteTo | None = None


class AccessStagesAccessStage(BaseModel):
    stage: AccessStage
    after_days: Annotated[int, Field(ge=0)]


class AccessStages(RootModel[list[AccessStagesAccessStage]]):
    """
    When each access stage starts, in days after failure.
    """

    root: Annotated[
        list[AccessStagesAccessStage],
        Field(description="When each access stage starts, in days after failure."),
    ]


class Type(StrEnum):
    case_opened = "case_opened"
    payment_failed = "payment_failed"
    payment_succeeded = "payment_succeeded"
    payment_method_updated = "payment_method_updated"
    invoice_overdue = "invoice_overdue"
    dispute_opened = "dispute_opened"
    dispute_closed = "dispute_closed"
    support_ticket_flagged = "support_ticket_flagged"
    mode_changed = "mode_changed"
    access_changed = "access_changed"
    notice_sent = "notice_sent"
    owner_alerted = "owner_alerted"
    action_recorded = "action_recorded"
    recommendation_added = "recommendation_added"
    customer_linked = "customer_linked"
    facts_changed = "facts_changed"
    case_resolved = "case_resolved"


class CustomerRef(BaseModel):
    id: CustomerId
    display_name: str
    segment: Segment
    status: CustomerStatus


class Case(BaseModel):
    id: CaseId
    kind: CaseKind
    customer: CustomerRef
    provider: Annotated[str, Field(examples=["stripe"])]
    invoice_id: Annotated[str, Field(examples=["in_1QXyZ2LkdIwHu7ix"])]
    amount_due: Annotated[int, Field(description="Minor units.", ge=0)]
    currency: Currency
    state: CaseState
    mode: RecoveryMode | None = None
    suspension_reason: SuspensionReason | None = None
    access_stage: AccessStage
    resolution: Resolution | None = None
    owner_id: str | None = None
    next_step: NextStep | None = None
    attempt_count: Annotated[int | None, Field(ge=0)] = None
    flags: Annotated[
        list[CaseFlag] | None,
        Field(
            description="Flags derived from the customer's facts under the case's pinned policy (see `DerivedFlag`), plus `hard_decline` from the opening event."
        ),
    ] = None
    policy_version: str
    holdout: bool
    workflow_id: Annotated[str, Field(examples=["recovery-stripe-in_1QXyZ2LkdIwHu7ix"])]
    version: Annotated[int, Field(ge=0)]
    created_at: AwareDatetime
    updated_at: AwareDatetime
    resolved_at: AwareDatetime | None = None


class CaseDetail(Case):
    live: Annotated[
        bool,
        Field(
            description="`true` if `next_step` came from the workflow query, `false` if from the case store."
        ),
    ]
    allowed_actions: Annotated[
        list[ActionType],
        Field(
            description="Action types the caller may take now, given the case state and their scopes."
        ),
    ]
    open_billing_ticket_url: AnyUrl | None = None
    recent_timeline: Annotated[list[TimelineEntry] | None, Field(max_length=5)] = None


class ActionRequest(
    RootModel[
        StartOutreachAction
        | LogOutcomeAction
        | PauseAction
        | ResumeAction
        | ExtendGraceAction
        | WaiveAction
        | AssignOwnerAction
        | WriteOffAction
    ]
):
    root: Annotated[
        StartOutreachAction
        | LogOutcomeAction
        | PauseAction
        | ResumeAction
        | ExtendGraceAction
        | WaiveAction
        | AssignOwnerAction
        | WriteOffAction,
        Field(discriminator="type"),
    ]


class RecommendationInput(BaseModel):
    suggestion: Suggestion
    reasons: Annotated[list[str], Field(min_length=1)]
    facts_as_of: AwareDatetime
    snapshot_hash: str
    policy_version: str
    model: str | None = None


class Fact(BaseModel):
    id: Annotated[str, Field(pattern="^fct_[0-9A-Z]{26}$")]
    customer_id: CustomerId
    fact_type: FactType
    schema_version: Annotated[int, Field(ge=1)]
    as_of: AwareDatetime
    value: Annotated[
        PaymentFactValue
        | SupportFactValue
        | UsageDailyFactValue
        | AccountFactValue
        | dict[str, Any],
        Field(description="Shape depends on `fact_type` and `schema_version`."),
    ]
    source: Source
    source_ref: Annotated[str, Field(description="The record's ID in the source")]
    batch_id: str | None = None


class IngestFact(BaseModel):
    customer_id: CustomerId | None = None
    match: Match | None = None
    fact_type: FactType
    schema_version: Annotated[int | None, Field(ge=1)] = 1
    as_of: AwareDatetime
    value: Value
    source: Source
    source_ref: str


class PolicyDecision(BaseModel):
    policy_version: str
    segment: Segment
    start_mode: RecoveryMode
    grace_days: int
    retry_schedule_days: list[int] | None = None
    access_stages: AccessStages | None = None
    owner_outreach: bool
    paused_for_billing_ticket: bool | None = None
    reasons: Annotated[
        list[str],
        Field(
            examples=[
                [
                    "Enterprise segment starts suspended",
                    "Amount $12,000.00 is above the high-value threshold",
                    "Owner Dana is alerted",
                ]
            ]
        ),
    ]


class WebhookEventData(BaseModel):
    """
    For `case.*` events, the case after the change plus what changed.
    """

    case: Case | None = None
    previous: Annotated[dict[str, Any] | None, Field(examples=[{"mode": "delegated"}])] = None
    action: Action | None = None
    unmatched_record: UnmatchedRecord | None = None


class WebhookEvent(BaseModel):
    id: WebhookEventId
    type: WebhookEventType
    created_at: AwareDatetime
    data: Annotated[
        WebhookEventData,
        Field(description="For `case.*` events, the case after the change plus what changed."),
    ]


class CaseStateWriteTimelineItem(BaseModel):
    type: Type
    summary: str
    data: dict[str, Any] | None = None


class CaseStateWrite(BaseModel):
    expected_version: Annotated[int, Field(ge=0)]
    state: CaseState
    mode: RecoveryMode | None = None
    suspension_reason: SuspensionReason | None = None
    access_stage: AccessStage
    resolution: Resolution | None = None
    owner_id: str | None = None
    next_step: NextStep | None = None
    attempt_count: Annotated[int | None, Field(ge=0)] = None
    amount_due: Annotated[int | None, Field(ge=0)] = None
    timeline: Annotated[
        list[CaseStateWriteTimelineItem],
        Field(description="Entries to append for this change.", min_length=1),
    ]


class CustomerSnapshot(BaseModel):
    customer: Customer
    as_of: AwareDatetime
    snapshot_hash: Annotated[
        str,
        Field(
            description="Hash of the customer, the facts, the derived flags, the staleness and the policy version, so a recommendation can cite exactly what it saw."
        ),
    ]
    policy_version: Annotated[
        str | None, Field(description="The policy version whose thresholds derived the flags.")
    ] = None
    facts: Annotated[list[Fact], Field(description="The newest fact of each type at `as_of`.")]
    account_owner: Annotated[
        CustomerSnapshotAccountOwner | None,
        Field(
            description="The customer's account owner, so the workflow can name them on the timeline."
        ),
    ] = None
    flags: list[DerivedFlag] | None = None
    staleness: Annotated[
        dict[FactType, FactStaleness] | None,
        Field(
            description="Per fact type with a staleness limit (set in days in the Case API's settings)."
        ),
    ] = None
    open_billing_ticket: bool | None = None
    late_payments_12m: Annotated[
        int | None, Field(description="Failed or late payments in the last 12 months.", ge=0)
    ] = None
    stale: Annotated[
        bool,
        Field(
            description="`true` if any fact the AI needs is older than its freshness window; the workflow then uses rules only."
        ),
    ]


class CustomerDetail(Customer):
    identities: list[Identity]
    latest_facts: Annotated[list[Fact], Field(description="The newest fact of each type.")]
    open_cases: list[Case]
