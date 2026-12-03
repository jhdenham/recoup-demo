from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI

from recoup_shared.settings import Settings

from .auth import authorize
from .db import create_schema
from .problems import install_problem_handling
from .routes import (
    actions,
    audit,
    cases,
    customers,
    events,
    ingest,
    ingest_csv,
    internal,
    llm_calls,
    me,
    policies,
    recommendations,
    unmatched,
)
from .stubs import load_spec, register_stub_routes
from .temporal import connect_temporal


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Prototype: create any missing tables on startup instead of running migrations.
    create_schema()
    # One Temporal client for the whole process.
    app.state.temporal = await connect_temporal(Settings())
    yield


app = FastAPI(title="Recoup Case API", version="0.1.0", lifespan=lifespan)
install_problem_handling(app)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok", "service": "cases"}


for module in (
    me,
    cases,
    customers,
    actions,
    recommendations,
    policies,
    events,
    ingest,
    ingest_csv,
    unmatched,
    internal,
    llm_calls,
    audit,
):
    app.include_router(module.router)

# Real routes above. Everything in openapi.yaml without one gets a stub (or a 501 if planned),
# behind the same scope check.
register_stub_routes(app, load_spec(), dependencies=[Depends(authorize)])
