# Demo runbook

How to run the Recoup demo live: start order, the story beat by beat, what to point at,
and how to rebuild the demo state from nothing. [`docs/demo.md`](../docs/demo.md) has the
story in one page; [`README.md`](README.md) documents `webhooks.py` and its settings.

The live demo starts from a **prepared, lived-in state**, not an empty database: a few
finished cases and workflow runs, a stale-data case and a committed CSV import already
exist. Section 4 builds that state; section 3 is only for starting over.

## 1. Terminals and start order

Run each process in its own terminal, from the repository root, in this order:

| # | Terminal | Command | Ready when |
| --- | --- | --- | --- |
| 1 | Postgres | `docker compose -f deploy/docker-compose.yml up -d` | `docker ps` shows `recoup-postgres-1` |
| 2 | Temporal | `./deploy/temporal-dev.sh` | http://localhost:8233 loads |
| 3 | Case API + gateway | `uv run uvicorn combined:app --app-dir deploy --port 8000` | "Application startup complete"; http://localhost:8000/docs loads |
| 4 | Worker | `uv run python -m recoup_worker` | it stays running (it logs little until there's work) |
| 5 | Console | `cd console && pnpm dev` | http://localhost:3000 loads |
| 6 | Driver | `export DEMO_GATEWAY_URL=http://localhost:8000/gateway` | the demo commands run here |

- Start Temporal before the Case API. The API waits only `TEMPORAL_TIMEOUT_SECONDS` (3s)
  for Temporal at startup.
- In terminal 6, always export `DEMO_GATEWAY_URL`. In combined mode the gateway is mounted
  under `/gateway` on `:8000`; the script's default is `:8001`, the gateway as its own
  process.
- Keep the worker terminal visible: you'll Ctrl-C it live.
- Browser tabs to open beforehand: the console (http://localhost:3000, signed in as **Dana
  Ortiz (owner)** in the bottom-left switcher), the Temporal UI workflow list
  (http://localhost:8233/namespaces/default/workflows), and the API docs
  (http://localhost:8000/docs).

## 2. Required `.env` values

The root `.env` (copied from `.env.example`) must have:

```sh
STRIPE_WEBHOOK_SECRET=whsec_local_demo   # without it the gateway rejects every webhook (400)
DEMO_DAY_SECONDS=60                      # a policy day lasts a minute
```

At 60s a day, Dana is reminded 3 minutes after the case opens and escalated (collection
resumes) after 6, which leaves time to talk through the case before step 4. A promise dated
**tomorrow** is due at 15:00 UTC tomorrow; each real hour until then takes 2.5s, so logged
around 18:00-19:00 UTC (12-1pm CST) its timer fires after about 50s. The worker reads
the setting at startup, and only timers set after a restart use the new value.

Check: `grep -E '^(STRIPE_WEBHOOK_SECRET|DEMO_DAY_SECONDS)=' .env`. The Case API and the
worker read `.env` at startup, so restart them after a change. `OPENAI_API_KEY` and
`LLM_PROVIDER=openai` are optional: with them, recommendations come from the model; without
them (or if the call fails), they come from rules and say so.

## 3. Reset (only to start over)

This wipes all cases, facts and workflow history.

```sh
# stop terminals 2-5 (Ctrl-C), then:
docker compose -f deploy/docker-compose.yml down -v   # drops the Postgres volume
rm -f .temporal/dev.db                                # Temporal's history
docker compose -f deploy/docker-compose.yml up -d
uv run python -m recoup_cases.seed                    # wait a few seconds after `up -d` first
uv run demo/webhooks.py reset                         # forgets demo/.state.json
```

Then start terminals 2-5 again (section 1) and prepare the state (section 4).

The seed has 11 cases with no workflows, and the console says so on their pages: "No
running workflow". Only cases opened by a webhook have a workflow, a live status and an AI
suggestion.

## 4. Prepare the lived-in state (the day before)

With all five processes running, in terminal 6:

```sh
uv run demo/webhooks.py story                                         # a finished Northwind run
DEMO_CUSTOMER_ID=cus_Qx81OrFr08qq uv run demo/webhooks.py payment-failed   # Orbital Freight: stale data
uv run demo/webhooks.py reset
```

- `story` opens a Northwind case, replays the event, logs a promise and pays. The result is
  a **completed** run in the Temporal UI and a resolved, recovered case. Run it twice if you
  want more history.
- The Orbital Freight case stays open. Its usage feed stopped six days ago, so its AI
  suggestion reads "Usage data is 6 days old (limit 3 …), so this uses rules only." Orbital
  belongs to Marco, so Dana can't see it; show it as **Priya Shah (support)**.
- Then the CSV import, in the console as **Priya Shah (support)** or **Sam Rivera
  (admin)**: Import → upload `console/public/sample-roster.csv` → the dry run shows 6 rows, an
  80% match rate and one row error (`smb` isn't a segment) → **Commit import**.

**Before the demo, check:**

- [ ] All five processes are running and the three browser tabs load.
- [ ] `uv run demo/webhooks.py reset` was run (so `replay` can't pick up an old event).
- [ ] Northwind has **no open billing ticket**: if a rehearsal ran `ingest-ticket`, run
      `uv run demo/webhooks.py close-ticket`. Otherwise every new Northwind case starts
      "held for a billing ticket", and Dana isn't alerted.
- [ ] The console is signed in as Dana Ortiz.
- [ ] Remember the order: promise → kill/restart the worker → **wait for the promise timer**
      → ingest → pay straight away.

## 5. The live story

Each step gives the command or click, what to point at, and the point to make. Steps 1-7
run on one new Northwind case. `payment-failed` opens a fresh invoice each time, so the
existing data never gets in the way.

**1. The payment fails.**
`uv run demo/webhooks.py payment-failed`
- The response: `accepted`, `case_created: true`, `matched_by: identity`.
- Console → Cases: the new Northwind case ($12,000, enterprise). Open it. The blue bar
  "Following the workflow" means the page refreshes itself every 4s.
- Point: the gateway verified the Stripe signature and normalized the event. Only the Case
  API talks to Temporal; it signal-with-started workflow `recovery-stripe-<invoice>`.

**2. The policy decides.** On the case page:
- Mode **Suspended · owner outreach**, access **Full**, flags *Repeat late payer, Usage
  declining, High value*. Timeline: "Recovery started suspended under policy 2026-11-28.1",
  then "Dana Ortiz alerted by email".
- Next step: "Remind Dana Ortiz if no outreach is logged" (`owner_silence_days` = 3 → 3 minutes).
  **Log the promise (step 4) within about 6 minutes of `payment-failed`.** After that the
  policy escalates to finance, switches to managed and starts charging, and the promise
  arrives in the middle of that.
- AI suggestion card: the recommendation and its reasons, which cite facts with dates.
  Advisory only; **Accept** / **Override** are recorded.
- Temporal UI: open the workflow. The Timeline tab shows `get_snapshot`, `evaluate_policy`,
  `notify_owner`, `write_state` and `assess_case`. Point: every bit of I/O is an activity;
  the workflow code is deterministic, and the policy came from the database, pinned to the
  case.

**3. A duplicate is harmless.**
`uv run demo/webhooks.py replay`
- Response `"status": "duplicate"`. Same case, no second workflow (the Temporal list still
  shows one run for this invoice).

**4. Dana logs a promise to pay.** In the console, Take an action → **Log outcome** →
Promise to pay:
- First enter a date **more than 14 days out** with any reason → red "Validation failed:
  Policy 2026-11-28.1 allows at most 14 days for the enterprise segment". Point: the
  workflow's Update **validator** rejected it before anything was recorded in history.
- Then change the date to **tomorrow** (the form defaults to 7 days out, which would be a
  7-minute wait) → "Applied by the workflow (Update)". Mode becomes **Suspended · promise to
  pay**, and the next step is "Resume collection in managed mode if <date> passes unpaid",
  about 50s from now.
- Temporal UI → Event History: `WorkflowExecutionUpdateAccepted/Completed`, then
  `TimerStarted`. Point: a durable timer, not a cron job.
- Fallback: `uv run demo/webhooks.py promise-to-pay --days 1` does the same as Dana.

**5. Kill the worker. You have about 50s from the promise.**
- In terminal 4, press **Ctrl-C**. The console still loads (the Case API reads the store),
  and the Temporal UI still shows the workflow Running, with its timer pending.
- Wait 10-15s, then start it again: `uv run python -m recoup_worker`.
- Temporal UI → the **Workers** tab shows two workers over the run. If an activity was in
  flight when you killed the worker, the Timeline shows it retried after the restart. When
  the promise date passes (about 50s), the timer fires on the new worker: the timeline says
  "Promise to pay … passed unpaid: switched from suspended to managed and charging now",
  then the fake provider declines the charge. Point: state and timers live in Temporal, not
  in the worker.
- **Wait for the timer to fire before step 6.** Step 6 opens a billing ticket, and a
  promise timer that fires while a ticket is open still switches to managed and charges
  (RECO-27), which contradicts the policy you just described. Once the case is in managed
  mode, the policy's next retry charge comes a few minutes later, so do steps 6 and 7
  together.

**6. New data arrives (the data pipeline). Only after the promise timer has fired.**
`uv run demo/webhooks.py ingest-usage`, then `uv run demo/webhooks.py ingest-ticket`
(if you're short on time, skip `ingest-ticket` on the live case: `ingest-usage` already
shows the hash and the reassessment)
- Each prints the snapshot hash before and after, the flags and the staleness. The ticket
  adds `open_billing_ticket` (category, date and link only; ticket text is never sent).
- Case timeline: "Customer facts changed …; flags now …", then a new "Recommendation …" with
  a new snapshot hash. The older suggestion shows as superseded.
- Click the customer name → the customer page: the fact history by source (Product usage,
  Zendesk support, CSV roster, CRM account), each with its `as_of` date, append-only. Point:
  sources → matched to one customer → dated facts → derived flags → snapshot → assessment
  that cites them.
- Stale data: switch to **Priya Shah (support)** and open the Orbital Freight case. Its
  suggestion is labeled **Rules**, with "Usage data is 6 days old … so this uses rules
  only." Switch back to Dana.

**7. The customer pays. Straight after step 6.**
`uv run demo/webhooks.py payment-succeeded`
- The case becomes **Resolved · Recovered**, access Full; the workflow completes (Temporal
  list: Completed).

**8. Everything is on the record.**
- The case timeline and action history (who, what, why, and the Update ID in
  `temporal_ref`).
- The audit log has no console page yet. Use http://localhost:8000/docs → `GET
  /v1/audit-events` (Authorize with `dev-admin`), or
  `curl -s localhost:8000/v1/audit-events -H 'Authorization: Bearer dev-admin'`.

**After the demo or a rehearsal:** `uv run demo/webhooks.py close-ticket` (step 6 opened a
billing ticket on Northwind) and `uv run demo/webhooks.py reset`.

## 6. If something goes wrong

| Symptom | Fix |
| --- | --- |
| `payment-failed` returns 400 `invalid_signature` | `STRIPE_WEBHOOK_SECRET` is missing from `.env`, or the Case API was started before it was added; restart terminal 3 |
| `Request failed (ConnectError)` | Wrong gateway URL: `export DEMO_GATEWAY_URL=http://localhost:8000/gateway` |
| The case stays `pending_start`, or the page says "no running workflow, or Temporal unreachable" | Temporal or the worker is down; check terminals 2 and 4. Start Temporal before the Case API |
| A new Northwind case starts "Held until the billing ticket closes" | A leftover ticket from a rehearsal: `close-ticket`, then `payment-failed` again |
| An action returns 409 `workflow_not_running` | The case has no workflow (seeded) or is resolved; use a case opened by `payment-failed` |
| `replay` says "Nothing to replay yet" | Run `payment-failed` first (or don't run `reset` between them) |
| The AI suggestion says Rules on Northwind | The model call failed or `LLM_PROVIDER`/`OPENAI_API_KEY` are blank; the fallback is working as designed |
| The console isn't updating | Reload; the auto-refresh only runs while the case's workflow is live |
| `uv run demo/webhooks.py status` | Shows the story case's state, mode, access and resolution at any time |

## 7. Timings

From the dry run on 2026-12-03 (`DEMO_DAY_SECONDS=10` then, combined mode, MacBook). At
60s a day the commands-only story takes about a minute longer, almost all of it the
promise timer:

| Segment | Time |
| --- | --- |
| Reset → seed → all five processes ready | 22s (plus about 10s for the console's first page compile) |
| Prepare (section 4): `story`, Orbital case, CSV import | 6s + 5s + about 1 min of clicking |
| Live story, commands only (steps 1-7, worker down 7s, waited for the promise timer) | 81s |
| Live story in the console (steps 1-4 clicked, then 5-7) | about 3 min |

The machine is never the bottleneck: every step answers in one or two seconds. The length of
the demo is your talk track. Allow **12-15 minutes** for steps 1-8 with explanation, and
record your own time after a rehearsal in your terminals.
