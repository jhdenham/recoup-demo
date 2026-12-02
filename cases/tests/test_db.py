"""Integration test against a real Postgres (`DATABASE_URL`). Skips if none is reachable."""

from sqlalchemy import Engine, inspect, text

from recoup_cases import seed_data as data
from recoup_cases.db import Base, create_schema
from recoup_cases.seed import seed


def test_startup_creates_all_tables(engine: Engine) -> None:
    create_schema(engine)
    assert set(inspect(engine).get_table_names()) == set(Base.metadata.tables)


def test_seed_is_complete_and_idempotent(engine: Engine) -> None:
    first = seed(engine)
    assert seed(engine) == first
    assert first["users"] == len(data.PERSONAS) + len(data.OTHER_USERS)
    assert first["customers"] == len(data.CUSTOMERS)
    assert first["mapping_rules"] == 1
    assert first["cases"] == len(data.CASES)
    assert first["case_timeline"] > len(data.CASES)
    assert first["audit_events"] == 1

    with engine.connect() as conn:
        q = lambda sql: conn.execute(text(sql)).scalar()  # noqa: E731
        assert q("SELECT count(*) FROM policy_versions WHERE status = 'live'") == 1
        assert (
            q(
                "SELECT c.segment FROM customers c"
                " JOIN customer_identities i ON i.customer_id = c.id"
                f" WHERE i.source = 'stripe' AND i.external_id = '{data.HERO_STRIPE_CUSTOMER_ID}'"
            )
            == "enterprise"
        )
        assert (
            q(
                "SELECT count(*) FROM customer_facts"
                " WHERE fact_type = 'support' AND (value->>'open_billing_ticket')::boolean"
            )
            >= 1
        )
        assert q("SELECT count(*) FROM users WHERE persona IN ('gateway', 'worker')") == 2


def test_seed_updates_persona_scopes(engine: Engine) -> None:
    seed(engine)
    with engine.begin() as conn:
        conn.execute(text("UPDATE users SET scopes = '[]' WHERE persona = 'worker'"))
    seed(engine)
    with engine.connect() as conn:
        scopes = conn.execute(text("SELECT scopes FROM users WHERE persona = 'worker'")).scalar()
    assert set(scopes) == {"internal:state", "policies:read"}
