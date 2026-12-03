"""Drive the demo story with signed, Stripe-style webhooks.

    uv run demo/webhooks.py story               # all four steps
    uv run demo/webhooks.py payment-failed      # or one step at a time (a new case each run)
    uv run demo/webhooks.py replay
    uv run demo/webhooks.py promise-to-pay
    uv run demo/webhooks.py payment-succeeded
    uv run demo/webhooks.py status
    uv run demo/webhooks.py ingest-usage        # Direct API: a usage fact (changes the snapshot)
    uv run demo/webhooks.py ingest-ticket       # Direct API: an open billing ticket
    uv run demo/webhooks.py close-ticket        # Direct API: the ticket is closed (flag clears)

Webhooks are signed the way Stripe signs them: `Stripe-Signature: t=<unix>,v1=<hex>`, where
the hex is an HMAC-SHA256 of `"<t>.<raw body>"` with the webhook secret. The last event,
invoice and case are kept in `demo/.state.json` (gitignored) so steps can run one at a time.

The ingest steps post facts to the Case API's Direct API (`POST /v1/ingest/facts`) as a
Direct API client, and show the customer's snapshot hash and flags before and after.

Settings (environment, or `.env` for the secret and Case API URL):
  STRIPE_WEBHOOK_SECRET   signing secret, the same one the gateway uses (whsec_local_demo)
  CASE_API_BASE_URL       Case API, default http://localhost:8000
  DEMO_GATEWAY_URL        gateway, default http://localhost:8001
                          (combined mode: http://localhost:8000/gateway)
  DEMO_INVOICE_ID         pin the invoice; default a fresh test-mode ID per payment-failed
  DEMO_CUSTOMER_ID        Stripe customer, default the seeded hero (Northwind)
  DEMO_AMOUNT_DUE         in cents, default 1200000 ($12,000.00)
"""

import argparse
import copy
import hashlib
import hmac
import json
import os
import secrets
import shlex
import string
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from recoup_shared.settings import Settings

DEMO_DIR = Path(__file__).resolve().parent
FIXTURES = DEMO_DIR / "fixtures"
STATE_FILE = DEMO_DIR / ".state.json"

HERO_CUSTOMER_ID = "cus_Qx81NwAnLy7ix"
OWNER_TOKEN = "dev-owner"  # Dana Ortiz, the hero customer's account owner
VIEWER_TOKEN = "dev-admin"
INGEST_TOKEN = "dev-ingest"  # a Direct API client (ingest:write)


# ───────────────────────── config and state ─────────────────────────


@dataclass
class Config:
    gateway_url: str
    case_api_url: str
    secret: str
    invoice_id: str | None  # None: a fresh invoice for every story
    customer_id: str
    amount_due: int

    @classmethod
    def load(cls) -> "Config":
        settings = Settings()
        return cls(
            gateway_url=os.environ.get("DEMO_GATEWAY_URL", "http://localhost:8001").rstrip("/"),
            case_api_url=settings.case_api_base_url.rstrip("/"),
            secret=settings.stripe_webhook_secret,
            invoice_id=os.environ.get("DEMO_INVOICE_ID") or None,
            customer_id=os.environ.get("DEMO_CUSTOMER_ID", HERO_CUSTOMER_ID),
            amount_due=int(os.environ.get("DEMO_AMOUNT_DUE", "1200000")),
        )


def load_state() -> dict[str, Any]:
    try:
        return json.loads(STATE_FILE.read_text())
    except (FileNotFoundError, ValueError):
        return {}


def save_state(state: dict[str, Any]) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2) + "\n")


# ───────────────────────── Stripe-style events ─────────────────────────


def stripe_id(prefix: str) -> str:
    """A test-mode-looking Stripe ID, e.g. `evt_1Qb...`."""
    alphabet = string.ascii_letters + string.digits
    return f"{prefix}_1Q" + "".join(secrets.choice(alphabet) for _ in range(22))


def build_event(
    fixture: str, *, invoice_id: str, customer_id: str, amount_due: int, now: int
) -> dict[str, Any]:
    """A fixture with a fresh event ID, `created` set to now, and the story's invoice."""
    event = copy.deepcopy(json.loads((FIXTURES / f"{fixture}.json").read_text()))
    event["id"] = stripe_id("evt")
    event["created"] = now
    invoice = event["data"]["object"]
    invoice["id"] = invoice_id
    invoice["customer"] = customer_id
    invoice["amount_due"] = amount_due
    invoice["total"] = amount_due
    if invoice.get("paid"):
        invoice["amount_paid"] = amount_due
    else:
        invoice["amount_remaining"] = amount_due
    return event


