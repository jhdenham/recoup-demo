# Decisions

The main design choices, grouped by area, with the reasoning and what was
traded away.

## Orchestration

### Temporal, one workflow per failed invoice

A failed payment plays out over days or weeks: grace periods, owner reminders,
promise-to-pay dates, access changes, and people acting at any point. That's
long-running, stateful and event-driven, which is what Temporal is for. Durable
timers replace cron jobs and state tables, signals and Updates replace polling,
and a crash or deploy doesn't lose a case.

**Traded away:** another piece of infrastructure to run, and the discipline of
deterministic workflow code.

### Workflow ID from the case's natural key

`recovery-{provider}-{invoice_id}` means the ID never needs storing before the
workflow exists, and signal-with-start makes "open the case or deliver the event"
a single idempotent call. Duplicate webhooks land on the same run.

### The Case API is the only path to Temporal

The gateway and console never hold Temporal credentials. Auth, owner scoping,
idempotency and audit happen once, in the API, and Temporal stays private.

**Traded away:** an extra hop for the gateway, and the API has to be up for
events to land (the provider retries webhooks, and a reconciler would catch
anything left in `pending_start`).

### Postgres is the system of record; the workflow writes back

The workflow owns live state; the case store is its durable projection, written
only through the Case API with `expected_version` so a stale write is rejected.
Lists, filters and reports read Postgres, not Temporal, and cases outlive
Temporal's history retention.

### Owner and support actions are Updates with validators

An Update returns a result or a rejection to the caller synchronously, and the
validator rejects bad input (a promise date beyond the policy limit, a pause on
a suspended case) before it reaches workflow history. A signal would accept
anything and fail silently later.

### Compressed days for demos and tests

Timers are expressed in policy days. `DEMO_DAY_SECONDS` sets the length of a day,
read through an activity so replay doesn't depend on the worker's environment.

## Policy

### Policies are versioned rows, pinned per case

Finance needs to change recovery policy without engineering. Policies live in a
`policy_versions` table (draft, published, retired; immutable once published),
and every case pins the version that was live when it opened. Publishing a new
version never changes a case already in flight, and every decision can be traced
to the exact rules used.

**Rejected:** policy as a YAML file in the repo. It's simpler, but a change
needs a deploy, which contradicts the requirement.

### The policy is evaluated in an activity

Keeps the workflow deterministic and lets the same evaluation run from the API
(`POST /v1/policies/evaluate`) for "what would happen to this customer".

## Customer data

### Customer data skips the gateway

Event data (webhooks) and customer data (rosters, usage, support signals) have
different shapes, volumes and trust. Customer data goes straight to the Case
API's ingest endpoints, which match it to customers. The gateway stays a thin
webhook verifier.

### Append-only facts with an as-of date

Decisions and audits need "what did we know when we decided". Current values
are one query on top of the log. Facts are deduplicated on
(source, source_ref), so replays and re-imports are harmless.

### Derived flags in the snapshot, not a flags table

Flags like `repeat_late_payer` are computed from facts every time a snapshot is
built, with a reason, the facts behind them and the policy version whose
thresholds were used. A stored flags table would need keeping in sync and
backfilling when a threshold changes; derived flags can't go stale.

**Traded away:** a little computation per read, and flags can't be queried
across customers with plain SQL (fine at this scale).

### Unmatched payments still open a case

A payment that matches no customer opens a case under a provisional customer and
the cautious default policy. Recovery never waits on data cleanup.

### No support ticket text

Tickets are classified on the way in and only the category, status, date and
link are kept. Less personal data in this database, and nothing for a model to
leak. A person follows the link to read the ticket.

## AI

### Advisory only, rules first

AI may assess and draft; it never charges, changes access or writes off.
A deterministic rules assessment always exists, and the model's output is used
only when the data is fresh. Every recommendation records the `snapshot_hash`
it saw and what the person decided, so quality can be measured before AI gets a
bigger role.

## Repository and tooling

### A spec-first contract

`openapi.yaml` is written first and drives generated Pydantic models and
TypeScript types. Unbuilt operations return their example (`X-Stub: true`) or
`501`, so the console could be built against the whole surface from day one.

### One repo, one image, two deployment shapes

The Case API and gateway can run as one process (`deploy/combined.py`) for a
small deployment, or separately to scale and secure the gateway on its own. One
Docker image serves every service.

### Local Temporal from the Temporal CLI

`temporal server start-dev` with a persistent SQLite file is faster to start and
closer to what Temporal developers use than a Compose stack. Compose runs only
Postgres.
