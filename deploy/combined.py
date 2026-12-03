"""Run the Case API and the event gateway in one process.

    uv run uvicorn combined:app --app-dir deploy

The gateway still calls the Case API through its HTTP client, so splitting
them into separate deployments is a configuration change, not a code change.
Here that client uses an in-process ASGI transport, so there is no network hop.
"""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

import httpx
from fastapi import FastAPI

from recoup_cases.main import app as cases_app
from recoup_gateway.main import app as gateway_app

# Handed to the gateway before startup, so it doesn't make its own network client.
# raise_app_exceptions=False: a Case API crash comes back as a 500 (the gateway answers 502
# and the provider retries) instead of an exception inside the gateway.
case_api_client = httpx.AsyncClient(
    transport=httpx.ASGITransport(app=cases_app, raise_app_exceptions=False),
    base_url="http://case-api",
)
gateway_app.state.case_api_client = case_api_client


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    # Starlette doesn't run a mounted app's lifespan, so run each sub-app's here.
    async with AsyncExitStack() as stack:
        stack.push_async_callback(case_api_client.aclose)
        for sub in (cases_app, gateway_app):
            await stack.enter_async_context(sub.router.lifespan_context(sub))
        yield


# No docs of its own: this app only mounts the other two, so its spec would be empty. With
# them off, /docs and /openapi.json fall through to the Case API mounted at "/", and the
# gateway's are at /gateway/docs.
app = FastAPI(
    title="Recoup (combined)",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
app.mount("/gateway", gateway_app)
app.mount("/", cases_app)
