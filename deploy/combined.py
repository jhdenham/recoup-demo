"""Run the Case API and the event gateway in one process.

    uv run uvicorn combined:app --app-dir deploy

The gateway still calls the Case API through its HTTP client, so splitting
them into separate deployments is a configuration change, not a code change.
"""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI

from recoup_cases.main import app as cases_app
from recoup_gateway.main import app as gateway_app


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    # Starlette doesn't run a mounted app's lifespan, so run each sub-app's here.
    async with AsyncExitStack() as stack:
        for sub in (cases_app, gateway_app):
            await stack.enter_async_context(sub.router.lifespan_context(sub))
        yield


app = FastAPI(title="Recoup (combined)", lifespan=lifespan)
app.mount("/gateway", gateway_app)
app.mount("/", cases_app)
