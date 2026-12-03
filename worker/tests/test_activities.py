"""The activities against a fake Case API and Slack (`httpx.MockTransport`)."""

import json
from typing import Any

import httpx
import pytest
from temporalio.exceptions import ApplicationError

from recoup_shared.settings import Settings
from recoup_worker.activities import RecoveryActivities
from recoup_worker.case_api import CaseApi
from recoup_worker.payments import FakePaymentProvider

SLACK_URL = "https://hooks.slack.test/services/T000/B000/XXX"


class Recorder:
    def __init__(self, respond: Any = None) -> None:
        self.requests: list[httpx.Request] = []
        self.respond = respond or (lambda request: httpx.Response(200, json={"version": 2}))

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.respond(request)


def _activities(
    api: Recorder, slack: Recorder | None = None, slack_url: str = ""
) -> RecoveryActivities:
    settings = Settings(
        case_api_base_url="http://cases.test",
        slack_webhook_url=slack_url,
        demo_day_seconds=10,
        _env_file=None,  # type: ignore[call-arg]
    )
    client = CaseApi(
        httpx.AsyncClient(
            base_url=settings.case_api_base_url,
            headers={"Authorization": f"Bearer {settings.worker_api_token}"},
            transport=httpx.MockTransport(api),
        )
    )
    slack_client = httpx.AsyncClient(transport=httpx.MockTransport(slack or Recorder()))
    return RecoveryActivities(client, FakePaymentProvider(), settings, slack_client)


def _state_body() -> dict[str, Any]:
    return {
        "expected_version": 1,
        "state": "active",
        "mode": "suspended",
        "access_stage": "full",
        "next_step": None,
        "timeline": [{"type": "owner_alerted", "summary": "Dana Ortiz alerted by email"}],
    }


async def test_reads_pass_the_pinned_policy_version_and_worker_token() -> None:
    api = Recorder(lambda r: httpx.Response(200, json={"ok": True}))
    acts = _activities(api)
    await acts.get_snapshot("cus_1", "2026-11-28.1")
    await acts.evaluate_policy("cus_1", "2026-11-28.1", 1200000, "usd", "failed_payment")

    snapshot, evaluate = api.requests
    assert snapshot.method == "GET"
    assert snapshot.url.path == "/v1/internal/customers/cus_1/snapshot"
    assert snapshot.url.params["policy_version"] == "2026-11-28.1"
    assert evaluate.url.path == "/v1/policies/evaluate"
    assert json.loads(evaluate.content) == {
        "customer_id": "cus_1",
        "policy_version": "2026-11-28.1",
        "kind": "failed_payment",
        "amount_due": 1200000,
        "currency": "usd",
    }
    for request in api.requests:
        assert request.headers["Authorization"] == "Bearer dev-worker"


async def test_segment_policy_comes_with_the_demo_day_length() -> None:
    policy = {"segments": {"enterprise": {"owner_silence_days": 3}}}
    api = Recorder(lambda r: httpx.Response(200, json=policy))
    result = await _activities(api).get_segment_policy("2026-11-28.1", "enterprise")
    assert api.requests[0].url.path == "/v1/policies/2026-11-28.1"
    assert result == {"segment_policy": {"owner_silence_days": 3}, "day_seconds": 10}


async def test_write_state_sends_the_idempotency_key_and_only_set_fields() -> None:
    api = Recorder()
    result = await _activities(api).write_state("cas_1", "run-1:1", _state_body())
    assert result == {"version": 2}
    request = api.requests[0]
    assert request.method == "PUT"
    assert request.url.path == "/v1/internal/cases/cas_1/state"
    assert request.headers["Idempotency-Key"] == "run-1:1"
    sent = json.loads(request.content)
    assert sent["expected_version"] == 1
    assert sent["next_step"] is None  # explicitly cleared
    assert "resolution" not in sent  # not set, so the Case API leaves it alone


async def test_version_conflict_is_not_retried() -> None:
    conflict = {"type": "about:blank", "title": "Stale case version", "code": "version_conflict"}
    api = Recorder(lambda r: httpx.Response(409, json=conflict))
    with pytest.raises(ApplicationError) as error:
        await _activities(api).write_state("cas_1", "run-1:1", _state_body())
    assert error.value.non_retryable
    assert error.value.type == "version_conflict"


