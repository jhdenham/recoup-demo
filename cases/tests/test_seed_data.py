import re
from datetime import UTC, datetime
from pathlib import Path

from recoup_cases import seed_data as data
from recoup_shared import api_models

NOW = datetime(2026, 12, 2, tzinfo=UTC)
MOCK_SEED = (Path(__file__).parents[2] / "console" / "mock" / "seed.ts").read_text()


def test_personas_match_the_mock() -> None:
    for key in ("owner", "support", "finance", "admin"):
        p = data.PERSONAS[key]
        api_models.Me.model_validate(p)
        assert f'id: "{p["id"]}"' in MOCK_SEED
        assert f'display_name: "{p["display_name"]}"' in MOCK_SEED
    assert data.PERSONAS["owner"]["owner_scoped"] is True


def test_service_personas() -> None:
    assert data.PERSONAS["gateway"]["scopes"] == ["internal:events"]
    # The worker also evaluates the case's pinned policy (POST /v1/policies/evaluate).
    assert data.PERSONAS["worker"]["scopes"] == ["internal:state", "policies:read"]
    assert {data.PERSONAS[k]["role"] for k in ("gateway", "worker")} == {"service"}


def test_cases_match_the_mock() -> None:
    mock_invoices = re.findall(r'invoice: "(in_\w+)"', MOCK_SEED)
    assert [s.invoice for s in data.CASES] == mock_invoices
    keys = {c.key for c in data.CUSTOMERS}
    assert all(s.customer in keys for s in data.CASES)


def test_customers_match_the_mock() -> None:
    mock_names = re.findall(r'key: "\w+",\s*name: "([^"]+)"', MOCK_SEED)
    assert [c.name for c in data.CUSTOMERS] == mock_names
    for c in data.CUSTOMERS:
        assert f'stripe: "{c.stripe}"' in MOCK_SEED
        api_models.Segment(c.segment)


def test_hero_customer() -> None:
    hero = next(c for c in data.CUSTOMERS if c.key == data.HERO_CUSTOMER_KEY)
    assert hero.segment == "enterprise"
    assert hero.stripe == data.HERO_STRIPE_CUSTOMER_ID
    assert hero.late_payments >= 2


def test_live_policy_matches_contract() -> None:
    policy = api_models.Policy.model_validate(data.live_policy(NOW))
    assert policy.status == api_models.PolicySummaryStatus.live
    assert set(policy.segments) == set(api_models.Segment)


def test_facts_validate_and_include_an_open_billing_ticket() -> None:
    open_tickets = 0
    for c in data.CUSTOMERS:
        for fact in data.facts_for(c, NOW):
            model = (
                api_models.PaymentFactValue
                if fact["fact_type"] == "payment"
                else api_models.SupportFactValue
            )
            value = model.model_validate(fact["value"])
            open_tickets += getattr(value, "open_billing_ticket", False) is True
    assert open_tickets >= 1


def test_crm_mapping_rule() -> None:
    assert [(r["source"], r["field_path"], r["id_type"]) for r in data.MAPPING_RULES] == [
        ("stripe", "metadata.crm_account_id", "account")
    ]
