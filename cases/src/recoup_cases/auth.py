"""Prototype auth: `Authorization: Bearer dev-<persona>`, with scopes taken from the contract.

- `current_user` resolves the token to a persona in the `users` table (401 if it can't).
- `authorize` enforces the scopes `openapi.yaml` lists under the matched operation's
  `security` (403 `scope_missing` if the caller lacks them). It is attached to every real
  router and every stub route, so the contract is the single place scopes are declared.
- Owner scoping: an `owner_scoped` persona only sees the cases and customers it owns.
  Anything else is answered **404**, not 403, so it can't probe for IDs.
"""

from dataclasses import dataclass
from functools import cache
from typing import Annotated, Any

from fastapi import Depends, Request
from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from recoup_shared import api_models

from .db import TENANT_ID, SessionDep
from .models import Case, Customer, User
from .problems import ProblemError
from .stubs import HTTP_METHODS, load_spec

TOKEN_PREFIX = "dev-"
CONSOLE_CLIENT_ID = "ops-console"

_WWW_AUTHENTICATE = {"WWW-Authenticate": "Bearer"}


@dataclass(frozen=True)
class Principal:
    """The authenticated caller: a person (console persona) or a service."""

    id: str
    display_name: str
    role: str
    scopes: frozenset[str]
    owner_scoped: bool = False

    @classmethod
    def from_user(cls, user: User) -> "Principal":
        return cls(
            id=user.id,
            display_name=user.display_name,
            role=user.role,
            scopes=frozenset(user.scopes or ()),
            owner_scoped=bool(user.owner_scoped),
        )

    @property
    def is_service(self) -> bool:
        return self.role == "service"

    @property
    def client_id(self) -> str:
        """The audit log's `client_id`: the service itself, or the ops console for people."""
        return self.id if self.is_service else CONSOLE_CLIENT_ID

    def actor(self) -> api_models.Actor:
        return api_models.Actor(
            type=api_models.ActorType.service if self.is_service else api_models.ActorType.user,
            id=self.id,
            display_name=self.display_name,
        )

    def me(self) -> api_models.Me:
        return api_models.Me(
            id=self.id,
            display_name=self.display_name,
            role=api_models.MeRole(self.role),
            scopes=sorted(self.scopes),
            owner_scoped=self.owner_scoped,
        )


def _unauthorized(title: str, detail: str) -> ProblemError:
    return ProblemError(401, "unauthorized", title, detail, headers=_WWW_AUTHENTICATE)


def current_user(request: Request, session: SessionDep) -> Principal:
    """Resolve `Authorization: Bearer dev-<persona>` to the persona's user row."""
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        raise _unauthorized("Missing bearer token", "Send Authorization: Bearer dev-<persona>.")
    user = None
    if token.startswith(TOKEN_PREFIX):
        persona = token.removeprefix(TOKEN_PREFIX)
        user = session.scalar(
            select(User).where(User.tenant_id == TENANT_ID, User.persona == persona)
        )
    if user is None:
        raise _unauthorized(
            "Unknown token",
            "Use dev-owner, dev-support, dev-finance or dev-admin "
            "(services: dev-gateway, dev-worker).",
        )
    return Principal.from_user(user)


CurrentUser = Annotated[Principal, Depends(current_user)]


# ───────────────────────── Scopes from the contract ─────────────────────────

# (METHOD, path template) -> alternative scope sets; any one satisfied is enough.
# An empty list means the operation is public (`security: []`).
ScopeMap = dict[tuple[str, str], list[frozenset[str]]]


def scopes_for(spec: dict[str, Any], operation: dict[str, Any]) -> list[frozenset[str]]:
    """The operation's OpenAPI security requirements as alternative scope sets."""
    security = operation.get("security", spec.get("security", []))
    return [frozenset(s for scopes in req.values() for s in scopes) for req in security or []]


@cache
def required_scopes() -> ScopeMap:
    spec = load_spec()
    return {
        (method.upper(), path): scopes_for(spec, op)
        for path, item in spec.get("paths", {}).items()
        for method in HTTP_METHODS
        if (op := item.get(method)) is not None
    }


def authorize(request: Request, user: CurrentUser) -> Principal:
    """Enforce the scopes the contract lists for the matched operation."""
    route = request.scope.get("route")
    key = (request.method, getattr(route, "path", ""))
    alternatives = required_scopes().get(key)
    if alternatives is None:
        # A route that isn't in the contract: fail closed so the gap gets noticed.
        raise LookupError(f"No operation in openapi.yaml for {key[0]} {key[1]}")
    if not alternatives or any(needed <= user.scopes for needed in alternatives):
        return user
    missing = sorted(min(alternatives, key=len) - user.scopes)
    raise ProblemError(
        403,
        "scope_missing",
        "Missing scope",
        f"This operation needs the {', '.join(missing)} scope; "
        f"{user.display_name} ({user.role}) does not have it.",
    )


# ───────────────────────── Owner scoping ─────────────────────────


def visible_cases(stmt: Select, user: Principal) -> Select:
    """Limit a query over `cases` to the ones the caller may see."""
    if user.owner_scoped:
        stmt = stmt.where(Case.owner_id == user.id)
    return stmt


def visible_customers(stmt: Select, user: Principal) -> Select:
    """Limit a query over `customers` to the ones the caller may see."""
    if user.owner_scoped:
        stmt = stmt.where(Customer.account_owner_id == user.id)
    return stmt


def can_see_case(user: Principal, case: Case) -> bool:
    return not user.owner_scoped or case.owner_id == user.id


def can_see_customer(user: Principal, customer: Customer) -> bool:
    return not user.owner_scoped or customer.account_owner_id == user.id


def get_case_or_404(session: Session, user: Principal, case_id: str) -> Case:
    case = session.get(Case, case_id)
    if case is None or case.tenant_id != TENANT_ID or not can_see_case(user, case):
        raise ProblemError(404, title="Case not found")
    return case


def get_customer_or_404(session: Session, user: Principal, customer_id: str) -> Customer:
    customer = session.get(Customer, customer_id)
    if customer is None or customer.tenant_id != TENANT_ID or not can_see_customer(user, customer):
        raise ProblemError(404, title="Customer not found")
    return customer
