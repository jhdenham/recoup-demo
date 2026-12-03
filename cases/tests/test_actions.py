"""`POST /v1/cases/{id}/actions` and the action reads (Temporal faked)."""

from typing import Any

import pytest

from recoup_cases.routes import actions as actions_routes
from recoup_cases.routes.actions import update_id_for
from recoup_cases.temporal import (
    ActionRejected,
    TemporalUnavailable,
    WorkflowNotRunning,
)

from .conftest import Api
from .helpers import auth, key

RESULT = {
    "mode": "suspended",
    "access_stage": "full",
    "next_step": {"type": "resume_collection", "at": "2026-12-09T00:00:00Z", "description": "x"},
}
PROMISE = {
    "type": "log_outcome",
    "outcome": "promise_to_pay",
    "promise_date": "2026-12-09",
    "reason": "Customer promised to pay on the 9th",
}


class FakeUpdate:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.payloads: list[Any] = []
        self.raises: Exception | None = None

    async def apply_action(self, client, workflow_id, payload, update_id):  # type: ignore[no-untyped-def]
        if self.raises:
            raise self.raises
        self.calls.append((payload.action.root.type, update_id))
        self.payloads.append(payload)
        return RESULT


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeUpdate:
    fake = FakeUpdate()
    monkeypatch.setattr(actions_routes, "apply_action", fake.apply_action)
    return fake


def _act(api: Api, case_id: str, body: dict, persona: str = "owner", headers=None):  # type: ignore[no-untyped-def]
    return api.client.post(
        f"/v1/cases/{case_id}/actions",
        json=body,
        headers=auth(persona, **(headers if headers is not None else key())),
    )


def _code(response) -> str:  # type: ignore[no-untyped-def]
    return response.json()["code"]


def test_applied_action_is_stored_recorded_and_audited(api: Api, fake: FakeUpdate) -> None:
    case_id = api.case_id("northwind")
    headers = key()
    response = _act(api, case_id, PROMISE, headers=headers)
    assert response.status_code == 200, response.text
    action = response.json()
    assert action["status"] == "applied" and action["type"] == "log_outcome"
    assert action["params"] == {"outcome": "promise_to_pay", "promise_date": "2026-12-09"}
    assert action["result"]["next_step"]["type"] == "resume_collection"
    assert action["actor"]["id"] == "usr_owner_dana"
    assert action["temporal_ref"] == update_id_for("usr_owner_dana", headers["Idempotency-Key"])
    assert fake.calls == [("log_outcome", action["temporal_ref"])]

    last = api.get("admin", f"/v1/cases/{case_id}/timeline?order=desc&limit=1").json()["data"][0]
    assert last["type"] == "action_recorded"
    assert last["summary"] == "Dana Ortiz logged an outcome: promise to pay by 2026-12-09"
    [audit] = api.get("admin", "/v1/audit-events?action=case.action").json()["data"]
    assert audit["action"] == "case.action.log_outcome" and audit["outcome"] == "success"
    assert audit["reason"] == PROMISE["reason"]

    assert api.get("owner", f"/v1/actions/{action['id']}").json() == action
    listed = api.get("owner", f"/v1/cases/{case_id}/actions").json()
    assert [a["id"] for a in listed["data"]] == [action["id"]]


def test_retry_with_the_same_key_applies_once(api: Api, fake: FakeUpdate) -> None:
    case_id, headers = api.case_id("northwind"), key()
    first = _act(api, case_id, PROMISE, headers=headers)
    retry = _act(api, case_id, PROMISE, headers=headers)
    assert retry.json() == first.json() and retry.headers["idempotent-replayed"] == "true"
    assert len(fake.calls) == 1


def test_validator_rejection_is_422_and_remembered(api: Api, fake: FakeUpdate) -> None:
    errors = [{"field": "promise_date", "code": "max_days_exceeded", "message": "At most 14 days."}]
    fake.raises = ActionRejected(
        "promise_date_beyond_limit", "The promise date is past the policy limit.", errors
    )
    case_id, headers = api.case_id("northwind"), key()
    response = _act(api, case_id, PROMISE, headers=headers)
    assert response.status_code == 422
    problem = response.json()
    assert problem["code"] == "promise_date_beyond_limit"
    assert problem["detail"] == "The promise date is past the policy limit."
    assert problem["errors"] == errors

    replay = _act(api, case_id, PROMISE, headers=headers)
    assert replay.status_code == 422 and replay.json() == problem
    assert replay.headers["idempotent-replayed"] == "true"
    [stored] = api.get("owner", f"/v1/cases/{case_id}/actions").json()["data"]
    assert stored["status"] == "rejected" and stored["result"] is None
    [audit] = api.get("admin", "/v1/audit-events?action=case.action").json()["data"]
    assert audit["outcome"] == "rejected"
    # A rejected action isn't on the timeline: nothing happened.
    last = api.get("admin", f"/v1/cases/{case_id}/timeline?order=desc&limit=1").json()["data"][0]
    assert last["type"] != "action_recorded"


