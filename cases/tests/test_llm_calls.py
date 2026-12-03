"""`POST /v1/internal/llm-calls`: one row per model call, for cost and latency reporting."""

from typing import Any

from sqlalchemy import select

from recoup_cases.models import LlmCall

from .conftest import Api
from .helpers import auth, key


def _call(**overrides: Any) -> dict[str, Any]:
    return {
        "purpose": "case_assessment",
        "provider": "openai",
        "model": "gpt-6-luna",
        "subject_ref": "sha256:abc",
        "outcome": "ok",
        "started_at": "2026-12-03T15:00:00Z",
        "latency_ms": 1840,
        "input_tokens": 2100,
        "output_tokens": 310,
        "provider_request_id": "resp_123",
        "input_price_micros_per_mtok": 2_000_000,
        "output_price_micros_per_mtok": 8_000_000,
        "cost_micros": 6680,
        "currency": "usd",
        **overrides,
    }


def _post(api: Api, body: dict[str, Any], persona: str = "worker", headers=None):  # type: ignore[no-untyped-def]
    return api.client.post(
        "/v1/internal/llm-calls", json=body, headers=auth(persona, **(headers or key()))
    )


def test_records_a_call_for_reporting(api: Api) -> None:
    case_id = api.case_id("northwind")
    response = _post(api, _call(case_id=case_id))
    assert response.status_code == 201, response.text
    out = response.json()
    assert out["id"].startswith("llm_")
    assert (out["case_id"], out["cost_micros"]) == (case_id, 6680)

    with api.session() as s:
        row = s.scalars(select(LlmCall).where(LlmCall.id == out["id"])).one()
    assert (row.purpose, row.model, row.outcome, row.latency_ms) == (
        "case_assessment",
        "gpt-6-luna",
        "ok",
        1840,
    )
    assert (row.input_tokens, row.output_tokens, row.provider_request_id) == (2100, 310, "resp_123")


def test_records_failures_without_a_case_or_tokens(api: Api) -> None:
    body = _call(
        outcome="timeout",
        error="APITimeoutError: Request timed out.",
        input_tokens=None,
        output_tokens=None,
        cost_micros=None,
        provider_request_id=None,
    )
    response = _post(api, body)
    assert response.status_code == 201, response.text
    assert response.json()["case_id"] is None
    assert response.json()["outcome"] == "timeout"


def test_replays_with_the_same_key_and_checks_inputs(api: Api) -> None:
    headers = key()
    first = _post(api, _call(), headers=headers)
    again = _post(api, _call(), headers=headers)
    assert again.json()["id"] == first.json()["id"]

    assert _post(api, _call(outcome="exploded")).status_code in (400, 422)
    assert _post(api, _call(case_id="cas_01JDEMO0000000000000000000")).status_code == 404
    assert _post(api, _call(), persona="admin").status_code == 403
