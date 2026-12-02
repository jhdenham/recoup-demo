"""Seed data for the case store, translated from `console/mock/seed.ts`.

Keep this in step with the mock so the console looks the same against the real API.
Everything here is fictional. Times are relative to "now", as in the mock.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

# ── Personas (dev tokens: "Bearer dev-<persona>") ──
PERSONAS: dict[str, dict[str, Any]] = {
    "owner": {
        "id": "usr_owner_dana",
        "display_name": "Dana Ortiz",
        "role": "account_owner",
        "scopes": ["cases:read", "cases:act", "customers:read", "metrics:read"],
        "owner_scoped": True,
    },
    "support": {
        "id": "usr_support_priya",
        "display_name": "Priya Shah",
        "role": "support_agent",
        "scopes": [
            "cases:read",
            "cases:act",
            "customers:read",
            "ingest:read",
            "ingest:write",
            "audit:read",
        ],
        "owner_scoped": False,
    },
    "finance": {
        "id": "usr_finance_lee",
        "display_name": "Lee Chen",
        "role": "finance",
        "scopes": [
            "cases:read",
            "cases:write_off",
            "customers:read",
            "policies:read",
            "policies:write",
            "audit:read",
            "metrics:read",
        ],
        "owner_scoped": False,
    },
    "admin": {
        "id": "usr_admin_sam",
        "display_name": "Sam Rivera",
        "role": "admin",
        "scopes": [
            "cases:read",
            "cases:act",
            "cases:write_off",
            "customers:read",
            "customers:write",
            "ingest:read",
            "ingest:write",
            "ingest:admin",
            "policies:read",
            "policies:write",
            "policies:publish",
            "audit:read",
            "metrics:read",
            "webhooks:manage",
        ],
        "owner_scoped": False,
    },
    # Service personas (not in the mock): the gateway posts events, the worker writes state.
    "gateway": {
        "id": "svc_gateway",
        "display_name": "Event gateway",
        "role": "service",
        "scopes": ["internal:events"],
        "owner_scoped": False,
    },
    "worker": {
        "id": "svc_worker",
        "display_name": "Recovery worker",
        "role": "service",
        "scopes": ["internal:state"],
        "owner_scoped": False,
    },
}

# Account owners without a dev token of their own (the mock's `ownerNames`).
OTHER_USERS: list[dict[str, Any]] = [
    {
        "id": "usr_owner_marco",
        "display_name": "Marco Bianchi",
        "role": "account_owner",
        "scopes": [],
        "owner_scoped": True,
    },
]

# ── Policies ──
LIVE_POLICY_VERSION = "2026-11-28.1"


def live_policy(now: datetime) -> dict[str, Any]:
    """The first published policy version, in the contract's `Policy` shape."""
    return {
        "version": LIVE_POLICY_VERSION,
        "status": "live",
        "notes": "Enterprise owners get 14 days for a promise to pay.",
        "created_by": "usr_finance_lee",
        "created_at": now - timedelta(days=4),
        "published_at": now - timedelta(days=4) + timedelta(hours=6),
        "default_segment": "managed",
        "segments": {
            "self_serve": {
                "start_mode": "delegated",
                "grace_days": 7,
                "retry_schedule_days": [1, 3, 5, 7],
                "access_stages": [
                    {"stage": "read_only", "after_days": 7},
                    {"stage": "locked", "after_days": 21},
                ],
                "owner_outreach": False,
                "owner_silence_days": 1,
                "max_promise_days": 0,
                "pause_on_open_billing_ticket": True,
                "high_value_threshold": 0,
            },
            "managed": {
                "start_mode": "delegated",
                "grace_days": 14,
                "retry_schedule_days": [2, 5, 9, 14],
                "access_stages": [
                    {"stage": "read_only", "after_days": 21},
                    {"stage": "locked", "after_days": 45},
                ],
                "owner_outreach": True,
                "owner_silence_days": 5,
                "max_promise_days": 10,
                "pause_on_open_billing_ticket": True,
                "high_value_threshold": 300000,
            },
            "enterprise": {
                "start_mode": "suspended",
                "grace_days": 30,
                "retry_schedule_days": [7, 14, 21],
                "access_stages": [{"stage": "read_only", "after_days": 60}],
                "owner_outreach": True,
                "owner_silence_days": 3,
                "max_promise_days": 14,
                "pause_on_open_billing_ticket": True,
                "high_value_threshold": 500000,
            },
        },
    }


# The policy is published by an admin (the mock doesn't record who published it).
POLICY_PUBLISHED_BY = "usr_admin_sam"


# ── Customers, identities, facts ──
@dataclass(frozen=True)
class CustomerSeed:
    key: str
    name: str
    segment: str
    owner: str | None
    stripe: str
    crm: str | None = None
    status: str = "active"
    late_payments: int = 0
    open_ticket: str | None = None


