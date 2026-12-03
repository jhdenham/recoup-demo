"""The recovery workflow's activities: every side effect the workflow has.

Reads and writes go through the Case API (`CaseApi`); the worker never touches the
database. Entitlements and email are simulated (logged, and recorded on the timeline by
the workflow's next state write). Slack is real if `SLACK_WEBHOOK_URL` is set.
"""

import logging
from dataclasses import asdict
from typing import Any

import httpx
from temporalio import activity

from recoup_shared.api_models import (
    CaseStateWrite,
    CustomerSnapshot,
    RecommendationInput,
    SegmentPolicy,
)
from recoup_shared.settings import Settings

from .assessment import Assessor, assessor_for
from .case_api import CaseApi
from .llm import MeteredAdapter, adapter_from_settings, prices_from_settings
from .llm_recording import CaseApiLlmRecorder
from .payments import PaymentProvider

log = logging.getLogger(__name__)


class RecoveryActivities:
    def __init__(
        self,
        api: CaseApi,
        payments: PaymentProvider,
        settings: Settings,
        slack: httpx.AsyncClient | None = None,
        assessor: Assessor | None = None,
    ) -> None:
        self._api = api
        self._payments = payments
        self._settings = settings
        self._slack = slack or httpx.AsyncClient(timeout=httpx.Timeout(5.0))
        # Rules only unless an LLM provider and key are configured (`recoup_worker.llm`).
        # Every model call is metered into the Case API's `llm_calls`.
        if assessor is None:
            adapter = adapter_from_settings(settings)
            if adapter is not None:
                adapter = MeteredAdapter(
                    adapter, CaseApiLlmRecorder(api), prices_from_settings(settings)
                )
            assessor = assessor_for(adapter)
        self._assessor = assessor

    @activity.defn(name="get_snapshot")
    async def get_snapshot(self, customer_id: str, policy_version: str) -> dict[str, Any]:
        """The customer snapshot, with derived flags computed under the case's pinned policy."""
        return await self._api.request(
            "GET",
            f"/v1/internal/customers/{customer_id}/snapshot",
            params={"policy_version": policy_version},
        )

    @activity.defn(name="evaluate_policy")
    async def evaluate_policy(
        self, customer_id: str, policy_version: str, amount_due: int, currency: str, kind: str
    ) -> dict[str, Any]:
        """The starting decision (`PolicyDecision`) under the case's pinned policy."""
        return await self._api.request(
            "POST",
            "/v1/policies/evaluate",
            json={
                "customer_id": customer_id,
                "policy_version": policy_version,
                "kind": kind,
                "amount_due": amount_due,
                "currency": currency,
            },
        )

    @activity.defn(name="get_segment_policy")
    async def get_segment_policy(self, policy_version: str, segment: str) -> dict[str, Any]:
        """The pinned policy's terms for the segment, plus the length of a policy day.

        `day_seconds` is read here, not in the workflow, so a change to `DEMO_DAY_SECONDS`
        never changes a running workflow's replay.
        """
        policy = await self._api.request("GET", f"/v1/policies/{policy_version}")
        return {
            "segment_policy": policy["segments"][segment],
            "day_seconds": self._settings.demo_day_seconds,
        }

    @activity.defn(name="write_state")
    async def write_state(
        self, case_id: str, idempotency_key: str, body: dict[str, Any]
    ) -> dict[str, Any]:
        """Write the workflow's state to the case. Returns the case as written.

        The key is deterministic per workflow run and case version, so a retry after a
        lost response replays the first write instead of failing the version check.
        """
        write = CaseStateWrite.model_validate(body)
        return await self._api.request(
            "PUT",
            f"/v1/internal/cases/{case_id}/state",
            json=write.model_dump(mode="json", exclude_unset=True),
            headers={"Idempotency-Key": idempotency_key},
        )

    @activity.defn(name="notify_owner")
    async def notify_owner(self, case_id: str, text: str) -> list[str]:
        """Alert the account owner. Email is simulated; Slack is posted if configured.

        Returns the channels used. A Slack failure is logged, not retried: the alert
        still goes out by (simulated) email, and a retry could post twice.
        """
        log.info("Owner alert for %s by email (simulated): %s", case_id, text)
        channels = ["email"]
        url = self._settings.slack_webhook_url
        if url:
            try:
                response = await self._slack.post(url, json={"text": text})
                response.raise_for_status()
                channels.append("Slack")
            except httpx.HTTPError as exc:
                log.warning("Slack alert for %s failed: %s", case_id, exc)
        return channels

    @activity.defn(name="set_access")
    async def set_access(self, case_id: str, stage: str) -> None:
        """Fake entitlements: log the change. The workflow records it on the timeline.

        This is where an access decision leaves the workflow, but nothing tells the
        product yet. How the product hears about it would be chosen per product by
        configuration settings that don't exist yet:

        - direct: call the product's entitlements API from here, under this activity's
          retries (assumption A5);
        - polling: do nothing here; the product reads `access_stage` from the Case API;
        - webhooks: emit a signed `case.access_changed` to subscribed URLs (stubbed in
          the contract);
        - event stream: publish the same event to a stream (not in the contract yet).

        See "Nothing tells the product about decisions yet" in
        docs/assumptions-and-next-steps.md.
        """
        log.info("Entitlements for case %s set to %s (simulated)", case_id, stage)

    @activity.defn(name="charge")
    async def charge(self, invoice_id: str, amount: int, currency: str) -> dict[str, Any]:
        """A managed-mode charge attempt through the payment provider."""
        return asdict(await self._payments.charge(invoice_id, amount, currency))

    @activity.defn(name="assess_case")
    async def assess_case(
        self, case_id: str, snapshot: dict[str, Any], segment_policy: dict[str, Any]
    ) -> dict[str, Any]:
        """An advisory recommendation (`RecommendationInput`) from the snapshot the workflow
        just read. Model problems fall back to rules here; this doesn't raise for them.

        Storing is a separate activity, so a retried store sends this same answer instead
        of asking the model again.
        """
        recommendation = await self._assessor.assess(
            CustomerSnapshot.model_validate(snapshot),
            SegmentPolicy.model_validate(segment_policy),
            case_id,
        )
        log.info("Assessed case %s with %s", case_id, recommendation.model)
        return recommendation.model_dump(mode="json", exclude_none=True)

    @activity.defn(name="store_recommendation")
    async def store_recommendation(
        self, case_id: str, idempotency_key: str, body: dict[str, Any]
    ) -> dict[str, Any]:
        """Store the recommendation on the case. The key is deterministic per workflow run
        and snapshot hash, so a retry replays the first response."""
        recommendation = RecommendationInput.model_validate(body)
        return await self._api.request(
            "POST",
            f"/v1/internal/cases/{case_id}/recommendations",
            json=recommendation.model_dump(mode="json", exclude_none=True),
            headers={"Idempotency-Key": idempotency_key},
        )

    def all(self) -> list[Any]:
        return [
            self.get_snapshot,
            self.evaluate_policy,
            self.get_segment_policy,
            self.write_state,
            self.notify_owner,
            self.set_access,
            self.charge,
            self.assess_case,
            self.store_recommendation,
        ]
