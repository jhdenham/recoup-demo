"""Auth: dev tokens, scopes from the contract, problem responses."""

import pytest

from recoup_cases import seed_data as data

from .conftest import Api


def _problem(response, status: int, code: str) -> dict:  # type: ignore[no-untyped-def]
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert body["code"] == code
    assert body["request_id"] == response.headers["x-request-id"]
    return body


@pytest.mark.parametrize("persona", sorted(data.PERSONAS))
def test_me_for_each_persona(api: Api, persona: str) -> None:
    me = api.get(persona, "/v1/me").json()
    expected = data.PERSONAS[persona]
    assert me["id"] == expected["id"]
    assert set(me["scopes"]) == set(expected["scopes"])
    assert me["owner_scoped"] is expected["owner_scoped"]


def test_missing_token_is_401(api: Api) -> None:
    response = api.client.get("/v1/me")
    _problem(response, 401, "unauthorized")
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize("header", ["Bearer dev-nobody", "Bearer owner", "Basic dev-owner"])
def test_bad_token_is_401(api: Api, header: str) -> None:
    _problem(api.client.get("/v1/me", headers={"Authorization": header}), 401, "unauthorized")


@pytest.mark.parametrize(
    ("persona", "url", "scope"),
    [
        ("owner", "/v1/policies", "policies:read"),
        ("owner", "/v1/audit-events", "audit:read"),
        ("gateway", "/v1/cases", "cases:read"),
        ("support", f"/v1/internal/customers/cus_{'0' * 26}/snapshot", "internal:state"),
        ("worker", "/v1/cases", "cases:read"),
    ],
)
def test_missing_scope_is_403(api: Api, persona: str, url: str, scope: str) -> None:
    body = _problem(api.get(persona, url), 403, "scope_missing")
    assert scope in body["detail"]


def test_scope_is_checked_before_the_body(api: Api) -> None:
    _problem(api.post("owner", "/v1/policies/evaluate", json={}), 403, "scope_missing")
