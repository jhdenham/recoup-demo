"""Shared fixtures. Database tests run against a real Postgres (`DATABASE_URL`) in a
throwaway schema, and skip if none is reachable."""

import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, event, select, text
from sqlalchemy.orm import Session

from recoup_cases import seed_data as data
from recoup_cases.db import get_session, session_factory
from recoup_cases.main import app
from recoup_cases.models import Case, Customer, CustomerIdentity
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


@dataclass
class Api:
    """A test client for the Case API over a freshly seeded schema."""

    client: TestClient
    engine: Engine
    ids: dict[str, str] = field(default_factory=dict)

    def get(self, persona: str, url: str, **kwargs: Any):  # type: ignore[no-untyped-def]
        return self.client.get(url, headers={"Authorization": f"Bearer dev-{persona}"}, **kwargs)

    def post(self, persona: str, url: str, **kwargs: Any):  # type: ignore[no-untyped-def]
        return self.client.post(url, headers={"Authorization": f"Bearer dev-{persona}"}, **kwargs)

    def session(self) -> Session:
        return session_factory(self.engine)()

    def customer_id(self, key: str) -> str:
        """The seeded customer for a `seed_data.CUSTOMERS` key."""
        stripe = next(c.stripe for c in data.CUSTOMERS if c.key == key)
        with self.session() as s:
            return s.scalars(
                select(CustomerIdentity.customer_id).where(CustomerIdentity.external_id == stripe)
            ).one()

    def case_id(self, customer_key: str) -> str:
        customer_id = self.customer_id(customer_key)
        with self.session() as s:
            return s.scalars(select(Case.id).where(Case.customer_id == customer_id)).one()

    def customer(self, key: str) -> Customer:
        with self.session() as s:
            customer = s.get(Customer, self.customer_id(key))
            assert customer is not None
            return customer


@pytest.fixture
def api(engine: Engine) -> Iterator[Api]:
    seed(engine)

    def _session() -> Iterator[Session]:
        with session_factory(engine).begin() as session:
            yield session

    app.dependency_overrides[get_session] = _session
    app.state.temporal = None
    try:
        yield Api(TestClient(app, raise_server_exceptions=False), engine)
    finally:
        app.dependency_overrides.pop(get_session, None)
        app.state.temporal = None
