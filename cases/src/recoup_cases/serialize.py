"""Rows from the case store as contract models (`recoup_shared.api_models`)."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from recoup_shared import api_models

from .db import TENANT_ID
from .models import (
    Action,
    Case,
    CaseTimelineEntry,
    Customer,
    CustomerFact,
    CustomerIdentity,
    IngestBatch,
    PolicyVersion,
    Recommendation,
    UnmatchedRecord,
)


def customer_ref(c: Customer) -> api_models.CustomerRef:
    return api_models.CustomerRef.model_validate(
        {"id": c.id, "display_name": c.display_name, "segment": c.segment, "status": c.status}
    )


def open_case_count(session: Session, customer_id: str) -> int:
    return (
        session.scalar(
            select(func.count())
            .select_from(Case)
            .where(
                Case.tenant_id == TENANT_ID,
                Case.customer_id == customer_id,
                Case.state != "resolved",
            )
        )
        or 0
    )


def customer_model(c: Customer, open_cases: int | None = None) -> api_models.Customer:
    return api_models.Customer.model_validate(
        {
            "id": c.id,
            "display_name": c.display_name,
            "segment": c.segment,
            "account_owner_id": c.account_owner_id,
            "status": c.status,
            "merged_into_id": c.merged_into_id,
            "open_case_count": open_cases,
            "created_at": c.created_at,
            "updated_at": c.updated_at,
        }
    )


def case_dict(case: Case, customer: Customer) -> dict:
    """The contract's `Case` fields as a dict (CaseDetail adds to it)."""
    return {
        "id": case.id,
        "kind": case.kind,
        "customer": customer_ref(customer),
        "provider": case.provider,
        "invoice_id": case.invoice_id,
        "amount_due": case.amount_due,
        "currency": case.currency,
        "state": case.state,
        "mode": case.mode,
        "suspension_reason": case.suspension_reason,
        "access_stage": case.access_stage,
        "resolution": case.resolution,
        "owner_id": case.owner_id,
        "next_step": case.next_step,
        "attempt_count": case.attempt_count,
        "flags": case.flags or [],
        "policy_version": case.policy_version,
        "holdout": case.holdout,
        "workflow_id": case.workflow_id,
        "version": case.version,
        "created_at": case.created_at,
        "updated_at": case.updated_at,
        "resolved_at": case.resolved_at,
    }


def case_model(case: Case, customer: Customer) -> api_models.Case:
    return api_models.Case.model_validate(case_dict(case, customer))


def timeline_entry(row: CaseTimelineEntry) -> api_models.TimelineEntry:
    return api_models.TimelineEntry.model_validate(
        {
            "id": row.id,
            "case_id": row.case_id,
            "at": row.at,
            "type": row.type,
            "summary": row.summary,
            "actor": row.actor,
            "data": row.data,
        }
    )


def identity_model(row: CustomerIdentity) -> api_models.Identity:
    return api_models.Identity.model_validate(
        {
            "id": row.id,
            "customer_id": row.customer_id,
            "source": row.source,
            "id_type": row.id_type,
            "external_id": row.external_id,
            "linked_by": row.linked_by,
            "batch_id": row.batch_id,
        }
    )


def fact_model(row: CustomerFact) -> api_models.Fact:
    return api_models.Fact.model_validate(
        {
            "id": row.id,
            "customer_id": row.customer_id,
            "fact_type": row.fact_type,
            "schema_version": row.schema_version,
            "as_of": row.as_of,
            "value": row.value,
            "source": row.source,
            "source_ref": row.source_ref,
            "batch_id": row.batch_id,
        }
    )


def batch_model(row: IngestBatch) -> api_models.Batch:
    return api_models.Batch.model_validate(
        {
            "id": row.id,
            "kind": row.kind,
            "status": row.status,
            "dry_run": row.dry_run,
            "filename": row.filename,
            "rows_in": row.rows_in,
            "rows_matched": row.rows_matched,
            "rows_unmatched": row.rows_unmatched,
            "rows_errored": row.rows_errored,
            "match_rate": row.match_rate,
            "errors": (row.errors or [])[:100],
            "workflow_id": row.workflow_id,
            "created_by": row.created_by,
            "created_at": row.created_at,
            "committed_at": row.committed_at,
        }
    )


def unmatched_model(row: UnmatchedRecord) -> api_models.UnmatchedRecord:
    return api_models.UnmatchedRecord.model_validate(
        {
            "id": row.id,
            "source": row.source,
            "record_kind": row.record_kind,
            "candidate_keys": {k: str(v) for k, v in (row.candidate_keys or {}).items()},
            "summary": row.summary,
            "case_id": row.case_id,
            "status": row.status,
            "linked_customer_id": row.linked_customer_id,
            "resolved_by": row.resolved_by,
            "batch_id": row.batch_id,
            "created_at": row.created_at,
            "resolved_at": row.resolved_at,
        }
    )


def _policy_summary_dict(row: PolicyVersion) -> dict:
    return {
        "version": row.version,
        "status": row.status,
        "notes": row.notes,
        "created_by": row.created_by,
        "created_at": row.created_at,
        "published_at": row.published_at,
    }


def policy_summary(row: PolicyVersion) -> api_models.PolicySummary:
    return api_models.PolicySummary.model_validate(_policy_summary_dict(row))


def policy_model(row: PolicyVersion) -> api_models.Policy:
    return api_models.Policy.model_validate(
        {
            **_policy_summary_dict(row),
            "default_segment": row.default_segment,
            "segments": row.segments,
        }
    )


def action_model(row: Action) -> api_models.Action:
    return api_models.Action.model_validate(
        {
            "id": row.id,
            "case_id": row.case_id,
            "type": row.type,
            "params": row.params or {},
            "reason": row.reason,
            "status": row.status,
            "result": row.result,
            "actor": row.actor,
            "temporal_ref": row.temporal_ref,
            "created_at": row.created_at,
        }
    )


def recommendation_model(row: Recommendation) -> api_models.Recommendation:
    return api_models.Recommendation.model_validate(
        {
            "id": row.id,
            "case_id": row.case_id,
            "suggestion": row.suggestion,
            "reasons": row.reasons or [],
            "facts_as_of": row.facts_as_of,
            "snapshot_hash": row.snapshot_hash,
            "policy_version": row.policy_version,
            "model": row.generated_by,
            "within_policy_limits": row.within_policy_limits,
            "decision": row.decision,
            "decided_by": row.decided_by,
            "decided_at": row.decided_at,
            "created_at": row.created_at,
        }
    )
