import re
from collections.abc import Iterator

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from recoup_cases import seed_data
from recoup_cases.auth import Principal, current_user, scopes_for
from recoup_cases.main import app
from recoup_cases.problems import ProblemError, install_problem_handling
from recoup_cases.stubs import example_for, load_spec, register_stub_routes
from recoup_shared import api_models

SPEC = load_spec()
client = TestClient(app)

# Personas from the seed data, so stub tests need no database.
PRINCIPALS = {
    key: Principal(
        id=p["id"],
        display_name=p["display_name"],
        role=p["role"],
        scopes=frozenset(p["scopes"]),
        owner_scoped=p["owner_scoped"],
    )
    for key, p in seed_data.PERSONAS.items()
}


def _principal_from_token(request: Request) -> Principal:
    token = request.headers.get("authorization", "").removeprefix("Bearer dev-")
    if token not in PRINCIPALS:
        raise ProblemError(401, "unauthorized", "Unknown token")
    return PRINCIPALS[token]


@pytest.fixture(autouse=True)
def _in_memory_personas() -> Iterator[None]:
    app.dependency_overrides[current_user] = _principal_from_token
    yield
    app.dependency_overrides.pop(current_user, None)


def _auth(persona: str) -> dict[str, str]:
    return {"Authorization": f"Bearer dev-{persona}"}


def _persona_for(op: dict) -> str:
    """A persona that holds the operation's scopes (admin for people, else a service)."""
    alternatives = scopes_for(SPEC, op)
    for persona in ("admin", "gateway", "worker"):
        if not alternatives or any(a <= PRINCIPALS[persona].scopes for a in alternatives):
            return persona
    raise AssertionError(f"No persona has the scopes for {op['operationId']}")


STUBBED = {
    name.removeprefix("stub:")
    for route in app.router.routes
    if (name := getattr(route, "name", "")).startswith("stub:")
}

OPERATIONS = [
    (method, path, op)
    for path, item in SPEC["paths"].items()
    for method, op in item.items()
    if method in ("get", "post", "put", "patch", "delete")
]


def _url(path: str, item: dict) -> str:
    """Fill path parameters with examples synthesized from their schemas."""
    params = {p["name"]: p for p in item.get("parameters", []) if "name" in p}
    for ref in item.get("parameters", []):
        if "$ref" in ref:
            param = SPEC["components"]["parameters"][ref["$ref"].rsplit("/", 1)[1]]
            params[param["name"]] = param

    def fill(match: re.Match[str]) -> str:
        param = params.get(match.group(1))
        value = example_for(SPEC, param["schema"]) if param else None
        return str(value or "x")

    return re.sub(r"\{([^}]+)\}", fill, path)


def _assert_problem(response, status: int, code: str) -> dict:
    assert response.status_code == status
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert {"type", "title", "status", "code", "request_id"} <= body.keys()
    assert body["status"] == status
    assert body["code"] == code
    assert body["request_id"] == response.headers["x-request-id"]
    return body


@pytest.mark.parametrize(
    ("method", "path", "op"), OPERATIONS, ids=[op["operationId"] for _, _, op in OPERATIONS]
)
def test_every_operation_answers(method: str, path: str, op: dict) -> None:
    if path != "/healthz" and op["operationId"] not in STUBBED:
        pytest.skip("Real handler; covered by its own tests.")
    url = _url(path, SPEC["paths"][path])
    response = client.request(
        method.upper(),
        url,
        json=None if method in ("get", "delete") else {},
        headers={"Idempotency-Key": "test-key-0001", **_auth(_persona_for(op))},
    )
    assert response.headers["x-request-id"].startswith("req_")
    if op["x-status"] == "planned":
        _assert_problem(response, 501, "not_implemented")
    elif path == "/healthz":
        assert response.status_code == 200
        assert "x-stub" not in response.headers
    else:
        assert 200 <= response.status_code < 300
        assert response.headers["x-stub"] == "true"


def test_unknown_route_is_a_problem() -> None:
    body = _assert_problem(client.get("/v1/nope"), 404, "not_found")
    assert body["type"].startswith("https://recoup.example/errors/")


def test_wrong_method_is_a_problem() -> None:
    _assert_problem(client.delete("/healthz"), 405, "method_not_allowed")


def test_stubs_enforce_scopes() -> None:
    _assert_problem(client.get("/v1/webhook-subscriptions"), 401, "unauthorized")
    body = _assert_problem(
        client.get("/v1/webhook-subscriptions", headers=_auth("owner")), 403, "scope_missing"
    )
    assert "webhooks:manage" in body["detail"]
    response = client.get("/v1/webhook-subscriptions", headers=_auth("admin"))
    assert response.status_code == 200 and response.headers["x-stub"] == "true"


def test_planned_operations_check_scopes_first() -> None:
    _assert_problem(
        client.post("/v1/copilot/questions", json={}, headers=_auth("gateway")),
        403,
        "scope_missing",
    )


def test_real_handlers_replace_built_stubs() -> None:
    for operation_id in (
        "getMe",
        "listCases",
        "getCase",
        "evaluatePolicy",
        "listAuditEvents",
        "ingestProviderEvent",
        "writeCaseState",
        "createCaseAction",
        "listCaseActions",
        "getAction",
    ):
        assert operation_id not in STUBBED


def _app_with(handler) -> TestClient:
    test_app = FastAPI()
    install_problem_handling(test_app)
    test_app.get("/v1/cases")(handler)
    register_stub_routes(test_app, SPEC)
    return TestClient(test_app, raise_server_exceptions=False)


def test_real_route_wins_over_stub() -> None:
    c = _app_with(lambda: {"data": [], "next_cursor": None, "has_more": False})
    response = c.get("/v1/cases")
    assert response.json()["data"] == []
    assert "x-stub" not in response.headers
    assert response.headers["x-request-id"].startswith("req_")


def test_problem_error_from_handler() -> None:
    def handler():
        raise ProblemError(409, "action_not_allowed", "Action not allowed", "Case is resolved.")

    body = _assert_problem(_app_with(handler).get("/v1/cases"), 409, "action_not_allowed")
    assert body["detail"] == "Case is resolved."


def test_unhandled_error_is_a_problem() -> None:
    def handler():
        raise RuntimeError("boom")

    body = _assert_problem(_app_with(handler).get("/v1/cases"), 500, "internal")
    assert "boom" not in str(body)


def test_validation_error_is_a_problem() -> None:
    test_app = FastAPI()
    install_problem_handling(test_app)

    @test_app.get("/items")
    def items(limit: int) -> dict:
        return {}

    body = _assert_problem(TestClient(test_app).get("/items?limit=x"), 422, "validation_failed")
    assert body["errors"][0]["field"] == "query.limit"


@pytest.mark.parametrize(
    ("url", "model"),
    [
        ("/v1/ingest/batches/bat_01JF3Q5V7X9Z1B3D5F7H9K1M3P", api_models.Batch),
        ("/v1/customers/cus_01JF2A7M3N5P7Q9R1S3T5V7W9X", api_models.CustomerDetail),
    ],
)
def test_stub_bodies_match_generated_models(url: str, model: type) -> None:
    model.model_validate(client.get(url, headers=_auth("admin")).json())
