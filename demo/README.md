# Demo

Webhook fixtures, a sample CSV customer roster, and scripts for the demo
scenarios. All data here is fake and for test-mode accounts only.

To run the demo live, follow [`RUNBOOK.md`](RUNBOOK.md): start order, what to
click and point at, preparing the demo state, and reset.

## Demo webhooks: `webhooks.py`

Sends the demo story's Stripe-style webhooks, signed the way Stripe signs them,
plus the owner's promise to pay. It needs only `uv` (it uses the workspace's
Python and `httpx`), so there is nothing else to install.

### Before you start

1. Copy `.env.example` to `.env` if you haven't already. It sets
   `STRIPE_WEBHOOK_SECRET=whsec_local_demo`, which the gateway verifies with and
   this script signs with.
2. Run the stack (see the root `README.md`): Postgres, Temporal
   (`./deploy/temporal-dev.sh`), the Case API and gateway, and the worker
   (`uv run python -m recoup_worker`). Seed the database first
   (`uv run python -m recoup_cases.seed`).

The story uses the seeded hero customer, Northwind Analytics
(`cus_Qx81NwAnLy7ix`, owned by Dana Ortiz).

### Steps

Run these from the repository root:

```sh
uv run demo/webhooks.py payment-failed      # 01: opens a case for Northwind ($12,000)
uv run demo/webhooks.py replay              # 02: same event ID again → "duplicate"
uv run demo/webhooks.py promise-to-pay      # 03: Dana logs a promise to pay (backup for the console)
uv run demo/webhooks.py payment-succeeded   # 04: resolves the case as recovered
uv run demo/webhooks.py status              # the case's state, mode, access and resolution
```

Or run all four in order, waiting for the workflow between steps:

```sh
uv run demo/webhooks.py story
```

- Each webhook gets a fresh event ID and `created` time and is signed over the
  exact bytes sent. Signatures are only valid for 5 minutes.
- Everything can be rerun as often as you like on the same database: each
  `payment-failed` (and so each `story`) starts a new story on a fresh invoice,
  which opens a new case. The later steps follow that invoice and case, which
  are kept with the last event in `demo/.state.json` (gitignored). `reset`
  forgets them.
- `--print-curl` (on `payment-failed`, `replay` and `payment-succeeded`) prints
  a signed `curl` command instead of sending, for anyone who wants to see or
  replay the raw request.

### Customer data: the Direct API

Two more steps post facts about the hero customer to the Case API's Direct API
(`POST /v1/ingest/facts`) as a Direct API client (`Bearer dev-ingest`). Each one
shows the customer's snapshot (`snapshot_hash`, derived flags, stale fact
types) before and after:

```sh
uv run demo/webhooks.py ingest-usage        # today's active users (--active-users 48)
uv run demo/webhooks.py ingest-ticket       # an open billing ticket: category, date, link
uv run demo/webhooks.py close-ticket        # the ticket is closed: the flag clears
```

- `ingest-usage` adds a new usage fact every run, so the snapshot hash changes.
  The hero's flags include `repeat_late_payer` and `usage_declining`, each with
  its reason.
- `ingest-ticket` adds an open billing ticket, so the flags gain
  `open_billing_ticket`. Ticket text is never sent or stored. The ticket stays
  open, so the customer's next case starts held for it; `close-ticket` posts a
  newer, closed support fact that clears the flag.
- If the customer has an open case (run `payment-failed` first), the case's
  `flags` are updated and its workflow gets a `facts_changed` signal. The
  workflow then writes a `facts_changed` entry with the new flags to the case
  timeline.
- Each case also gets an advisory recommendation when it opens, and a new one
  (with the new `snapshot_hash`) after each ingest that changes the snapshot:
  `GET /v1/cases/<id>/recommendations`, or the "AI suggestion" card in the
  console, where the owner can accept or override it. Without `LLM_PROVIDER`
  and a key it uses rules and says so. For the stale-data case, run the story
  for Orbital Freight, whose usage feed stopped:
  `DEMO_CUSTOMER_ID=cus_Qx81OrFr08qq uv run demo/webhooks.py payment-failed`.
- The facts appear on the customer's page in the console
  (`/customers/<id>`, linked from the case page).

### Settings

| Variable | Default | |
| --- | --- | --- |
| `DEMO_GATEWAY_URL` | `http://localhost:8001` | Use `http://localhost:8000/gateway` with `deploy/combined.py` |
| `CASE_API_BASE_URL` | `http://localhost:8000` | Also read from `.env` |
| `STRIPE_WEBHOOK_SECRET` | from `.env` | Must match the gateway's |
| `DEMO_INVOICE_ID` | a fresh one per story | Pins the invoice (then a rerun lands on the existing case) |
| `DEMO_CUSTOMER_ID` | `cus_Qx81NwAnLy7ix` | The hero customer |
| `DEMO_AMOUNT_DUE` | `1200000` | In cents |

The payloads come from `fixtures/` and look like real test-mode Stripe invoice
events.
