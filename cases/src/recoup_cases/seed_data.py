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
        "email": "dana@example.com",
        "role": "account_owner",
        "scopes": ["cases:read", "cases:act", "customers:read", "metrics:read"],
        "owner_scoped": True,
    },
    "support": {
        "id": "usr_support_priya",
        "display_name": "Priya Shah",
        "email": "priya@example.com",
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
        "email": "lee@example.com",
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
        "email": "sam@example.com",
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
    # The worker reads snapshots and writes state (internal:state) and evaluates the case's
    # pinned policy (policies:read).
    "worker": {
        "id": "svc_worker",
        "display_name": "Recovery worker",
        "role": "service",
        "scopes": ["internal:state", "policies:read"],
        "owner_scoped": False,
    },
    # A Direct API client (CRM sync, product analytics) loading customers, identities and
    # facts; demo/webhooks.py's ingest steps call as it.
    "ingest": {
        "id": "svc_direct_api",
        "display_name": "Direct API client",
        "role": "service",
        "scopes": ["ingest:read", "ingest:write"],
        "owner_scoped": False,
    },
}

# Account owners without a dev token of their own (the mock's `ownerNames`).
OTHER_USERS: list[dict[str, Any]] = [
    {
        "id": "usr_owner_marco",
        "display_name": "Marco Bianchi",
        "email": "marco@example.com",
        "role": "account_owner",
        "scopes": [],
        "owner_scoped": True,
    },
]

# ── Policies ──
LIVE_POLICY_VERSION = "2026-11-28.1"

# Thresholds for the snapshot's derived flags, the same in every segment of the live policy:
# 2+ failed or late payments in 12 months, active users down 30%+ month over month.
FLAG_THRESHOLDS: dict[str, int] = {
    "late_payment_count": 2,
    "late_payment_window_days": 365,
    "usage_decline_pct": 30,
    "usage_window_days": 30,
}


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
                **FLAG_THRESHOLDS,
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
                **FLAG_THRESHOLDS,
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
                **FLAG_THRESHOLDS,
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
    # Daily active users from 60 days ago to yesterday (start, end), and how many days ago
    # the newest usage fact is (more than STALE_AFTER_DAYS_USAGE_DAILY makes it stale).
    usage: tuple[int, int] | None = None
    usage_latest_days_ago: int = 1
    # The CRM account: (plan, annual contract value in cents).
    account: tuple[str, int] | None = None