# Northwind is the demo's hero customer: enterprise, a repeat late payer, and the Stripe
# customer ID the Bruno webhook payloads use.
HERO_CUSTOMER_KEY = "northwind"
HERO_STRIPE_CUSTOMER_ID = "cus_Qx81NwAnLy7ix"

CUSTOMERS: list[CustomerSeed] = [
    CustomerSeed(
        "northwind",
        "Northwind Analytics",
        "enterprise",
        "usr_owner_dana",
        HERO_STRIPE_CUSTOMER_ID,
        crm="001Nw00000A1",
        late_payments=3,
    ),
    CustomerSeed(
        "brightline",
        "Brightline Health",
        "managed",
        "usr_owner_dana",
        "cus_Qx81BrHl22kd",
        crm="001Bh00000B2",
        late_payments=1,
    ),
    CustomerSeed(
        "quillon",
        "Quillon Software",
        "managed",
        "usr_owner_dana",
        "cus_Qx81QuSw91ab",
        crm="001Qs00000C3",
        open_ticket="https://support.example.com/tickets/48213",
    ),
    CustomerSeed(
        "halcyon",
        "Halcyon Logistics",
        "managed",
        "usr_owner_marco",
        "cus_Qx81HaLg55zz",
        crm="001Hl00000D4",
        open_ticket="https://support.example.com/tickets/48190",
    ),
    CustomerSeed(
        "orbital",
        "Orbital Freight",
        "enterprise",
        "usr_owner_marco",
        "cus_Qx81OrFr08qq",
        crm="001Of00000E5",
    ),
    CustomerSeed("fernway", "Fernway Studio", "self_serve", None, "cus_Qx81FeSt31mm"),
    CustomerSeed(
        "copperleaf",
        "Copperleaf Bakery Co",
        "self_serve",
        None,
        "cus_Qx81CoBk77pp",
        late_payments=2,
    ),
    CustomerSeed("juniper", "Juniper Labs", "self_serve", None, "cus_Qx81JuLb12tt"),
    CustomerSeed(
        "pinecrest",
        "Pinecrest Dental",
        "self_serve",
        None,
        "cus_Qx81PiDn64rr",
        late_payments=4,
    ),
    CustomerSeed(
        "marlow",
        "Marlow & Finch",
        "managed",
        "usr_owner_dana",
        "cus_Qx81MaFn40cc",
        crm="001Mf00000F6",
    ),
    CustomerSeed(
        "acme",
        "acme-labs.io (provisional)",
        "managed",
        None,
        "cus_Qx99ZzUnknown",
        status="provisional",
    ),
]


def identities_for(c: CustomerSeed) -> list[dict[str, Any]]:
    """Identity rows (without IDs) for a seeded customer."""
    rows = [
        {
            "source": "stripe",
            "id_type": "customer",
            "external_id": c.stripe,
            "linked_by": "rule" if c.status == "provisional" else "import",
        }
    ]
    if c.crm:
        rows.append(
            {"source": "crm", "id_type": "account", "external_id": c.crm, "linked_by": "import"}
        )
    return rows


def facts_for(c: CustomerSeed, now: datetime) -> list[dict[str, Any]]:
    """Fact rows (without IDs) for a seeded customer: late payments and a support fact."""
    rows: list[dict[str, Any]] = [
        {
            "fact_type": "payment",
            "schema_version": 1,
            "as_of": now - timedelta(days=40 + i * 60),
            "value": {
                "event": "paid_late",
                "amount": 100000,
                "currency": "usd",
                "days_late": 6 + i * 3,
            },
            "source": "stripe",
            "source_ref": f"ch_seed_{c.key}_{i}",
        }
        for i in range(c.late_payments)
    ]
    if c.open_ticket:
        support = {
            "open_billing_ticket": True,
            "category": "billing_complaint",
            "ticket_url": c.open_ticket,
            "opened_at": (now - timedelta(days=4)).isoformat(),
        }
    else:
        support = {"open_billing_ticket": False}
    rows.append(
        {
            "fact_type": "support",
            "schema_version": 1,
            "as_of": now - timedelta(days=2),
            "value": support,
            "source": "zendesk" if c.open_ticket else "csv",
            "source_ref": f"sup_seed_{c.key}",
        }
    )
    return rows


# ── Mapping rules ──
# A Stripe customer's `metadata.crm_account_id` matches the customer's CRM account ID.
MAPPING_RULES: list[dict[str, Any]] = [
    {
        "source": "stripe",
        "field_path": "metadata.crm_account_id",
        "id_type": "account",
        "priority": 10,
        "active": True,
    },
]
