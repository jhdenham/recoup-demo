"""RFC 9457 problem details and request IDs for the Case API.

Every response carries `X-Request-Id`. Every error, whatever raised it, is rendered as
`application/problem+json` in the contract's `Problem` shape with the same `request_id`.
"""

import logging
import os
import time
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from recoup_shared.api_models import Problem

log = logging.getLogger(__name__)

REQUEST_ID_HEADER = "X-Request-Id"
PROBLEM_BASE = "https://recoup.example/errors/"

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"

# status -> (code, title, type slug), for errors raised without a code of their own.
_DEFAULTS: dict[int, tuple[str, str, str]] = {
    400: ("bad_request", "Bad request", "bad-request"),
    401: ("unauthorized", "Unauthorized", "unauthorized"),
    403: ("scope_missing", "Forbidden", "forbidden"),
    404: ("not_found", "Not found", "not-found"),
    405: ("method_not_allowed", "Method not allowed", "method-not-allowed"),
    409: ("conflict", "Conflict", "conflict"),
    422: ("validation_failed", "Validation failed", "validation"),
    500: ("internal", "Internal error", "internal"),
    501: ("not_implemented", "Not implemented yet", "not-implemented"),
    503: ("unavailable", "Service unavailable", "unavailable"),
}


def new_request_id() -> str:
    """`req_` plus a 26-character ULID (48-bit millisecond time, 80 random bits)."""
    value = (int(time.time() * 1000) << 80) | int.from_bytes(os.urandom(10))
    chars = [_CROCKFORD[(value >> shift) & 31] for shift in range(125, -1, -5)]
    return "req_" + "".join(chars)


class ProblemError(Exception):
    """Raise from a handler to answer with a problem response."""

    def __init__(
        self,
        status: int,
        code: str | None = None,
        title: str | None = None,
        detail: str | None = None,
        errors: list[dict[str, str]] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        default_code, default_title, _ = _DEFAULTS.get(status, ("error", "Error", "error"))
        self.status = status
        self.code = code or default_code
        self.title = title or default_title
        self.detail = detail
        self.errors = errors
        self.headers = headers or {}
        super().__init__(self.title)


_SCOPE_KEY = "recoup.request_id"


def request_id_of(request: Request) -> str:
    """The request's ID, kept on the ASGI scope so middleware and handlers see the same one."""
    rid = request.scope.get(_SCOPE_KEY)
    if rid is None:
        rid = request.scope[_SCOPE_KEY] = new_request_id()
    return rid


def problem_response(request: Request, err: ProblemError) -> JSONResponse:
    slug = _DEFAULTS.get(err.status, ("", "", "error"))[2]
    problem = Problem.model_validate(
        {
            "type": PROBLEM_BASE + slug,
            "title": err.title,
            "status": err.status,
            "detail": err.detail,
            "code": err.code,
            "errors": err.errors or None,
            "request_id": request_id_of(request),
        }
    )
    body = problem.model_dump(mode="json", exclude_none=True)
    return JSONResponse(
        body,
        status_code=err.status,
        media_type="application/problem+json",
        headers={**err.headers, REQUEST_ID_HEADER: body["request_id"]},
    )


async def _problem_error(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, ProblemError)
    return problem_response(request, exc)


async def _http_error(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, StarletteHTTPException)
    detail = exc.detail if isinstance(exc.detail, str) else None
    default_title = _DEFAULTS.get(exc.status_code, ("", None, ""))[1]
    if default_title and detail and detail.lower() == default_title.lower():
        detail = None
    return problem_response(
        request, ProblemError(exc.status_code, detail=detail, headers=exc.headers)
    )


async def _validation_error(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, RequestValidationError)
    errors = [
        {
            "field": ".".join(str(p) for p in e.get("loc", ()) if p != "body") or "body",
            "code": str(e.get("type", "invalid")),
            "message": str(e.get("msg", "Invalid value")),
        }
        for e in exc.errors()
    ]
    return problem_response(
        request, ProblemError(422, detail="The request failed validation.", errors=errors)
    )


async def _unhandled_error(request: Request, exc: Exception) -> Response:
    log.exception("Unhandled error (request_id=%s)", request_id_of(request))
    return problem_response(request, ProblemError(500))


def install_problem_handling(app: FastAPI) -> None:
    """Add the request-ID middleware and the problem+json exception handlers to `app`."""

    @app.middleware("http")
    async def request_id_middleware(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        rid = request_id_of(request)
        try:
            response = await call_next(request)
        except Exception as exc:  # reached only for errors no handler caught
            response = await _unhandled_error(request, exc)
        response.headers[REQUEST_ID_HEADER] = rid
        return response

    app.add_exception_handler(ProblemError, _problem_error)
    app.add_exception_handler(StarletteHTTPException, _http_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(Exception, _unhandled_error)