def test_prechecks(api: Api, fake: FakeUpdate) -> None:
    northwind = api.case_id("northwind")
    no_date = {k: v for k, v in PROMISE.items() if k != "promise_date"}
    assert _code(_act(api, northwind, no_date)) == "validation_failed"
    assert _act(api, northwind, PROMISE, headers={}).status_code == 400
    # Northwind is suspended for owner outreach: pause isn't offered.
    pause = {"type": "pause", "pause_days": 3, "reason": "Customer asked for time"}
    assert _code(_act(api, northwind, pause)) == "action_not_allowed"
    # Resolved case.
    resolved = _act(api, api.case_id("juniper"), pause, persona="admin")
    assert resolved.status_code == 409 and "resolved" in resolved.json()["detail"]
    # write_off is planned.
    write_off = {"type": "write_off", "amount": 100, "reason": "Small balance"}
    assert _act(api, northwind, write_off, persona="admin").status_code == 501
    # Owner scoping and scopes.
    assert _act(api, api.case_id("halcyon"), PROMISE).status_code == 404
    assert _act(api, northwind, PROMISE, persona="finance").status_code == 403
    assert fake.calls == []


def test_assign_owner_checks_the_new_owner(api: Api, fake: FakeUpdate) -> None:
    northwind = api.case_id("northwind")
    for owner_id in ("usr_nobody", "usr_support_priya"):
        body = {"type": "assign_owner", "owner_id": owner_id, "reason": "Rebalancing"}
        response = _act(api, northwind, body, persona="admin")
        assert response.status_code == 422, response.text
        problem = response.json()
        assert problem["code"] == "unknown_owner"
        assert problem["errors"][0]["field"] == "owner_id"
    assert fake.calls == []

    body = {"type": "assign_owner", "owner_id": "usr_owner_marco", "reason": "Rebalancing"}
    response = _act(api, northwind, body, persona="admin")
    assert response.status_code == 200, response.text
    [payload] = fake.payloads
    assert payload.owner_name == "Marco Bianchi"
    last = api.get("admin", f"/v1/cases/{northwind}/timeline?order=desc&limit=1").json()["data"][0]
    assert last["summary"] == "Sam Rivera assigned the case to Marco Bianchi"


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (WorkflowNotRunning("gone"), 409, "workflow_not_running"),
        (TemporalUnavailable("down"), 503, "temporal_unavailable"),
    ],
)
def test_temporal_failures(
    api: Api, fake: FakeUpdate, error: Exception, status: int, code: str
) -> None:
    fake.raises = error
    case_id, headers = api.case_id("northwind"), key()
    response = _act(api, case_id, PROMISE, headers=headers)
    assert (response.status_code, _code(response)) == (status, code)
    assert api.get("owner", f"/v1/cases/{case_id}/actions").json()["data"] == []
    fake.raises = None  # not remembered: the same key can be retried
    assert _act(api, case_id, PROMISE, headers=headers).status_code == 200


def test_action_reads_are_owner_scoped(api: Api, fake: FakeUpdate) -> None:
    halcyon = api.case_id("halcyon")  # Marco's
    body: dict[str, Any] = {"type": "extend_grace", "extra_days": 5, "reason": "Asked nicely"}
    action = _act(api, halcyon, body, persona="admin").json()
    assert api.get("owner", f"/v1/actions/{action['id']}").status_code == 404
    assert api.get("owner", f"/v1/cases/{halcyon}/actions").status_code == 404
    assert api.get("admin", f"/v1/actions/act_{'0' * 26}").status_code == 404


def test_update_id_is_stable_per_key() -> None:
    assert update_id_for("usr_a", "k-12345678") == update_id_for("usr_a", "k-12345678")
    assert update_id_for("usr_a", "k-12345678") != update_id_for("usr_b", "k-12345678")
