"""Fixtures for the combined app: a seeded Postgres in a throwaway schema (skips if none is
reachable) and Temporal faked, as in cases/tests."""

import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field

import pytest
from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session

from recoup_cases.db import get_session, session_factory
from recoup_cases.main import app as cases_app
from recoup_cases.routes import events as events_routes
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


@pytest.fixture
def seeded(engine: Engine) -> Iterator[Engine]:
    """The Case API, reached in-process, writes to the seeded throwaway schema."""
    seed(engine)

    def _session() -> Iterator[Session]:
        with session_factory(engine)() as session:
            try:
                yield session
                session.commit()
            except BaseException:
                session.rollback()
                raise

    cases_app.dependency_overrides[get_session] = _session
    cases_app.state.temporal = None
    try:
        yield engine
    finally:
        cases_app.dependency_overrides.pop(get_session, None)


@dataclass
class FakeTemporal:
    workflow_ids: list[str] = field(default_factory=list)

    async def signal_with_start(self, client, workflow_id, start, event):  # type: ignore[no-untyped-def]
        self.workflow_ids.append(workflow_id)
        return True


@pytest.fixture
def temporal(monkeypatch: pytest.MonkeyPatch) -> FakeTemporal:
    fake = FakeTemporal()
    monkeypatch.setattr(events_routes, "signal_with_start", fake.signal_with_start)
    return fake