def sign(raw: bytes, secret: str, timestamp: int) -> str:
    """The `Stripe-Signature` header for these exact body bytes."""
    digest = hmac.new(secret.encode(), f"{timestamp}.".encode() + raw, hashlib.sha256)
    return f"t={timestamp},v1={digest.hexdigest()}"


def curl_command(url: str, raw: bytes, signature: str) -> str:
    return " \\\n  ".join(
        [
            f"curl -sS -X POST {shlex.quote(url)}",
            "-H 'Content-Type: application/json'",
            f"-H {shlex.quote('Stripe-Signature: ' + signature)}",
            f"--data-binary {shlex.quote(raw.decode())}",
        ]
    )


# ───────────────────────── steps ─────────────────────────


class StepFailed(Exception):
    pass


def show(title: str, response: httpx.Response) -> Any:
    try:
        body: Any = response.json()
    except ValueError:
        body = response.text
    print(f"\n── {title}: {response.status_code}")
    print(json.dumps(body, indent=2) if not isinstance(body, str) else body)
    if not response.is_success:
        raise StepFailed(f"{title} failed with {response.status_code}")
    return body


def send_webhook(
    cfg: Config, state: dict[str, Any], raw: bytes, title: str, *, print_curl: bool
) -> Any:
    if not cfg.secret:
        raise StepFailed("STRIPE_WEBHOOK_SECRET isn't set (use whsec_local_demo, as in .env)")
    url = f"{cfg.gateway_url}/webhooks/stripe"
    signature = sign(raw, cfg.secret, int(time.time()))
    if print_curl:
        print(f"\n── {title} (valid for 5 minutes)\n{curl_command(url, raw, signature)}")
        return None
    response = httpx.post(
        url,
        content=raw,
        headers={"Content-Type": "application/json", "Stripe-Signature": signature},
        timeout=15,
    )
    body = show(title, response)
    case_id = (body.get("result") or {}).get("case_id") if isinstance(body, dict) else None
    if case_id:
        state["case_id"] = case_id
    return body


def payment_failed(cfg: Config, state: dict[str, Any], *, print_curl: bool = False) -> None:
    """Start a new story: a fresh invoice (unless DEMO_INVOICE_ID pins one), so every run
    opens a new case. The later steps follow the stored invoice and case."""
    invoice_id = cfg.invoice_id or stripe_id("in")
    if not print_curl:
        state.clear()
        state["invoice_id"] = invoice_id
    event = build_event(
        "invoice.payment_failed",
        invoice_id=invoice_id,
        customer_id=cfg.customer_id,
        amount_due=cfg.amount_due,
        now=int(time.time()),
    )
    raw = json.dumps(event, indent=2).encode()
    if not print_curl:
        state["last_event"] = raw.decode()
    send_webhook(cfg, state, raw, f"payment failed ({event['id']})", print_curl=print_curl)


def replay(cfg: Config, state: dict[str, Any], *, print_curl: bool = False) -> None:
    if "last_event" not in state:
        raise StepFailed("Nothing to replay yet: run payment-failed first")
    raw = state["last_event"].encode()
    event_id = json.loads(raw)["id"]
    send_webhook(cfg, state, raw, f"same event again ({event_id})", print_curl=print_curl)


def promise_to_pay(cfg: Config, state: dict[str, Any], *, days: int = 7) -> None:
    case_id = state.get("case_id")
    if not case_id:
        raise StepFailed("No case yet: run payment-failed first")
    promise_date = (date.today() + timedelta(days=days)).isoformat()
    response = httpx.post(
        f"{cfg.case_api_url}/v1/cases/{case_id}/actions",
        json={
            "type": "log_outcome",
            "outcome": "promise_to_pay",
            "promise_date": promise_date,
            "reason": "CFO confirmed payment by wire next week.",
        },
        headers={
            "Authorization": f"Bearer {OWNER_TOKEN}",
            "Idempotency-Key": f"demo-{uuid.uuid4()}",
        },
        timeout=30,
    )
    show(f"promise to pay by {promise_date} (as {OWNER_TOKEN})", response)


def payment_succeeded(cfg: Config, state: dict[str, Any], *, print_curl: bool = False) -> None:
    invoice_id = state.get("invoice_id") or cfg.invoice_id
    if not invoice_id:
        raise StepFailed("No invoice yet: run payment-failed first")
    event = build_event(
        "invoice.payment_succeeded",
        invoice_id=invoice_id,
        customer_id=cfg.customer_id,
        amount_due=cfg.amount_due,
        now=int(time.time()),
    )
    raw = json.dumps(event, indent=2).encode()
    send_webhook(cfg, state, raw, f"payment succeeded ({event['id']})", print_curl=print_curl)


