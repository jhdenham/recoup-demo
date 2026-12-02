"""Integration test against a real Postgres (`DATABASE_URL`). Skips if none is reachable."""

import uuid
from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, create_engine, event, inspect, text

from recoup_cases import seed_data as data
from recoup_cases.db import Base, create_schema
from recoup_cases.seed import seed
from recoup_shared.settings import Settings


@pytest.fixture
def engine() -> Iterator[Engine]:
    url = Settings().database_url
    admin = create_engine(url, connect_args={"connect_timeout": 2})
    try:
        with admin.connect():
            pass
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Postgres not reachable at DATABASE_URL: {type(exc).__name__}")

    # A throwaway schema so the test never touches the real tables.
    schema = f"test_{uuid.uuid4().hex[:12]}"
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    eng = create_engine(url)

    @event.listens_for(eng, "connect")
    def _search_path(dbapi_conn, _record) -> None:  # type: ignore[no-untyped-def]
        with dbapi_conn.cursor() as cur:
            cur.execute(f'SET search_path TO "{schema}"')
        dbapi_conn.commit()

    try:
        yield eng
    finally:
        eng.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_startup_creates_all_tables(engine: Engine) -> None:
    create_schema(engine)
    assert set(inspect(engine).get_table_names()) == set(Base.metadata.tables)


def test_seed_is_complete_and_idempotent(engine: Engine) -> None:
    first = seed(engine)
    assert seed(engine) == first
    assert first["users"] == len(data.PERSONAS) + len(data.OTHER_USERS)
    assert first["customers"] == len(data.CUSTOMERS)
    assert first["mapping_rules"] == 1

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
