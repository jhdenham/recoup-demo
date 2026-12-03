"""The Case API against a real Temporal dev server and the stand-in workflow.

Checks the contract the recovery workflow relies on: signal-with-start and its start
input, event deduplication, no restart of a finished workflow, and the `apply_action`
Update (applied, rejected by the validator, applied once per Update ID).
"""

from typing import Any

from recoup_cases import seed_data as data
from recoup_cases.temporal import apply_action
from recoup_shared import api_models
from recoup_shared.workflow_contract import ApplyActionInput

from .conftest import Api
from .helpers import auth, event_body, key
from .temporal_support import TemporalHarness


def _event(api: Api, body: dict[str, Any]):  # type: ignore[no-untyped-def]
    return api.client.post("/v1/internal/events", json=body, headers=auth("gateway"))


def _act(api: Api, case_id: str, body: dict, headers: dict | None = None):  # type: ignore[no-untyped-def]
    return api.client.post(
        f"/v1/cases/{case_id}/actions", json=body, headers=auth("owner", **(headers or key()))
    )


PROMISE = {
    "type": "log_outcome",
    "outcome": "promise_to_pay",
    "promise_date": "2026-12-09",
    "reason": "Customer promised to pay on the 9th",
}


def test_event_starts_the_workflow_with_the_start_input(
    live_api: Api, temporal: TemporalHarness
) -> None:
    body = event_body()
    result = _event(live_api, body).json()
    status = temporal.status(result["workflow_id"])
    assert status["start"]["case_id"] == result["case_id"]
    assert status["start"]["customer_id"] == live_api.customer_id("northwind")
    assert status["start"]["policy_version"] == data.LIVE_POLICY_VERSION
    assert status["start"]["version"] == 1
    assert status["event_ids"] == [body["event_id"]]

    # A replay doesn't reach the workflow again; a new event does.
    _event(live_api, body)
    second = event_body(body["invoice_id"], type_="payment_failed")
    assert _event(live_api, second).status_code == 200
    assert temporal.status(result["workflow_id"])["event_ids"] == [
        body["event_id"],
        second["event_id"],
    ]


def test_finished_workflow_is_not_restarted(live_api: Api, temporal: TemporalHarness) -> None:
    body = event_body()
    result = _event(live_api, body).json()
    paid = event_body(body["invoice_id"], type_="payment_succeeded")
    assert _event(live_api, paid).status_code == 200  # the stand-in completes on payment

    temporal.run(temporal.client.get_workflow_handle(result["workflow_id"]).result())
    late = event_body(body["invoice_id"], type_="payment_failed")
    response = _event(live_api, late)
    assert response.status_code == 200
    timeline = live_api.get("admin", f"/v1/cases/{result['case_id']}/timeline?order=desc").json()
    assert timeline["data"][0]["data"]["delivered"] is False


def test_action_applied_rejected_and_replayed(live_api: Api, temporal: TemporalHarness) -> None:
    result = _event(live_api, event_body()).json()
    case_id, headers = result["case_id"], key()

    applied = _act(live_api, case_id, PROMISE, headers)
    assert applied.status_code == 200, applied.text
    assert applied.json()["result"]["next_step"]["type"] == "resume_collection"
    replay = _act(live_api, case_id, PROMISE, headers)
    assert replay.headers["idempotent-replayed"] == "true"
    assert temporal.status(result["workflow_id"])["applied"] == [applied.json()["id"]]

    too_far = {**PROMISE, "promise_date": "2031-01-01"}
    rejected = _act(live_api, case_id, too_far)
    assert rejected.status_code == 422
    problem = rejected.json()
    assert problem["code"] == "promise_date_beyond_limit"
    assert problem["detail"] == "The promise date is past the policy limit."
    assert problem["errors"][0]["field"] == "promise_date"
    assert temporal.status(result["workflow_id"])["applied"] == [applied.json()["id"]]


def test_same_update_id_applies_once_in_temporal(live_api: Api, temporal: TemporalHarness) -> None:
    result = _event(live_api, event_body()).json()
    payload = ApplyActionInput(
        action_id="act_00000000000000000000000001",
        action=api_models.ActionRequest.model_validate(PROMISE),
        actor=api_models.Actor(type="user", id="usr_owner_dana"),
    )
    for _ in range(2):
        temporal.run(apply_action(temporal.client, result["workflow_id"], payload, "upd-test-1"))
    assert temporal.status(result["workflow_id"])["applied"] == [payload.action_id]


def test_action_on_a_case_without_a_workflow_is_409(live_api: Api) -> None:
    response = _act(live_api, live_api.case_id("northwind"), PROMISE)  # seeded: no workflow
    assert response.status_code == 409
    assert response.json()["code"] == "workflow_not_running"
