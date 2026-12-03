# Running the demo

The step-by-step runbook (start order, what to click, what to point at in the Temporal UI,
reset and preparation, timings) is [`demo/RUNBOOK.md`](../demo/RUNBOOK.md). The demo
script's commands and settings are in [`demo/README.md`](../demo/README.md). This page is
the story in one place.

## The story

Northwind Analytics (`cus_Qx81NwAnLy7ix`) is an enterprise customer owned by Dana Ortiz.
Their $12,000 invoice payment fails. They're a repeat late payer and their usage is
falling.

1. **The payment fails.** A signed Stripe-style webhook reaches the gateway, which verifies
   it and posts it to the Case API. A case opens and its workflow starts.
2. **Policy decides.** The enterprise policy suspends automated collection and alerts Dana,
   with reminder and escalation timers if she stays silent. An advisory AI suggestion cites
   the customer's facts.
3. **A duplicate is harmless.** The same event is replayed and comes back `duplicate`: no
   second case, no second workflow.
4. **Dana acts.** In the console, Dana logs a promise to pay. A promise date past the policy
   limit is rejected immediately by the workflow's Update validator; a valid one sets a
   durable timer.
5. **It survives a crash.** Stop the worker, start it again: the case and its timers carry
   on.
6. **New data arrives.** Usage and an open billing ticket are posted through the Direct API.
   The snapshot's flags and hash change, the workflow notes it, and the suggestion is
   reassessed. A customer whose usage feed has gone stale gets a rules-only suggestion that
   says why.
7. **The customer pays.** A payment-succeeded webhook resolves the case as recovered and
   restores access.
8. **Everything is on the record.** The case timeline, action history and audit log show
   who did what and why.

## Where to look

| What | Where |
| --- | --- |
| Cases, timeline, actions, AI suggestion | Console, http://localhost:3000 (switch persona bottom left) |
| Customer facts by source | Console, the customer page (linked from the case) |
| Workflow history, timers, Updates, workers | Temporal UI, http://localhost:8233 |
| API docs | http://localhost:8000/docs |
| Audit log | `GET /v1/audit-events` as `dev-admin` (no console page yet) |
