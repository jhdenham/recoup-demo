from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from .db import create_schema
from .problems import install_problem_handling
from .stubs import load_spec, register_stub_routes


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    # Prototype: create any missing tables on startup instead of running migrations.
    create_schema()
    yield


app = FastAPI(title="Recoup Case API", version="0.1.0", lifespan=lifespan)
install_problem_handling(app)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok", "service": "cases"}


# Real routes above. Everything in openapi.yaml without one gets a stub (or a 501 if planned).
register_stub_routes(app, load_spec())
