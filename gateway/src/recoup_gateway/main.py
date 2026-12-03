"""Recoup event gateway: verify, normalize and deduplicate provider webhooks, then post them
to the Case API. It holds no Temporal credentials and never imports `recoup_cases`.

The Case API client lives on `app.state.case_api_client`. Set it before startup to inject
one (`deploy/combined.py` passes an `httpx.ASGITransport` so there is no network hop);
otherwise the gateway creates one for `CASE_API_BASE_URL`.
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

import httpx
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse

from recoup_shared.settings import Settings

from .case_api import Outcome, post_event
from .dedupe import SeenEvents
from .providers import ADAPTERS, NotConfigured, SignatureError

log = logging.getLogger(__name__)

CASE_API_TIMEOUT_SECONDS = 10.0


def _client(app: FastAPI, settings: Settings) -> httpx.AsyncClient:
    client = getattr(app.state, "case_api_client", None)
    if client is None:
        client = httpx.AsyncClient(
            base_url=settings.case_api_base_url, timeout=CASE_API_TIMEOUT_SECONDS
        )
        app.state.case_api_client = client
        app.state.owns_case_api_client = True
    return client


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    _client(app, Settings())
    try:
        yield
    finally:
        if getattr(app.state, "owns_case_api_client", False):
            await app.state.case_api_client.aclose()
            app.state.case_api_client = None
            app.state.owns_case_api_client = False


app = FastAPI(title="Recoup Event Gateway", version="0.1.0", lifespan=lifespan)
app.state.case_api_client = None
app.state.owns_case_api_client = False
app.state.seen_events = SeenEvents()


def get_settings() -> Settings:
    return Settings()


def _problem(status: int, code: str, title: str, detail: str) -> JSONResponse:
    return JSONResponse(
        {"type": "about:blank", "title": title, "status": status, "code": code, "detail": detail},
        status_code=status,
        media_type="application/problem+json",
    )


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok", "service": "gateway"}


@app.post("/webhooks/{provider}")
async def receive_webhook(
    provider: str, request: Request, settings: Annotated[Settings, Depends(get_settings)]
) -> JSONResponse:
    adapter = ADAPTERS.get(provider)
    if adapter is None:
        return _problem(
            404, "unknown_provider", "Unknown provider", f"No adapter for {provider!r}."
        )

    raw = await request.body()  # the exact bytes that were signed
    try:
        payload = adapter.verify(raw, request.headers, settings)
    except NotConfigured as exc:
        log.error("Gateway not configured for %s: %s", provider, exc)
        return _problem(500, "not_configured", "Gateway not configured", str(exc))
    except SignatureError as exc:
        return _problem(400, "invalid_signature", "Invalid signature", str(exc))

    event_id = adapter.event_id(payload)
    seen: SeenEvents = request.app.state.seen_events
    if seen.seen(event_id):
        return JSONResponse({"status": "duplicate", "event_id": event_id})

    event = adapter.normalize(payload)
    if event is None:
        return JSONResponse({"status": "ignored", "event_id": event_id})

    result = await post_event(_client(request.app, settings), event, settings.gateway_api_token)
    if result.outcome == Outcome.accepted:
        seen.remember(event_id)
        body: dict[str, Any] = {"status": "accepted", "event_id": event_id}
        if isinstance(result.body, dict):
            body["result"] = result.body
        return JSONResponse(body)
    if result.outcome == Outcome.not_applicable:
        seen.remember(event_id)
        return JSONResponse({"status": "not_applicable", "event_id": event_id})
    # Not remembered, so the provider's retry is processed.
    if result.outcome == Outcome.unreachable:
        return _problem(503, "case_api_unavailable", "Case API unavailable", "Retry later.")
    return _problem(
        502,
        "case_api_error",
        "Case API error",
        f"The Case API answered {result.status_code}; retry later.",
    )
