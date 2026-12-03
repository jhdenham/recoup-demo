"""Tables for the case and customer store.

Field names follow the `openapi.yaml` schemas. Enum-like columns are plain strings,
validated by the generated contract models (`recoup_shared.api_models`) at the API
edge. Money is integer minor units plus a lowercase ISO 4217 currency. IDs are typed
prefixes plus a UUIDv7 (see `ids.py`). Every table has `tenant_id`.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .db import TENANT_ID, Base

ID = String(40)
Json = JSONB


def _tenant() -> Mapped[str]:
    return mapped_column(String(40), nullable=False, default=TENANT_ID, index=True)


def _created() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class User(Base):
    """People and services that call the API. `persona` is the `dev-<persona>` token key."""

    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("tenant_id", "persona"),)

    id: Mapped[str] = mapped_column(ID, primary_key=True)  # usr_owner_dana, svc_worker, ...
    tenant_id: Mapped[str] = _tenant()
    persona: Mapped[str | None] = mapped_column(String(40))  # null: no dev token
    display_name: Mapped[str] = mapped_column(String(200))
    # How a roster names an account owner (`account_owner_email`); matched case-insensitively.
    email: Mapped[str | None] = mapped_column(String(320))
    role: Mapped[str] = mapped_column(String(40))
    scopes: Mapped[list[str]] = mapped_column(Json, default=list)
    owner_scoped: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = _created()


class Customer(Base):
    __tablename__ = "customers"

    id: Mapped[str] = mapped_column(ID, primary_key=True)  # cus_
    tenant_id: Mapped[str] = _tenant()
    display_name: Mapped[str] = mapped_column(String(200))
    segment: Mapped[str] = mapped_column(String(20))
    account_owner_id: Mapped[str | None] = mapped_column(ID)
    status: Mapped[str] = mapped_column(String(20), default="active")
    merged_into_id: Mapped[str | None] = mapped_column(ForeignKey("customers.id"))
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _created()


class CustomerIdentity(Base):
    """An external ID that resolves to a customer (Stripe customer, CRM account, ...)."""

    __tablename__ = "customer_identities"
    __table_args__ = (UniqueConstraint("tenant_id", "source", "id_type", "external_id"),)

    id: Mapped[str] = mapped_column(ID, primary_key=True)  # idn_
    tenant_id: Mapped[str] = _tenant()
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    source: Mapped[str] = mapped_column(String(20))
    id_type: Mapped[str] = mapped_column(String(20))
    external_id: Mapped[str] = mapped_column(String(200))
    linked_by: Mapped[str] = mapped_column(String(20))
    batch_id: Mapped[str | None] = mapped_column(ID)
    created_at: Mapped[datetime] = _created()


class CustomerFact(Base):
    """A dated fact about a customer. Append-only: never updated, deduplicated per source."""

    __tablename__ = "customer_facts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "source", "source_ref"),
        Index("ix_customer_facts_latest", "customer_id", "fact_type", "as_of"),
    )

    id: Mapped[str] = mapped_column(ID, primary_key=True)  # fct_
    tenant_id: Mapped[str] = _tenant()
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"))
    fact_type: Mapped[str] = mapped_column(String(20))
    schema_version: Mapped[int] = mapped_column(Integer, default=1)
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    value: Mapped[dict[str, Any]] = mapped_column(Json)
    source: Mapped[str] = mapped_column(String(20))
    source_ref: Mapped[str] = mapped_column(String(200))
    batch_id: Mapped[str | None] = mapped_column(ID)
    recorded_at: Mapped[datetime] = _created()


class Case(Base):
    __tablename__ = "cases"
    __table_args__ = (
        UniqueConstraint("tenant_id", "provider", "invoice_id"),
        UniqueConstraint("tenant_id", "workflow_id"),
        Index("ix_cases_state_created", "tenant_id", "state", "created_at"),
    )

    id: Mapped[str] = mapped_column(ID, primary_key=True)  # cas_
    tenant_id: Mapped[str] = _tenant()
    kind: Mapped[str] = mapped_column(String(30))
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    provider: Mapped[str] = mapped_column(String(20))
    invoice_id: Mapped[str] = mapped_column(String(200))
    amount_due: Mapped[int] = mapped_column(BigInteger)  # minor units
    currency: Mapped[str] = mapped_column(String(3))
    state: Mapped[str] = mapped_column(String(20))
    mode: Mapped[str | None] = mapped_column(String(20))
    suspension_reason: Mapped[str | None] = mapped_column(String(30))
    access_stage: Mapped[str] = mapped_column(String(20), default="full")
    resolution: Mapped[str | None] = mapped_column(String(30))
    owner_id: Mapped[str | None] = mapped_column(ID, index=True)
    next_step: Mapped[dict[str, Any] | None] = mapped_column(Json)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    flags: Mapped[list[str]] = mapped_column(Json, default=list)
    policy_version: Mapped[str] = mapped_column(String(40))  # pinned for the case's life
    holdout: Mapped[bool] = mapped_column(Boolean, default=False)
    workflow_id: Mapped[str] = mapped_column(String(300))
    # Optimistic concurrency: writers send expected_version and bump it on success.
    version: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _created()
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CaseTimelineEntry(Base):
    __tablename__ = "case_timeline"
    __table_args__ = (Index("ix_case_timeline_case_at", "case_id", "at"),)

    id: Mapped[str] = mapped_column(ID, primary_key=True)  # tle_
    tenant_id: Mapped[str] = _tenant()
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.id"))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    type: Mapped[str] = mapped_column(String(40))
    summary: Mapped[str] = mapped_column(Text)
    actor: Mapped[dict[str, Any]] = mapped_column(Json)
    data: Mapped[dict[str, Any] | None] = mapped_column(Json)


class Action(Base):
    __tablename__ = "actions"

    id: Mapped[str] = mapped_column(ID, primary_key=True)  # act_
    tenant_id: Mapped[str] = _tenant()
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.id"), index=True)
    type: Mapped[str] = mapped_column(String(30))
    params: Mapped[dict[str, Any]] = mapped_column(Json, default=dict)
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20))
    result: Mapped[dict[str, Any] | None] = mapped_column(Json)
    actor: Mapped[dict[str, Any]] = mapped_column(Json)
    temporal_ref: Mapped[str | None] = mapped_column(String(200))
    idempotency_key: Mapped[str | None] = mapped_column(String(200))  # the request that created it
    created_at: Mapped[datetime] = _created()


class IdempotencyKey(Base):
    """A stored response for an `Idempotency-Key`, kept 24 hours per tenant and client."""

    __tablename__ = "idempotency_keys"

    tenant_id: Mapped[str] = mapped_column(String(40), primary_key=True, default=TENANT_ID)
    client_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    method: Mapped[str] = mapped_column(String(10))
    path: Mapped[str] = mapped_column(String(500))
    request_hash: Mapped[str] = mapped_column(String(100))
    response_status: Mapped[int | None] = mapped_column(Integer)
    response_body: Mapped[Any | None] = mapped_column(Json)
    created_at: Mapped[datetime] = _created()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class IngestBatch(Base):
    __tablename__ = "ingest_batches"

    id: Mapped[str] = mapped_column(ID, primary_key=True)  # bat_
    tenant_id: Mapped[str] = _tenant()
    kind: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20))
    dry_run: Mapped[bool] = mapped_column(Boolean, default=False)
    filename: Mapped[str | None] = mapped_column(String(300))
    rows_in: Mapped[int] = mapped_column(Integer, default=0)
    rows_matched: Mapped[int] = mapped_column(Integer, default=0)
    rows_unmatched: Mapped[int] = mapped_column(Integer, default=0)
    rows_errored: Mapped[int] = mapped_column(Integer, default=0)
    match_rate: Mapped[float | None]
    errors: Mapped[list[dict[str, Any]]] = mapped_column(Json, default=list)
    # Parsed rows held between dry run and commit.
    payload: Mapped[Any | None] = mapped_column(Json)
    workflow_id: Mapped[str | None] = mapped_column(String(300))
    created_by: Mapped[dict[str, Any] | None] = mapped_column(Json)
    idempotency_key: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = _created()
    committed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class UnmatchedRecord(Base):
    __tablename__ = "unmatched_records"
    __table_args__ = (Index("ix_unmatched_status", "tenant_id", "status", "created_at"),)

    id: Mapped[str] = mapped_column(ID, primary_key=True)  # unm_
    tenant_id: Mapped[str] = _tenant()
    source: Mapped[str] = mapped_column(String(20))
    record_kind: Mapped[str | None] = mapped_column(String(20))
    candidate_keys: Mapped[dict[str, Any]] = mapped_column(Json, default=dict)
    summary: Mapped[str | None] = mapped_column(Text)
    # The original record, so linking can replay it.
    payload: Mapped[Any | None] = mapped_column(Json)
    case_id: Mapped[str | None] = mapped_column(ForeignKey("cases.id"))
    status: Mapped[str] = mapped_column(String(20), default="open")
    linked_customer_id: Mapped[str | None] = mapped_column(ForeignKey("customers.id"))
    resolved_by: Mapped[str | None] = mapped_column(ID)
    batch_id: Mapped[str | None] = mapped_column(ID)
    created_at: Mapped[datetime] = _created()
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MappingRule(Base):
    """Which field of a source record holds which identity, e.g. Stripe metadata → CRM account."""

    __tablename__ = "mapping_rules"
    __table_args__ = (UniqueConstraint("tenant_id", "source", "field_path"),)

    id: Mapped[str] = mapped_column(ID, primary_key=True)  # mpr_
    tenant_id: Mapped[str] = _tenant()
    source: Mapped[str] = mapped_column(String(20))
    field_path: Mapped[str] = mapped_column(String(200))
    id_type: Mapped[str] = mapped_column(String(20))
    priority: Mapped[int] = mapped_column(Integer)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = _created()


class Recommendation(Base):
    """Advisory output of the assessment, tied to the snapshot it was made from."""

    __tablename__ = "recommendations"

    id: Mapped[str] = mapped_column(ID, primary_key=True)  # rec_
    tenant_id: Mapped[str] = _tenant()
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.id"), index=True)
    snapshot_hash: Mapped[str] = mapped_column(String(100))
    facts_as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    generated_by: Mapped[str] = mapped_column(String(100))  # "rules" or a model name
    suggestion: Mapped[dict[str, Any]] = mapped_column(Json)
    reasons: Mapped[list[str]] = mapped_column(Json, default=list)
    policy_version: Mapped[str] = mapped_column(String(40))
    within_policy_limits: Mapped[bool] = mapped_column(Boolean, default=True)
    decision: Mapped[str | None] = mapped_column(String(20))
    decided_by: Mapped[str | None] = mapped_column(ID)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()


class LlmCall(Base):
    """One model call (any purpose), failures included, for cost and latency reporting.

    Written by the worker through `POST /v1/internal/llm-calls`. Holds no prompt or answer.
    Cost is captured at call time (prices in millionths of the currency per million tokens),
    and tokens are kept so it can be recomputed.
    """

    __tablename__ = "llm_calls"
    __table_args__ = (
        Index("ix_llm_calls_started", "tenant_id", "started_at"),
        Index("ix_llm_calls_purpose_model", "tenant_id", "purpose", "model"),
    )

    id: Mapped[str] = mapped_column(ID, primary_key=True)  # llm_
    tenant_id: Mapped[str] = _tenant()
    purpose: Mapped[str] = mapped_column(String(60))
    provider: Mapped[str] = mapped_column(String(40))
    model: Mapped[str] = mapped_column(String(100))
    case_id: Mapped[str | None] = mapped_column(ForeignKey("cases.id"), index=True)
    subject_ref: Mapped[str | None] = mapped_column(String(200))
    outcome: Mapped[str] = mapped_column(String(20))
    error: Mapped[str | None] = mapped_column(String(500))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    latency_ms: Mapped[int] = mapped_column(Integer)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    provider_request_id: Mapped[str | None] = mapped_column(String(200))
    input_price_micros_per_mtok: Mapped[int | None] = mapped_column(BigInteger)
    output_price_micros_per_mtok: Mapped[int | None] = mapped_column(BigInteger)
    cost_micros: Mapped[int | None] = mapped_column(BigInteger)
    currency: Mapped[str | None] = mapped_column(String(3))
    created_at: Mapped[datetime] = _created()


class PolicyVersion(Base):
    """A version of the recovery policy. Policies are rows, changed through the API."""

    __tablename__ = "policy_versions"
    __table_args__ = (
        # At most one live version per tenant.
        Index(
            "uq_policy_versions_live",
            "tenant_id",
            unique=True,
            postgresql_where=text("status = 'live'"),
        ),
    )

    tenant_id: Mapped[str] = mapped_column(String(40), primary_key=True, default=TENANT_ID)
    version: Mapped[str] = mapped_column(String(40), primary_key=True)
    status: Mapped[str] = mapped_column(String(20))  # draft | live | retired (contract enum)
    notes: Mapped[str | None] = mapped_column(Text)
    default_segment: Mapped[str] = mapped_column(String(20))
    segments: Mapped[dict[str, Any]] = mapped_column(Json)  # Segment -> SegmentPolicy
    based_on: Mapped[str | None] = mapped_column(String(40))
    created_by: Mapped[str | None] = mapped_column(ID)
    created_at: Mapped[datetime] = _created()
    published_by: Mapped[str | None] = mapped_column(ID)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        Index("ix_audit_events_at", "tenant_id", "at"),
        Index("ix_audit_events_target", "target_type", "target_id"),
    )

    id: Mapped[str] = mapped_column(ID, primary_key=True)  # aud_
    tenant_id: Mapped[str] = _tenant()
    at: Mapped[datetime] = _created()
    actor: Mapped[dict[str, Any]] = mapped_column(Json)
    client_id: Mapped[str | None] = mapped_column(String(100))
    action: Mapped[str] = mapped_column(String(100))
    target_type: Mapped[str] = mapped_column(String(30))
    target_id: Mapped[str] = mapped_column(String(200))
    reason: Mapped[str | None] = mapped_column(Text)
    outcome: Mapped[str | None] = mapped_column(String(20))
    request_id: Mapped[str] = mapped_column(String(40))
    before: Mapped[Any | None] = mapped_column(Json)
    after: Mapped[Any | None] = mapped_column(Json)
