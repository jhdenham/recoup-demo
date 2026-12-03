"""A fallback router built from `openapi.yaml`.

Every operation in the contract that has no real handler is still answered:

- `x-status: planned` operations return a `501` problem with `code: not_implemented`;
- everything else returns the spec's example response (or one synthesized from the response
  schema) with `X-Stub: true`.

Real routes are registered before `register_stub_routes` runs, and any path and method that
already has a route is skipped, so real handlers always win.
"""

import json
from collections.abc import Callable, Sequence
from functools import cache
from pathlib import Path
from typing import Any

import yaml
from fastapi import FastAPI, Request, Response
from fastapi.params import Depends
from fastapi.routing import APIRoute

from recoup_shared.settings import Settings

from .problems import ProblemError

STUB_HEADER = "X-Stub"
HTTP_METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")

_FIXED_DATETIME = "2026-12-02T15:00:00Z"
_FIXED_DATE = "2026-12-02"
_FIXED_ULID = "01JF3Q8Z7K2M4P6R8T0V2X4Z6B"

Spec = dict[str, Any]


def default_spec_path() -> Path:
    """`openapi.yaml` at the repository root (the workspace is installed in place)."""
    return Path(__file__).resolve().parents[3] / "openapi.yaml"


@cache
def load_spec(path: str | None = None) -> Spec:
    spec_path = Path(path or Settings().openapi_path or default_spec_path())
    with spec_path.open() as f:
        return yaml.safe_load(f)


# ───────────────────────── Example synthesis ─────────────────────────


def resolve(spec: Spec, ref: str) -> Any:
    """Resolve a local JSON pointer such as `#/components/schemas/Case/properties/id`."""
    node: Any = spec
    for part in ref.removeprefix("#/").split("/"):
        node = node[part.replace("~1", "/").replace("~0", "~")]
    return node


def _deep_merge(a: Any, b: Any) -> Any:
    if isinstance(a, dict) and isinstance(b, dict):
        merged = dict(a)
        for key, value in b.items():
            merged[key] = _deep_merge(merged[key], value) if key in merged else value
        return merged
    return b


def _string_example(schema: dict[str, Any]) -> str:
    fmt = schema.get("format")
    if fmt == "date-time":
        return _FIXED_DATETIME
    if fmt == "date":
        return _FIXED_DATE
    if fmt in ("uri", "url"):
        return "https://example.com"
    if fmt == "email":
        return "someone@example.com"
    if fmt == "uuid":
        return "6f1d8a52-3c1e-4b6e-9a8f-2d7c5e4b1a90"
    pattern = schema.get("pattern", "")
    # Typed IDs: '^cas_[0-9A-Z]{26}$' and friends.
    if pattern.startswith("^") and "_[0-9A-Z]{26}$" in pattern:
        return pattern[1 : pattern.index("_[0-9A-Z]")] + "_" + _FIXED_ULID
    return "string"


def example_for(spec: Spec, schema: Any, _seen: frozenset[str] = frozenset()) -> Any:
    """Build an example value for `schema`, preferring examples written in the spec."""
    if not isinstance(schema, dict):
        return None
    if "$ref" in schema:
        ref = schema["$ref"]
        if ref in _seen:  # recursive schema: stop here
            return None
        return example_for(spec, resolve(spec, ref), _seen | {ref})
    for key in ("examples",):
        if isinstance(schema.get(key), list) and schema[key]:
            return schema[key][0]
    for key in ("example", "const", "default"):
        if key in schema:
            return schema[key]
    if "allOf" in schema:
        result: Any = None
        for part in schema["allOf"]:
            value = example_for(spec, part, _seen)
            result = value if result is None else _deep_merge(result, value)
        rest = {k: v for k, v in schema.items() if k != "allOf"}
        if rest.get("properties"):
            result = _deep_merge(result, example_for(spec, rest, _seen))
        return result
    for key in ("oneOf", "anyOf"):
        if key in schema:
            branches = [b for b in schema[key] if b.get("type") != "null"] or schema[key]
            return example_for(spec, branches[0], _seen)
    if "enum" in schema:
        return schema["enum"][0]

    schema_type = schema.get("type")
    if isinstance(schema_type, list):
        if "null" in schema_type:
            return None
        schema_type = schema_type[0]
    if schema_type is None and "properties" in schema:
        schema_type = "object"

    match schema_type:
        case "object":
            return {
                name: example_for(spec, prop, _seen)
                for name, prop in schema.get("properties", {}).items()
            }
        case "array":
            return [example_for(spec, schema.get("items", {}), _seen)]
        case "string":
            return _string_example(schema)
        case "integer":
            return int(schema.get("minimum", 0))
        case "number":
            return float(schema.get("minimum", 0))
        case "boolean":
            return False
    return None


