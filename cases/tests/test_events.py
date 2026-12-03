"""`POST /v1/internal/events`: matching, case creation, idempotency (Temporal faked)."""

import pytest
from sqlalchemy import func, select

from recoup_cases import seed_data as data
from recoup_cases.models import AuditEvent, Case, Customer, CustomerIdentity, UnmatchedRecord
from recoup_cases.routes import events as events_routes
from recoup_cases.temporal import TemporalUnavailable
from recoup_shared.workflow_contract import RecoveryStart

from .conftest import Api
from .helpers import auth, event_body


class FakeTemporal:
    def __init__(self) -> None:
        self.calls: list[tuple[str, RecoveryStart, str]] = []
        self.delivered = True
        self.fail = False

    async def signal_with_start(self, client, workflow_id, start, event):  # type: ignore[no-untyped-def]
        if self.fail:
            raise TemporalUnavailable("down")
        self.calls.append((workflow_id, start, event.event_id))
        return self.delivered


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeTemporal:
    fake = FakeTemporal()
    monkeypatch.setattr(events_routes, "signal_with_start", fake.signal_with_start)
    return fake


def _post(api: Api, body: dict, persona: str = "gateway", **headers: str):  # type: ignore[no-untyped-def]
    return api.client.post("/v1/internal/events", json=body, headers=auth(persona, **headers))


def _timeline(api: Api, case_id: str) -> list[dict]:
    return api.get("admin", f"/v1/cases/{case_id}/timeline?limit=100").json()["data"]


def test_known_customer_opens_a_case_and_starts_the_workflow(api: Api, fake: FakeTemporal) -> None:
    body = event_body()
    response = _post(api, body)
    assert response.status_code == 201, response.text
    result = response.json()
    hero = api.customer_id("northwind")
    assert result["customer_id"] == hero
    assert result["matched_by"] == "identity"
    assert result["case_created"] is True and result["unmatched_id"] is None
    assert result["workflow_id"] == f"recovery-stripe-{body['invoice_id']}"

    case = api.get("admin", f"/v1/cases/{result['case_id']}").json()
    assert case["state"] == "pending_start"
    assert case["policy_version"] == data.LIVE_POLICY_VERSION
    assert case["version"] == 1 and case["owner_id"] == "usr_owner_dana"
    assert case["amount_due"] == 1_200_000 and case["attempt_count"] == 1

    [(workflow_id, start, event_id)] = fake.calls
    assert workflow_id == result["workflow_id"] and event_id == body["event_id"]
    assert (start.case_id, start.customer_id, start.version) == (result["case_id"], hero, 1)
    assert start.policy_version == data.LIVE_POLICY_VERSION

    timeline = _timeline(api, result["case_id"])
    assert [t["type"] for t in timeline] == ["payment_failed", "case_opened"]
    assert timeline[0]["actor"]["id"] == "svc_gateway"
    audit = api.get("admin", f"/v1/audit-events?case_id={result['case_id']}").json()["data"]
    assert [a["action"] for a in audit] == ["case.open"]


def test_mapping_rule_match_links_the_new_identity(api: Api, fake: FakeTemporal) -> None:
    # An unknown Stripe customer whose metadata carries Northwind's CRM account ID.
    body = event_body(customer="cus_NewStripeIdForNw", metadata={"crm_account_id": "001Nw00000A1"})
    result = _post(api, body).json()
    assert result["matched_by"] == "mapping_rule"
    assert result["customer_id"] == api.customer_id("northwind")
    with api.session() as s:
        identity = s.scalar(
            select(CustomerIdentity).where(CustomerIdentity.external_id == "cus_NewStripeIdForNw")
        )
        assert identity is not None and identity.linked_by == "rule"
    # The next event from that Stripe customer matches by identity.
    again = _post(api, event_body(customer="cus_NewStripeIdForNw")).json()
    assert again["matched_by"] == "identity"


def test_unknown_customer_is_provisional_with_an_unmatched_record(
    api: Api, fake: FakeTemporal
) -> None:
    body = event_body(customer="cus_TotallyUnknown", metadata={"email_domain": "acme.example"})
    result = _post(api, body).json()
    assert result["matched_by"] == "provisional" and result["unmatched_id"]
    with api.session() as s:
        customer = s.get(Customer, result["customer_id"])
        assert customer is not None
        assert (customer.status, customer.segment) == ("provisional", "managed")
        assert customer.display_name == "acme.example (provisional)"
        identity = s.scalar(
            select(CustomerIdentity).where(CustomerIdentity.external_id == "cus_TotallyUnknown")
        )
        assert identity is not None and identity.customer_id == customer.id
        unmatched = s.get(UnmatchedRecord, result["unmatched_id"])
        assert unmatched is not None
        assert (unmatched.case_id, unmatched.status, unmatched.record_kind) == (
            result["case_id"],
            "open",
            "event",
        )
        assert unmatched.payload["event_id"] == body["event_id"]  # kept for replay on link
        assert unmatched.candidate_keys["stripe_customer_id"] == "cus_TotallyUnknown"
    case = api.get("admin", f"/v1/cases/{result['case_id']}").json()
    assert case["flags"] == ["provisional_customer"]
    assert [t["type"] for t in _timeline(api, result["case_id"])] == [
        "payment_failed",
        "case_opened",
        "case_opened",
    ]