# ───────────────────────── Direct API ingest ─────────────────────────


def usage_fact(stripe_customer_id: str, active_users: int, now: datetime) -> dict[str, Any]:
    """Today's usage for the customer, from the product's analytics, matched by Stripe ID."""
    return {
        "match": {"source": "stripe", "id_type": "customer", "external_id": stripe_customer_id},
        "fact_type": "usage_daily",
        "as_of": now.isoformat(),
        "value": {
            "active_users": active_users,
            "last_login_at": (now - timedelta(minutes=20)).isoformat(),
        },
        "source": "product",
        "source_ref": f"usage_demo_{uuid.uuid4().hex[:12]}",
    }


def ticket_fact(stripe_customer_id: str, now: datetime, *, is_open: bool = True) -> dict[str, Any]:
    """A billing ticket, open or closed: category, date and link only (ticket text is never
    sent). The newest support fact wins, so a closed one clears `open_billing_ticket`."""
    ticket = f"{secrets.randbelow(90000) + 10000}"
    return {
        "match": {"source": "stripe", "id_type": "customer", "external_id": stripe_customer_id},
        "fact_type": "support",
        "as_of": now.isoformat(),
        "value": {
            "open_billing_ticket": is_open,
            "category": "billing_complaint",
            "ticket_url": f"https://support.example.com/tickets/{ticket}",
            "opened_at": now.isoformat(),
        },
        "source": "zendesk",
        "source_ref": f"zd_demo_{ticket}",
    }


def find_customer(cfg: Config) -> str:
    """The Case API's ID for the story's Stripe customer."""
    response = httpx.get(
        f"{cfg.case_api_url}/v1/customers",
        params={"q": cfg.customer_id},
        headers={"Authorization": f"Bearer {VIEWER_TOKEN}"},
        timeout=15,
    )
    if not response.is_success:
        show("find customer", response)
    found = response.json().get("data") or []
    if not found:
        raise StepFailed(f"No customer with Stripe ID {cfg.customer_id}: seed the database first")
    return found[0]["id"]


def snapshot(cfg: Config, customer_id: str) -> dict[str, Any]:
    response = httpx.get(
        f"{cfg.case_api_url}/v1/internal/customers/{customer_id}/snapshot",
        headers={"Authorization": f"Bearer {Settings().worker_api_token}"},
        timeout=15,
    )
    if not response.is_success:
        show("snapshot", response)
    return response.json()


def snapshot_summary(snap: dict[str, Any]) -> str:
    flags = ", ".join(f["name"] for f in snap.get("flags") or []) or "none"
    stale = [t for t, s in (snap.get("staleness") or {}).items() if s.get("stale")]
    return (
        f"snapshot_hash={snap.get('snapshot_hash')}\n   flags: {flags}"
        f"\n   stale: {', '.join(stale) or 'nothing'}"
    )


def ingest_fact(cfg: Config, record: dict[str, Any], title: str) -> None:
    """Post one fact and show what it did to the customer's snapshot."""
    customer_id = find_customer(cfg)
    before = snapshot(cfg, customer_id)
    response = httpx.post(
        f"{cfg.case_api_url}/v1/ingest/facts",
        json={"records": [record]},
        headers={
            "Authorization": f"Bearer {INGEST_TOKEN}",
            "Idempotency-Key": f"demo-{uuid.uuid4()}",
        },
        timeout=30,
    )
    show(title, response)
    after = snapshot(cfg, customer_id)
    print(f"\n   before: {snapshot_summary(before)}")
    print(f"   after:  {snapshot_summary(after)}")
    changed = before.get("snapshot_hash") != after.get("snapshot_hash")
    print(f"\n   snapshot_hash {'changed' if changed else 'unchanged'}")
    for flag in after.get("flags") or []:
        print(f"   · {flag['name']}: {flag['reason']}")


def ingest_usage(cfg: Config, *, active_users: int = 48) -> None:
    now = datetime.now(UTC)
    record = usage_fact(cfg.customer_id, active_users, now)
    ingest_fact(cfg, record, f"usage fact: {active_users} active users today")


def ingest_ticket(cfg: Config) -> None:
    record = ticket_fact(cfg.customer_id, datetime.now(UTC))
    ingest_fact(cfg, record, f"open billing ticket {record['value']['ticket_url']}")