# Northwind is the demo's hero customer: enterprise, a repeat late payer whose usage is
# falling, and the Stripe customer ID the demo webhooks use.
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
        usage=(150, 50),
        account=("enterprise-annual", 14_400_000),
    ),
    CustomerSeed(
        "brightline",
        "Brightline Health",
        "managed",
        "usr_owner_dana",
        "cus_Qx81BrHl22kd",
        crm="001Bh00000B2",
        late_payments=1,
        usage=(42, 44),
        account=("managed-annual", 4_800_000),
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
        account=("managed-annual", 3_600_000),
    ),
    CustomerSeed(
        "orbital",
        "Orbital Freight",
        "enterprise",
        "usr_owner_marco",
        "cus_Qx81OrFr08qq",
        crm="001Of00000E5",
        usage=(80, 78),
        usage_latest_days_ago=6,  # the product feed stopped: stale
        account=("enterprise-annual", 9_600_000),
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


def _usage_facts(c: CustomerSeed, now: datetime) -> list[dict[str, Any]]:
    """Daily active users moving linearly from `usage[0]` (60 days ago) to `usage[1]`, with
    a dip every weekend."""
    if c.usage is None:
        return []
    start, end = c.usage
    rows = []
    for days_ago in range(60, c.usage_latest_days_ago - 1, -1):
        progress = (60 - days_ago) / 59
        users = start + (end - start) * progress
        if days_ago % 7 in (2, 3):  # a quieter "weekend"
            users *= 0.6
        as_of = (now - timedelta(days=days_ago)).replace(hour=23, minute=0, second=0, microsecond=0)
        rows.append(
            {
                "fact_type": "usage_daily",
                "schema_version": 1,
                "as_of": as_of,
                "value": {
                    "active_users": round(users),
                    "last_login_at": (as_of - timedelta(hours=1, minutes=12)).isoformat(),
                },
                "source": "product",
                "source_ref": f"usage_seed_{c.key}_{days_ago}",
            }
        )
    return rows


def facts_for(c: CustomerSeed, now: datetime) -> list[dict[str, Any]]:
    """Fact rows (without IDs) for a seeded customer: late payments, a support fact, and for
    some daily usage and the CRM account."""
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
    rows.extend(_usage_facts(c, now))
    if c.account:
        plan, contract_value = c.account
        rows.append(
            {
                "fact_type": "account",
                "schema_version": 1,
                "as_of": now - timedelta(days=10),
                "value": {
                    "plan": plan,
                    "contract_value": contract_value,
                    "currency": "usd",
                    "renewal_date": (now + timedelta(days=120)).date().isoformat(),
                },
                "source": "crm",
                "source_ref": f"acct_seed_{c.key}",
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


# ── Unmatched queue (the mock's `unmatched`, less the roster row the sample CSV adds) ──
def unmatched_records(now: datetime) -> list[dict[str, Any]]:
    """Open unmatched records. `case_invoice` names the seeded case a record opened."""
    acme_at = now - timedelta(days=0.8)
    ticket_at = now - timedelta(days=1.5)
    return [
        {
            "case_invoice": "in_1QXi44AcLb00zz",
            "source": "stripe",
            "record_kind": "event",
            "candidate_keys": {
                "stripe_customer_id": "cus_Qx99ZzUnknown",
                "email_domain": "acme-labs.io",
            },
            "summary": "Stripe invoice.payment_failed for $480.00",
            "payload": {
                "provider": "stripe",
                "type": "payment_failed",
                "invoice_id": "in_1QXi44AcLb00zz",
                "provider_customer_id": "cus_Qx99ZzUnknown",
                "amount_due": 48_000,
                "currency": "usd",
                "metadata": {"email_domain": "acme-labs.io"},
            },
            "created_at": acme_at,
        },
        {
            "case_invoice": None,
            "source": "zendesk",
            "record_kind": "fact",
            "candidate_keys": {"zendesk_org_id": "zd_org_88123"},
            "summary": "Billing ticket opened (category: billing_complaint)",
            "payload": {
                "match": {"source": "zendesk", "id_type": "org", "external_id": "zd_org_88123"},
                "fact_type": "support",
                "schema_version": 1,
                "as_of": ticket_at.isoformat(),
                "value": {
                    "open_billing_ticket": True,
                    "category": "billing_complaint",
                    "opened_at": ticket_at.isoformat(),
                },
                "source": "zendesk",
                "source_ref": "zd_ticket_48390",
            },
            "created_at": ticket_at,
        },
    ]


# ── Cases (the mock's `caseSeeds`) ──
@dataclass(frozen=True)
class NextStepSeed:
    type: str
    in_hours: float
    description: str


@dataclass(frozen=True)
class CaseSeed:
    customer: str  # CustomerSeed.key
    kind: str
    amount: int  # minor units, USD
    age_days: float
    state: str
    mode: str | None
    access: str
    attempts: int
    invoice: str
    reason: str | None = None
    resolution: str | None = None
    next: NextStepSeed | None = None
    flags: tuple[str, ...] = ()
    holdout: bool = False


# Northwind's seeded case uses the contract's example invoice. The live demo's webhooks
# should use a different invoice, or they land on this case (which has no workflow).
CASES: list[CaseSeed] = [
    CaseSeed(
        "northwind",
        "failed_payment",
        1_200_000,
        1.2,
        "active",
        "suspended",
        "full",
        1,
        "in_1QXyZ2NwAnLy7ix",
        reason="owner_outreach",
        next=NextStepSeed("owner_reminder", 50, "Remind Dana if no outreach is logged"),
        flags=("high_value",),
    ),
    CaseSeed(
        "brightline",
        "overdue_invoice",
        340_000,
        6,
        "active",
        "delegated",
        "full",
        2,
        "in_1QXb81BrHl22kd",
        next=NextStepSeed("provider_retry", 20, "Stripe Smart Retry #3"),
        flags=("high_value",),
    ),
    CaseSeed(
        "quillon",
        "failed_payment",
        125_000,
        3,
        "active",
        "suspended",
        "full",
        1,
        "in_1QXc11QuSw91ab",
        reason="support_pause",
        next=NextStepSeed(
            "resume_collection", 96, "Resume when the billing ticket closes, or in 4 days"
        ),
        flags=("open_billing_ticket",),
    ),
    CaseSeed(
        "marlow",
        "failed_payment",
        89_000,
        0.3,
        "active",
        "delegated",
        "full",
        1,
        "in_1QXd52MaFn40cc",
        next=NextStepSeed("provider_retry", 40, "Stripe Smart Retry #2"),
    ),
    CaseSeed(
        "halcyon",
        "failed_payment",
        580_000,
        8,
        "active",
        "suspended",
        "full",
        3,
        "in_1QXe90HaLg55zz",
        reason="support_pause",
        next=NextStepSeed("resume_collection", 30, "Pause ends; resume in managed mode"),
        flags=("open_billing_ticket", "high_value"),
    ),
    CaseSeed(
        "orbital",
        "dispute",
        2_200_000,
        4,
        "active",
        "suspended",
        "full",
        0,
        "in_1QXf33OrFr08qq",
        reason="dispute",
        next=NextStepSeed("close", 24 * 9, "Dispute response due in the Stripe dashboard"),
        flags=("high_value",),
    ),
    CaseSeed(
        "fernway",
        "failed_payment",
        4_900,
        2,
        "active",
        "delegated",
        "full",
        2,
        "in_1QXg71FeSt31mm",
        next=NextStepSeed("provider_retry", 26, "Stripe Smart Retry #3"),
    ),
    CaseSeed(
        "copperleaf",
        "failed_payment",
        9_900,
        9,
        "active",
        "managed",
        "read_only",
        4,
        "in_1QXh02CoBk77pp",
        next=NextStepSeed("access_downgrade", 24 * 12, "Lock access on day 21"),
        flags=("hard_decline",),
    ),
    CaseSeed(
        "acme",
        "failed_payment",
        48_000,
        0.8,
        "active",
        "delegated",
        "full",
        1,
        "in_1QXi44AcLb00zz",
        next=NextStepSeed("provider_retry", 30, "Stripe Smart Retry #2 (cautious default policy)"),
        flags=("provisional_customer",),
    ),
    CaseSeed(
        "juniper",
        "failed_payment",
        2_900,
        5,
        "resolved",
        None,
        "full",
        2,
        "in_1QXj18JuLb12tt",
        resolution="recovered",
    ),
    CaseSeed(
        "pinecrest",
        "failed_payment",
        7_900,
        26,
        "resolved",
        None,
        "locked",
        4,
        "in_1QXk77PiDn64rr",
        resolution="account_suspended",
        holdout=True,
    ),
]

SYSTEM_ACTOR = {"type": "workflow", "id": "recovery-worker", "display_name": "Recovery workflow"}
POLICY_ACTOR = {
    "type": "policy",
    "id": LIVE_POLICY_VERSION,
    "display_name": f"Policy {LIVE_POLICY_VERSION}",
}
GATEWAY_ACTOR = {"type": "service", "id": "svc_gateway", "display_name": "Event gateway"}

OWNER_NAMES: dict[str, str] = {
    u["id"]: u["display_name"]
    for u in [*PERSONAS.values(), *OTHER_USERS]
    if u["role"] == "account_owner"
}


def timeline_for(
    s: CaseSeed, opened: datetime, owner_id: str | None, segment: str
) -> list[dict[str, Any]]:
    """Timeline rows (without IDs or case ID) for a seeded case, as the mock builds them."""
    rows: list[dict[str, Any]] = []

    def t(at: datetime, type_: str, summary: str, actor: dict, data: dict | None = None) -> None:
        rows.append({"at": at, "type": type_, "summary": summary, "actor": actor, "data": data})

    second = timedelta(seconds=1)
    if s.kind == "dispute":
        event, summary = "dispute_opened", "Chargeback opened in Stripe (product_not_received)"
    elif s.kind == "overdue_invoice":
        event, summary = "invoice_overdue", "Invoice 15 days past due"
    else:
        event, summary = "payment_failed", "Card payment failed: insufficient_funds"
    t(opened, event, summary, GATEWAY_ACTOR)
    holdout = " (holdout)" if s.holdout else ""
    t(
        opened + second,
        "case_opened",
        f"Case opened under policy {LIVE_POLICY_VERSION}{holdout}",
        SYSTEM_ACTOR,
    )
    start_mode = "suspended" if s.reason == "owner_outreach" else (s.mode or "delegated")
    because = f" ({s.reason.replace('_', ' ')})" if s.reason else ""
    t(
        opened + 2 * second,
        "mode_changed",
        f"Mode set to {start_mode}{because}",
        POLICY_ACTOR,
        {"mode": start_mode},
    )
    if owner_id and segment != "self_serve":
        t(
            opened + timedelta(minutes=1),
            "owner_alerted",
            f"{OWNER_NAMES.get(owner_id, owner_id)} alerted in Slack and a CRM task was created",
            SYSTEM_ACTOR,
        )
    if "open_billing_ticket" in s.flags:
        t(
            opened + timedelta(seconds=90),
            "action_recorded",
            "Collection paused: open billing ticket",
            POLICY_ACTOR,
        )
    if "provisional_customer" in s.flags:
        t(
            opened + timedelta(milliseconds=1500),
            "case_opened",
            "No customer matched cus_Qx99ZzUnknown; opened under a provisional customer",
            SYSTEM_ACTOR,
        )
    if s.mode in ("delegated", "managed"):
        t(
            opened + timedelta(hours=12),
            "notice_sent",
            "Payment failed email sent with card update link",
            SYSTEM_ACTOR,
        )
    if s.access in ("read_only", "locked"):
        t(
            opened + timedelta(days=7),
            "access_changed",
            "Access set to read-only (day 7)",
            POLICY_ACTOR,
            {"access_stage": "read_only"},
        )
    if s.access == "locked":
        t(
            opened + timedelta(days=21),
            "access_changed",
            "Access locked (day 21)",
            POLICY_ACTOR,
            {"access_stage": "locked"},
        )
    if s.resolution == "recovered":
        t(
            opened + timedelta(days=3),
            "payment_succeeded",
            "Payment succeeded on retry #2",
            GATEWAY_ACTOR,
        )
        t(
            opened + timedelta(days=3) + second,
            "case_resolved",
            "Case resolved: recovered",
            SYSTEM_ACTOR,
        )
    if s.resolution == "account_suspended":
        t(
            opened + timedelta(days=3),
            "case_resolved",
            "Case resolved: account suspended after final notice",
            SYSTEM_ACTOR,
        )
    return rows