def response_example(spec: Spec, operation: dict[str, Any]) -> tuple[int, Any | None]:
    """The lowest 2xx status of an operation and its example body (None for no content)."""
    responses = operation.get("responses", {})
    statuses = sorted(
        int(code) for code in responses if str(code).isdigit() and 200 <= int(code) < 300
    )
    if not statuses:
        return 200, None
    status = statuses[0]
    response = responses.get(str(status), responses.get(status, {}))
    if "$ref" in response:
        response = resolve(spec, response["$ref"])
    content = response.get("content", {})
    media = content.get("application/json") or next(iter(content.values()), None)
    if media is None:
        return status, None
    if "example" in media:
        return status, media["example"]
    if media.get("examples"):
        first = next(iter(media["examples"].values()))
        if "$ref" in first:
            first = resolve(spec, first["$ref"])
        return status, first.get("value")
    return status, example_for(spec, media.get("schema", {}))


# ───────────────────────── Router ─────────────────────────


def _planned_endpoint(operation_id: str) -> Callable[[Request], Any]:
    async def endpoint(request: Request) -> Response:
        raise ProblemError(
            501,
            "not_implemented",
            "Not implemented yet",
            f"{operation_id} is planned in the contract but not built.",
        )

    return endpoint


def _stub_endpoint(status: int, body: Any | None) -> Callable[[Request], Any]:
    content = None if body is None else json.dumps(body).encode()

    async def endpoint(request: Request) -> Response:
        if content is None:
            return Response(status_code=status, headers={STUB_HEADER: "true"})
        return Response(
            content,
            status_code=status,
            media_type="application/json",
            headers={STUB_HEADER: "true"},
        )

    return endpoint


def _route_keys(routes: list[Any], prefix: str = "") -> set[tuple[str, str]]:
    keys: set[tuple[str, str]] = set()
    for route in routes:
        # FastAPI keeps an included router as one entry wrapping the original router.
        included = getattr(route, "original_router", None)
        if included is not None:
            context = getattr(route, "include_context", None)
            keys |= _route_keys(included.routes, prefix + getattr(context, "prefix", ""))
            continue
        path = getattr(route, "path", None)
        for method in getattr(route, "methods", None) or set():
            keys.add((prefix + path, method.upper()))
    return keys


def _existing_routes(app: FastAPI) -> set[tuple[str, str]]:
    return _route_keys(app.router.routes)


def _is_secured(spec: Spec, operation: dict[str, Any]) -> bool:
    return bool(operation.get("security", spec.get("security", [])))


def register_stub_routes(
    app: FastAPI, spec: Spec, dependencies: Sequence[Depends] | None = None
) -> list[str]:
    """Add a fallback route for every spec operation the app doesn't handle yet.

    `dependencies` (the auth check) are attached to every operation that has a `security`
    requirement, so stubs enforce the same scopes the real handlers will.

    Returns the operation IDs that were stubbed (or answered 501).
    """
    existing = _existing_routes(app)
    added: list[str] = []
    for path, item in spec.get("paths", {}).items():
        for method in HTTP_METHODS:
            operation = item.get(method)
            if operation is None or (path, method.upper()) in existing:
                continue
            operation_id = operation.get("operationId", f"{method} {path}")
            if operation.get("x-status") == "planned":
                endpoint = _planned_endpoint(operation_id)
            else:
                endpoint = _stub_endpoint(*response_example(spec, operation))
            app.router.routes.append(
                APIRoute(
                    path,
                    endpoint,
                    methods=[method.upper()],
                    name=f"stub:{operation_id}",
                    include_in_schema=False,
                    dependencies=list(dependencies or ()) if _is_secured(spec, operation) else None,
                    # So app.dependency_overrides reach stubs as they do routes added via
                    # app.add_api_route (tests swap in personas that need no database).
                    dependency_overrides_provider=app,
                )
            )
            added.append(operation_id)
    return added