def close_ticket(cfg: Config) -> None:
    """Undo `ingest-ticket`, so the customer's next case isn't held for a billing ticket."""
    record = ticket_fact(cfg.customer_id, datetime.now(UTC), is_open=False)
    ingest_fact(cfg, record, "billing ticket closed")


def get_case(cfg: Config, case_id: str) -> httpx.Response:
    return httpx.get(
        f"{cfg.case_api_url}/v1/cases/{case_id}",
        headers={"Authorization": f"Bearer {VIEWER_TOKEN}"},
        timeout=15,
    )


def status(cfg: Config, state: dict[str, Any]) -> None:
    case_id = state.get("case_id")
    if not case_id:
        raise StepFailed("No case yet: run payment-failed first")
    case = show(f"case {case_id}", get_case(cfg, case_id))
    print(f"\n{case_summary(case)}")


def case_summary(case: dict[str, Any]) -> str:
    return (
        f"state={case.get('state')} mode={case.get('mode')} "
        f"access={case.get('access_stage')} resolution={case.get('resolution')}"
    )


def wait_for(cfg: Config, case_id: str, what: str, done: Any, timeout: float = 30) -> None:
    """Poll the case until `done(case)`; the workflow writes state back asynchronously."""
    print(f"\n   waiting for the workflow: {what} ...", flush=True)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = get_case(cfg, case_id)
        if response.is_success and done(response.json()):
            print(f"   {case_summary(response.json())}")
            return
        time.sleep(1)
    raise StepFailed(f"Timed out waiting for the workflow: {what} (is the worker running?)")


def story(cfg: Config, state: dict[str, Any]) -> None:
    payment_failed(cfg, state)
    case_id = state["case_id"]
    wait_for(cfg, case_id, "case active", lambda c: c["state"] == "active")
    replay(cfg, state)
    promise_to_pay(cfg, state)
    payment_succeeded(cfg, state)
    wait_for(cfg, case_id, "case resolved", lambda c: c["state"] == "resolved")


# ───────────────────────── CLI ─────────────────────────


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Send the demo's signed Stripe-style webhooks.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__.split("\n\n", 2)[2] if __doc__ else None,
    )
    sub = parser.add_subparsers(dest="step", required=True)
    sub.add_parser("payment-failed", help="01: invoice.payment_failed opens a case (new invoice)")
    sub.add_parser("replay", help="02: the same event again; the gateway deduplicates it")
    promise = sub.add_parser("promise-to-pay", help="03: the owner logs a promise to pay")
    promise.add_argument("--days", type=int, default=7, help="promise date, days from today")
    sub.add_parser("payment-succeeded", help="04: invoice.payment_succeeded resolves the case")
    sub.add_parser("status", help="show the story's case")
    sub.add_parser("story", help="run 01-04 in order")
    sub.add_parser("reset", help="forget the stored event, invoice and case")
    usage = sub.add_parser("ingest-usage", help="Direct API: post today's usage for the customer")
    usage.add_argument("--active-users", type=int, default=48, help="today's active users")
    sub.add_parser("ingest-ticket", help="Direct API: post an open billing ticket")
    sub.add_parser("close-ticket", help="Direct API: close the billing ticket (clears the flag)")
    for name in ("payment-failed", "replay", "payment-succeeded"):
        sub.choices[name].add_argument(
            "--print-curl", action="store_true", help="print a signed curl command, don't send"
        )
    args = parser.parse_args(argv)

    cfg = Config.load()
    state = load_state()
    print_curl = getattr(args, "print_curl", False)
    try:
        match args.step:
            case "payment-failed":
                payment_failed(cfg, state, print_curl=print_curl)
            case "replay":
                replay(cfg, state, print_curl=print_curl)
            case "promise-to-pay":
                promise_to_pay(cfg, state, days=args.days)
            case "payment-succeeded":
                payment_succeeded(cfg, state, print_curl=print_curl)
            case "status":
                status(cfg, state)
            case "story":
                story(cfg, state)
            case "ingest-usage":
                ingest_usage(cfg, active_users=args.active_users)
            case "ingest-ticket":
                ingest_ticket(cfg)
            case "close-ticket":
                close_ticket(cfg)
            case "reset":
                state.clear()
                print("Forgot the stored event, invoice and case.")
    except StepFailed as exc:
        print(f"\n✗ {exc}", file=sys.stderr)
        return 1
    except httpx.HTTPError as exc:
        print(f"\n✗ Request failed ({type(exc).__name__}): {exc}", file=sys.stderr)
        print("  Are the Case API and gateway running? See demo/README.md.", file=sys.stderr)
        return 1
    finally:
        save_state(state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
