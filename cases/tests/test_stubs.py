import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from recoup_cases.main import app
from recoup_cases.problems import ProblemError, install_problem_handling
from recoup_cases.stubs import example_for, load_spec, register_stub_routes
from recoup_shared import api_models

SPEC = load_spec()
client = TestClient(app)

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
    url = _url(path, SPEC["paths"][path])
    response = client.request(
        method.upper(),
        url,
        json=None if method in ("get", "delete") else {},
        headers={"Idempotency-Key": "test-key-0001"},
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


def test_console_critical_examples() -> None:
    me = client.get("/v1/me").json()
    assert "cases:read" in me["scopes"] and "webhooks:manage" in me["scopes"]
    cases = client.get("/v1/cases").json()
    assert cases["data"][0]["id"].startswith("cas_")
    assert cases["has_more"] is False and cases["next_cursor"] is None
    case = client.get(f"/v1/cases/{cases['data'][0]['id']}").json()
    assert {"live", "allowed_actions", "customer"} <= case.keys()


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
        ("/v1/me", api_models.Me),
        ("/v1/cases/cas_01JF3Q8Z7K2M4P6R8T0V2X4Z6B", api_models.CaseDetail),
        ("/v1/actions/act_01JF3QD4E6G8J0K2M4N6P8R0S2", api_models.Action),
        ("/v1/policies/2026-11-28.1", api_models.Policy),
        ("/v1/ingest/batches/bat_01JF3Q5V7X9Z1B3D5F7H9K1M3P", api_models.Batch),
        ("/v1/customers/cus_01JF2A7M3N5P7Q9R1S3T5V7W9X", api_models.CustomerDetail),
    ],
)
def test_stub_bodies_match_generated_models(url: str, model: type) -> None:
    model.model_validate(client.get(url).json())
