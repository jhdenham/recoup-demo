"""`PUT /v1/internal/cases/{id}/state`: optimistic concurrency, idempotent retries, audit."""

from typing import Any

from .conftest import Api
from .helpers import auth, key


def _write(api: Api, case_id: str, body: dict, persona: str = "worker", headers=None):  # type: ignore[no-untyped-def]
    return api.client.put(
        f"/v1/internal/cases/{case_id}/state",
        json=body,
        headers=auth(persona, **(headers if headers is not None else key())),
    )


def _body(version: int, **fields: Any) -> dict[str, Any]:
    return {
        "expected_version": version,
        "state": "active",
        "access_stage": "full",
        "timeline": [{"type": "mode_changed", "summary": "Mode set to suspended"}],
        **fields,
    }


def test_write_applies_and_bumps_the_version(api: Api) -> None:
    case_id = api.case_id("brightline")
    step = {"type": "owner_reminder", "at": "2026-12-05T10:00:00Z", "description": "Remind Dana"}
    body = _body(
        3,
        mode="suspended",
        suspension_reason="owner_outreach",
        next_step=step,
        timeline=[
            {
                "type": "mode_changed",
                "summary": "Mode set to suspended",
                "data": {"mode": "suspended"},
            },
            {"type": "owner_alerted", "summary": "Dana Ortiz alerted by email and Slack"},
        ],
    )
    response = _write(api, case_id, body)
    assert response.status_code == 200, response.text
    case = response.json()
    assert (case["version"], case["mode"], case["suspension_reason"]) == (
        4,
        "suspended",
        "owner_outreach",
    )
    assert case["next_step"]["type"] == "owner_reminder"

    timeline = api.get("admin", f"/v1/cases/{case_id}/timeline?order=desc&limit=2").json()["data"]
    assert [t["type"] for t in timeline] == ["owner_alerted", "mode_changed"]
    assert timeline[0]["actor"] == {
        "type": "workflow",
        "id": case["workflow_id"],
        "display_name": "Recovery workflow",
    }
    [audit] = api.get("admin", f"/v1/audit-events?case_id={case_id}").json()["data"]
    assert audit["action"] == "case.state.write" and audit["actor"]["id"] == "svc_worker"
    assert audit["changes"]["before"]["mode"] == "delegated"
    assert audit["changes"]["after"] == {
        "mode": "suspended",
        "suspension_reason": "owner_outreach",
        "next_step": step,
        "version": 4,
    }


def test_stale_version_is_409(api: Api) -> None:
    response = _write(api, api.case_id("brightline"), _body(2))
    assert response.status_code == 409
    assert response.json()["code"] == "version_conflict"
    assert "version 3" in response.json()["detail"]


def test_retry_with_the_same_key_replays_instead_of_conflicting(api: Api) -> None:
    case_id = api.case_id("brightline")
    headers = key()
    first = _write(api, case_id, _body(3), headers=headers)
    retry = _write(api, case_id, _body(3), headers=headers)
    assert retry.status_code == 200 and retry.json() == first.json()
    assert retry.headers["idempotent-replayed"] == "true"
    assert api.get("admin", f"/v1/cases/{case_id}").json()["version"] == 4  # applied once


def test_only_fields_in_the_body_change(api: Api) -> None:
    case_id = api.case_id("brightline")
    before = api.get("admin", f"/v1/cases/{case_id}").json()
    case = _write(api, case_id, _body(3, next_step=None)).json()
    assert case["next_step"] is None  # explicit null clears
    assert case["mode"] == before["mode"]  # absent: unchanged
    assert case["attempt_count"] == before["attempt_count"]


def test_resolution_sets_resolved_at(api: Api) -> None:
    case = _write(
        api,
        api.case_id("brightline"),
        _body(
            3,
            state="resolved",
            resolution="recovered",
            mode=None,
            timeline=[{"type": "case_resolved", "summary": "Case resolved: recovered"}],
        ),
    ).json()
    assert case["state"] == "resolved" and case["resolved_at"] is not None


def test_errors(api: Api) -> None:
    case_id = api.case_id("brightline")
    assert _write(api, case_id, _body(3), headers={}).json()["code"] == "idempotency_key_missing"
    assert _write(api, f"cas_{'0' * 26}", _body(3)).status_code == 404
    assert _write(api, case_id, _body(3), persona="gateway").status_code == 403
    bad = _body(3, timeline=[{"type": "not_a_type", "summary": "x"}])
    assert _write(api, case_id, bad).status_code == 422
    assert _write(api, case_id, _body(3, timeline=[])).status_code == 422  # at least one entry