@pytest.mark.parametrize("status", [429, 500, 503])
async def test_transient_errors_are_retried(status: int) -> None:
    api = Recorder(lambda r: httpx.Response(status, json={"title": "Try again"}))
    with pytest.raises(RuntimeError):
        await _activities(api).get_snapshot("cus_1", "v1")


async def test_notify_owner_posts_to_slack_when_configured() -> None:
    slack = Recorder(lambda r: httpx.Response(200, text="ok"))
    channels = await _activities(Recorder(), slack, SLACK_URL).notify_owner("cas_1", "Hello")
    assert channels == ["email", "Slack"]
    assert str(slack.requests[0].url) == SLACK_URL
    assert json.loads(slack.requests[0].content) == {"text": "Hello"}


async def test_notify_owner_without_slack_is_email_only() -> None:
    slack = Recorder()
    channels = await _activities(Recorder(), slack).notify_owner("cas_1", "Hello")
    assert channels == ["email"]
    assert slack.requests == []


async def test_slack_failure_is_not_fatal() -> None:
    slack = Recorder(lambda r: httpx.Response(500))
    channels = await _activities(Recorder(), slack, SLACK_URL).notify_owner("cas_1", "Hello")
    assert channels == ["email"]


async def test_fake_payment_provider_declines() -> None:
    result = await _activities(Recorder()).charge("in_1", 1000, "usd")
    assert result == {"status": "declined", "decline_code": "requires_payment_method"}
    assert await FakePaymentProvider().get_invoice_status("in_1") == "open"


def _recommendation() -> dict[str, Any]:
    return {
        "suggestion": {"grace_days": 0, "route_to": "account_owner"},
        "reasons": ["No model is configured, so this uses rules only."],
        "facts_as_of": "2026-12-02T23:00:00Z",
        "snapshot_hash": "sha256:abc",
        "policy_version": "2026-11-28.1",
        "model": "rules",
    }


async def test_store_recommendation_posts_with_the_idempotency_key() -> None:
    api = Recorder(lambda r: httpx.Response(201, json={"id": "rec_1"}))
    out = await _activities(api).store_recommendation(
        "cas_1", "run-1:rec:sha256:abc", _recommendation()
    )
    assert out == {"id": "rec_1"}
    [request] = api.requests
    assert (request.method, request.url.path) == (
        "POST",
        "/v1/internal/cases/cas_1/recommendations",
    )
    assert request.headers["Idempotency-Key"] == "run-1:rec:sha256:abc"
    assert request.headers["Authorization"] == "Bearer dev-worker"
    assert json.loads(request.content)["snapshot_hash"] == "sha256:abc"


async def test_assess_case_uses_rules_without_a_configured_model() -> None:
    now = "2026-12-03T12:00:00Z"
    snapshot = {
        "customer": {
            "id": "cus_01JDEMO0000000000000000000",
            "display_name": "Fernway Studio",
            "segment": "self_serve",
            "status": "active",
            "created_at": now,
            "updated_at": now,
        },
        "as_of": now,
        "snapshot_hash": "sha256:abc",
        "policy_version": "2026-11-28.1",
        "facts": [],
        "flags": [],
        "staleness": {},
        "stale": False,
    }
    terms = {
        "start_mode": "delegated",
        "grace_days": 7,
        "access_stages": [],
        "owner_outreach": False,
        "max_promise_days": 7,
    }
    out = await _activities(Recorder()).assess_case("cas_1", snapshot, terms)
    assert out["model"] == "rules"
    assert out["reasons"][0] == "No model is configured, so this uses rules only."
    assert out["suggestion"]["grace_days"] == 7


async def test_llm_call_records_post_to_the_case_api() -> None:
    from recoup_shared.api_models import LlmCallInput
    from recoup_worker.llm_recording import CaseApiLlmRecorder

    api = Recorder(lambda r: httpx.Response(201, json={"id": "llm_1"}))
    activities = _activities(api)
    call = LlmCallInput.model_validate(
        {
            "purpose": "case_assessment",
            "provider": "openai",
            "model": "gpt-6-luna",
            "outcome": "timeout",
            "started_at": "2026-12-03T15:00:00Z",
            "latency_ms": 20000,
        }
    )
    await CaseApiLlmRecorder(activities._api).record(call)
    [request] = api.requests
    assert (request.method, request.url.path) == ("POST", "/v1/internal/llm-calls")
    assert request.headers["Idempotency-Key"].startswith("llm-")
    assert json.loads(request.content)["outcome"] == "timeout"
