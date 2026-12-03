"""Database engine, session factory and schema creation for the case store.

Prototype trade-offs: synchronous SQLAlchemy, `metadata.create_all()` on startup
instead of migrations, and one fixed tenant.
"""

from collections.abc import Iterator
from functools import lru_cache
from typing import Annotated

from fastapi import Depends
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from recoup_shared.settings import Settings

# Every table carries tenant_id; the prototype has exactly one tenant.
TENANT_ID = "tnt_demo"


class Base(DeclarativeBase):
    pass


@lru_cache
def get_engine() -> Engine:
    """The process-wide engine, created on first use so importing the app needs no database."""
    return create_engine(Settings().database_url, pool_pre_ping=True)


def session_factory(engine: Engine | None = None) -> sessionmaker[Session]:
    return sessionmaker(engine or get_engine(), expire_on_commit=False)


def create_schema(engine: Engine | None = None) -> None:
    """Create any missing tables. Safe to call on every startup."""
    from . import models  # noqa: F401  (registers the tables on Base.metadata)

    engine = engine or get_engine()
    Base.metadata.create_all(engine)
    # No migrations in the prototype: columns added after a table was first created.
    with engine.begin() as conn:
        for statement in _ADDED_COLUMNS:
            conn.execute(text(statement))


_ADDED_COLUMNS = ("ALTER TABLE users ADD COLUMN IF NOT EXISTS email VARCHAR(320)",)


@lru_cache
def _sessions() -> sessionmaker[Session]:
    return session_factory()


def get_session() -> Iterator[Session]:
    """FastAPI dependency: one session per request.

    Committed if the handler returns, rolled back if it raises. Write handlers also commit
    explicitly before they respond, so a client never sees success for an uncommitted change.
    """
    with _sessions()() as session:
        try:
            yield session
            session.commit()
        except BaseException:
            session.rollback()
            raise


SessionDep = Annotated[Session, Depends(get_session)]
