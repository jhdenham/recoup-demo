"""The audit log: the write helper and `GET /v1/audit-events`."""

from datetime import UTC, datetime, timedelta

from recoup_cases import seed_data as data
from recoup_cases.audit import record_audit
from recoup_cases.auth import Principal

from .conftest import Api

DANA = Principal(
    id="usr_owner_dana",
    display_name="Dana Ortiz",
    role="account_owner",
    scopes=frozenset(),
    owner_scoped=True,
)
WORKER = Principal(
    id="svc_worker", display_name="Recovery worker", role="service", scopes=frozenset()
)


def _events(api: Api, query: str = "") -> list[dict]:
    response = api.get("support", f"/v1/audit-events?limit=100{query}")
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_seeded_policy_publish_is_listed(api: Api) -> None:
    [event] = _events(api)
    assert event["action"] == "policy.publish"
    assert event["target"] == {"type": "policy", "id": data.LIVE_POLICY_VERSION}
    assert event["actor"]["id"] == data.POLICY_PUBLISHED_BY
    assert event["changes"] == {"before": {"status": "draft"}, "after": {"status": "live"}}


def test_recorded_events_round_trip_and_filter(api: Api) -> None:
    case_id = api.case_id("northwind")
    other_case = api.case_id("brightline")
    hero = api.customer_id("northwind")
    with api.session() as s, s.begin():
        record_audit(
            s,
            actor=DANA,
            action="case.action.log_outcome",
            target_type="case",
            target_id=case_id,
            request_id="req_test_1",
            reason="Customer promised to pay Friday",
            after={"outcome": "promise_to_pay"},
        )
        record_audit(
            s,
            actor=WORKER,
            action="case.state.write",
            target_type="case",
            target_id=other_case,
            request_id="req_test_2",
            before={"version": 3},
            after={"version": 4},
        )

    events = _events(api)
    assert [e["action"] for e in events[:2]] == ["case.state.write", "case.action.log_outcome"]
    newest, outcome = events[0], events[1]
    assert newest["actor"]["type"] == "service" and newest["client_id"] == "svc_worker"
    assert outcome["client_id"] == "ops-console"
    assert outcome["reason"] == "Customer promised to pay Friday"
    assert outcome["changes"] == {"after": {"outcome": "promise_to_pay"}}
    assert outcome["outcome"] == "success"

    assert [e["request_id"] for e in _events(api, f"&case_id={case_id}")] == ["req_test_1"]
    assert [e["request_id"] for e in _events(api, f"&customer_id={hero}")] == ["req_test_1"]
    assert [e["request_id"] for e in _events(api, "&actor_id=svc_worker")] == ["req_test_2"]
    assert len(_events(api, "&action=case.")) == 2
    assert len(_events(api, "&action=policy")) == 1
    future = (datetime.now(UTC) + timedelta(hours=1)).isoformat().replace("+00:00", "Z")
    assert _events(api, f"&from={future}") == []
    assert len(_events(api, f"&to={future}")) == 3
