# Running the demo

This walks through the demo story end to end on one machine. Every step's
command details and settings are in [`demo/README.md`](../demo/README.md).

## The story

Northwind Traders (`cus_Qx81NwAnLy7ix`) is an enterprise customer owned by
Dana Ortiz. Their $12,000 invoice payment fails. They're a repeat late payer and
their usage is falling.

1. **The payment fails.** A signed Stripe-style webhook reaches the gateway, which
   verifies it and posts it to the Case API. A case opens and its workflow starts.
2. **A duplicate is harmless.** The same event is replayed and comes back
   `duplicate`: no second case, no second workflow.
3. **Policy decides.** The enterprise policy suspends automated collection and
   alerts Dana, with reminder and escalation timers if she stays silent.
4. **Dana acts.** In the console, Dana logs a promise to pay. A promise date past
   the policy limit is rejected immediately by the workflow's validator.
5. **It survives a crash.** Stop the worker, start it again: the case and its
   timers carry on.
6. **New data arrives.** Usage and an open billing ticket are posted through the
   Direct API. The snapshot's flags and hash change, and the workflow notes it.
7. **The customer pays.** A payment-succeeded webhook resolves the case as
   recovered and restores access.
8. **Everything is on the record.** The case timeline and the audit log show who
   did what and why.

## Setup

Requires uv, Docker, the Temporal CLI and Node with pnpm. From the repository root:

```sh
cp .env.example .env                 # sets STRIPE_WEBHOOK_SECRET=whsec_local_demo
echo "DEMO_DAY_SECONDS=10" >> .env    # a policy day lasts 10 seconds
uv sync
docker compose -f deploy/docker-compose.yml up -d
uv run python -m recoup_cases.seed
```

Then, each in its own terminal:

```sh
./deploy/temporal-dev.sh                                       # Temporal, UI on :8233
uv run uvicorn recoup_cases.main:app --port 8000 --reload      # Case API
uv run uvicorn recoup_gateway.main:app --port 8001 --reload    # gateway
uv run python -m recoup_worker                                 # worker
cd console && pnpm dev                                         # console on :3000
```

The console reads `API_BASE_URL` from `console/.env.local`; set it to
`http://localhost:8000` for the real Case API (`http://localhost:4010` is the mock).

To run the Case API and gateway as one process instead, use
`uv run uvicorn combined:app --app-dir deploy --reload` and set
`DEMO_GATEWAY_URL=http://localhost:8000/gateway`.

## Steps

```sh
uv run demo/webhooks.py payment-failed      # 1: open a case for Northwind
uv run demo/webhooks.py replay              # 2: same event ID again -> duplicate
#   3: open the case in the console as Dana and in the Temporal UI
#   4: log a promise to pay in the console (or: uv run demo/webhooks.py promise-to-pay)
#   5: Ctrl-C the worker, start it again, refresh the case
uv run demo/webhooks.py ingest-usage        # 6: new usage fact, flags and hash change
uv run demo/webhooks.py ingest-ticket       #    an open billing ticket
uv run demo/webhooks.py payment-succeeded   # 7: resolve as recovered
uv run demo/webhooks.py status              # the case's state, mode, access, resolution
```

`uv run demo/webhooks.py story` runs the webhook steps in order on its own.
`--print-curl` prints the signed request instead of sending it.

## Where to look

| What | Where |
| --- | --- |
| Cases, timeline, actions | Console, http://localhost:3000 (switch persona bottom left) |
| Workflow history, timers, Updates | Temporal UI, http://localhost:8233 |
| API docs | http://localhost:8000/docs |
| Audit log | Console, or `GET /v1/audit-events` as `dev-admin` |

## Reset

Stop everything, then `docker compose -f deploy/docker-compose.yml down -v`,
delete `.temporal/dev.db`, and seed again. `uv run demo/webhooks.py reset` forgets
the demo script's current invoice and case.