def test_replayed_event_returns_the_first_result(api: Api, fake: FakeTemporal) -> None:
    body = event_body()
    first = _post(api, body)
    second = _post(api, body)
    assert second.status_code == 201
    assert second.json() == first.json()
    assert second.headers["idempotent-replayed"] == "true"
    assert len(fake.calls) == 1  # the workflow isn't signalled again


def test_event_id_reused_for_a_different_event_is_409(api: Api, fake: FakeTemporal) -> None:
    body = event_body()
    _post(api, body)
    response = _post(api, {**body, "amount_due": 1})
    assert response.status_code == 409
    assert response.json()["code"] == "idempotency_key_reused"


def test_header_must_match_the_event_id(api: Api, fake: FakeTemporal) -> None:
    response = _post(api, event_body(), **{"Idempotency-Key": "something-else"})
    assert response.status_code == 400
    assert response.json()["code"] == "idempotency_key_mismatch"


def test_non_opening_event_for_an_unknown_invoice_is_409(api: Api, fake: FakeTemporal) -> None:
    response = _post(api, event_body(type_="payment_succeeded"))
    assert response.status_code == 409
    assert response.json()["code"] == "no_case"
    assert fake.calls == []


def test_later_event_signals_the_existing_case(api: Api, fake: FakeTemporal) -> None:
    body = event_body()
    first = _post(api, body).json()
    response = _post(api, event_body(body["invoice_id"], type_="payment_succeeded"))
    assert response.status_code == 200
    assert response.json()["case_id"] == first["case_id"]
    assert response.json()["case_created"] is False
    assert len(fake.calls) == 2
    assert _timeline(api, first["case_id"])[-1]["type"] == "payment_succeeded"


def test_event_for_a_resolved_case_is_recorded_not_delivered(api: Api, fake: FakeTemporal) -> None:
    juniper = next(s.invoice for s in data.CASES if s.customer == "juniper")
    response = _post(
        api, event_body(juniper, type_="payment_succeeded", customer="cus_Qx81JuLb12tt")
    )
    assert response.status_code == 200
    assert fake.calls == []
    last = _timeline(api, response.json()["case_id"])[-1]
    assert last["summary"].endswith("(the case is closed; recorded only)")
    assert last["data"]["delivered"] is False


def test_temporal_down_is_503_and_nothing_is_kept(api: Api, fake: FakeTemporal) -> None:
    body = event_body()
    fake.fail = True
    response = _post(api, body)
    assert response.status_code == 503
    assert response.json()["code"] == "temporal_unavailable"
    with api.session() as s:
        assert s.scalar(select(Case).where(Case.invoice_id == body["invoice_id"])) is None
    fake.fail = False
    assert _post(api, body).status_code == 201  # the retry runs from scratch


def test_events_need_the_gateway_scope(api: Api, fake: FakeTemporal) -> None:
    response = _post(api, event_body(), persona="admin")
    assert response.status_code == 403


def test_unknown_provider_is_422(api: Api, fake: FakeTemporal) -> None:
    response = _post(api, {**event_body(), "provider": "paypal"})
    assert response.status_code == 422
    assert response.json()["code"] == "unknown_provider"


def test_concurrent_events_for_one_unknown_customer_make_one_customer(
    api: Api, fake: FakeTemporal
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    bodies = [event_body(customer="cus_RaceUnknown") for _ in range(4)]
    with ThreadPoolExecutor(4) as pool:
        statuses = [r.status_code for r in pool.map(lambda b: _post(api, b), bodies)]
    assert statuses == [201] * 4
    with api.session() as s:
        count = s.scalar(
            select(func.count())
            .select_from(CustomerIdentity)
            .where(CustomerIdentity.external_id == "cus_RaceUnknown")
        )
        assert count == 1
        audits = s.scalar(
            select(func.count()).select_from(AuditEvent).where(AuditEvent.action == "case.open")
        )
        assert audits == 4
