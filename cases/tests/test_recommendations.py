"""Recommendations: the worker stores them, people list and decide them, decisions are audited."""

from typing import Any

from recoup_cases import seed_data as data

from .conftest import Api
from .helpers import auth, key


def _input(**overrides: Any) -> dict[str, Any]:
    return {
        "suggestion": {
            "mode": "suspended",
            "grace_days": 0,
            "offer_extension": False,
            "route_to": "account_owner",
        },
        "reasons": [
            "No model is configured, so this uses rules only.",
            "3 failed or late payments in the last 365 days, most recent 2026-10-24.",
        ],
        "facts_as_of": "2026-12-02T23:00:00Z",
        "snapshot_hash": "sha256:abc",
        "policy_version": data.LIVE_POLICY_VERSION,
        **overrides,
    }


def _store(api: Api, case_id: str, body: dict[str, Any], headers: dict[str, str] | None = None):  # type: ignore[no-untyped-def]
    return api.client.post(
        f"/v1/internal/cases/{case_id}/recommendations",
        json=body,
        headers=auth("worker", **(headers or key())),
    )


def _decide(api: Api, persona: str, case_id: str, rec_id: str, body: dict[str, Any]):  # type: ignore[no-untyped-def]
    return api.client.post(
        f"/v1/cases/{case_id}/recommendations/{rec_id}/decision",
        json=body,
        headers=auth(persona, **key()),
    )


def test_store_returns_the_recommendation_and_notes_it_on_the_timeline(api: Api) -> None:
    case_id = api.case_id("northwind")
    response = _store(api, case_id, _input())
    assert response.status_code == 201, response.text
    rec = response.json()
    assert rec["id"].startswith("rec_")
    assert rec["case_id"] == case_id
    assert rec["model"] == "rules"
    assert rec["within_policy_limits"] is True
    assert rec["decision"] is None
    assert rec["snapshot_hash"] == "sha256:abc"

    [entry] = api.get("admin", f"/v1/cases/{case_id}/timeline?order=desc&limit=1").json()["data"]
    assert entry["type"] == "recommendation_added"
    assert entry["summary"].startswith("Recommendation (rules): keep suspended, no extra grace")
    assert entry["actor"]["type"] == "workflow"
    assert entry["data"]["recommendation_id"] == rec["id"]


def test_store_records_the_model_and_checks_policy_limits(api: Api) -> None:
    case_id = api.case_id("northwind")  # enterprise: 30 days' grace
    body = _input(model="openai:gpt-6-luna", suggestion={"grace_days": 45})
    rec = _store(api, case_id, body).json()
    assert rec["model"] == "openai:gpt-6-luna"
    assert rec["within_policy_limits"] is False


def test_store_replays_a_retry_with_the_same_key(api: Api) -> None:
    case_id = api.case_id("northwind")
    headers = key()
    first = _store(api, case_id, _input(), headers)
    again = _store(api, case_id, _input(), headers)
    assert again.status_code == 201
    assert again.json()["id"] == first.json()["id"]
    assert len(api.get("admin", f"/v1/cases/{case_id}/recommendations").json()["data"]) == 1


def test_store_needs_the_internal_scope_and_a_case(api: Api) -> None:
    case_id = api.case_id("northwind")
    response = api.client.post(
        f"/v1/internal/cases/{case_id}/recommendations",
        json=_input(),
        headers=auth("admin", **key()),
    )
    assert response.status_code == 403
    missing = _store(api, "cas_01JDEMO0000000000000000000", _input())
    assert missing.status_code == 404


def test_list_is_newest_first_and_owner_scoped(api: Api) -> None:
    case_id = api.case_id("northwind")
    older = _store(api, case_id, _input(snapshot_hash="sha256:old")).json()
    newer = _store(api, case_id, _input(snapshot_hash="sha256:new")).json()

    response = api.get("owner", f"/v1/cases/{case_id}/recommendations")
    assert response.status_code == 200
    assert response.headers.get("x-stub") is None
    assert [r["id"] for r in response.json()["data"]] == [newer["id"], older["id"]]

    # Dana doesn't own Halcyon's case: 404, not 403.
    other = api.case_id("halcyon")
    assert api.get("owner", f"/v1/cases/{other}/recommendations").status_code == 404


def test_owner_accepts_and_the_decision_is_audited(api: Api) -> None:
    case_id = api.case_id("northwind")
    rec = _store(api, case_id, _input()).json()

    response = _decide(api, "owner", case_id, rec["id"], {"decision": "accepted"})
    assert response.status_code == 200, response.text
    decided = response.json()
    assert decided["decision"] == "accepted"
    assert decided["decided_by"] == "usr_owner_dana"
    assert decided["decided_at"] is not None

    [entry] = api.get("admin", f"/v1/cases/{case_id}/timeline?order=desc&limit=1").json()["data"]
    assert entry["summary"] == "Dana Ortiz accepted the suggestion"
    assert entry["actor"]["id"] == "usr_owner_dana"

    events = api.get("support", "/v1/audit-events?limit=100").json()["data"]
    [event] = [e for e in events if e["action"] == "recommendation.accepted"]
    assert event["target"] == {"type": "recommendation", "id": rec["id"]}
    assert event["actor"]["id"] == "usr_owner_dana"
    assert event["changes"]["after"]["decision"] == "accepted"


def test_override_keeps_the_reason_and_a_second_decision_conflicts(api: Api) -> None:
    case_id = api.case_id("northwind")
    rec = _store(api, case_id, _input()).json()
    body = {"decision": "overridden", "reason": "Customer called; card update coming"}
    assert _decide(api, "owner", case_id, rec["id"], body).status_code == 200

    events = api.get("support", "/v1/audit-events?limit=100").json()["data"]
    [event] = [e for e in events if e["action"] == "recommendation.overridden"]
    assert event["reason"] == "Customer called; card update coming"

    again = _decide(api, "owner", case_id, rec["id"], {"decision": "accepted"})
    assert again.status_code == 409
    assert again.json()["code"] == "already_decided"


def test_decision_404s_for_unknown_or_unowned_recommendations(api: Api) -> None:
    case_id = api.case_id("northwind")
    unknown = _decide(
        api, "owner", case_id, "rec_01JDEMO0000000000000000000", {"decision": "accepted"}
    )
    assert unknown.status_code == 404

    other = api.case_id("halcyon")
    rec = _store(api, other, _input()).json()
    assert _decide(api, "owner", other, rec["id"], {"decision": "accepted"}).status_code == 404
    # The right recommendation under the wrong case is also not found.
    assert _decide(api, "admin", case_id, rec["id"], {"decision": "accepted"}).status_code == 404


def test_decision_must_be_accepted_or_overridden(api: Api) -> None:
    case_id = api.case_id("northwind")
    rec = _store(api, case_id, _input()).json()
    response = _decide(api, "owner", case_id, rec["id"], {"decision": "maybe"})
    assert response.status_code in (400, 422)
