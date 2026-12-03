# Architecture

Recoup runs one durable Temporal workflow per failed invoice. It sits between the
payment provider and the company's own systems and makes the decisions the
provider can't: which recovery mode to use, when to involve a person, what the
customer can still access, and when the case is done.

The API contract is [`openapi.yaml`](../openapi.yaml). The customer data design is
in [data-model.md](data-model.md), and the reasoning behind the main choices is in
[decisions.md](decisions.md).

## Components

```mermaid
flowchart LR
    subgraph sources[Event data]
        stripe[Stripe webhooks]
    end
    subgraph custdata[Customer data]
        direct[Direct API]
        csv[CSV upload]
    end
    console[Ops console<br/>Next.js]
    gateway[Event gateway<br/>FastAPI]
    cases[Case API<br/>FastAPI]
    pg[(Postgres<br/>cases + customer data)]
    temporal[Temporal]
    worker[Worker<br/>RecoveryWorkflow + activities]
    slack[Slack<br/>owner alerts]

    stripe --> gateway
    gateway -- "POST /v1/internal/events" --> cases
    direct --> cases
    csv --> console
    console --> cases
    cases <--> pg
    cases -- "signal-with-start,<br/>Update, query, signal" --> temporal
    worker -- "long-poll<br/>(outbound only)" --> temporal
    worker -- "snapshot, policy,<br/>state write-back" --> cases
    worker -.-> slack
```

| Component | Responsibility | Holds |
| --- | --- | --- |
| **Event gateway** (`gateway/`) | Verifies provider webhook signatures, deduplicates by event ID, normalizes to a `DomainEvent`, posts it to the Case API. | No Temporal credentials, no database. |
| **Case API** (`cases/`) | The system of record and the only front door. Owns Postgres, enforces auth and owner scoping, and is the **only** service that starts, signals, updates or queries workflows. | The case store, customer data, policies, audit log. |
| **Worker** (`worker/`) | `RecoveryWorkflow` and its activities. Reads the customer snapshot and policy from the Case API and writes every state change back through it. | Nothing durable of its own. Makes outbound connections only. |
| **Ops console** (`console/`) | Case list and detail, owner and support actions, customer facts, policies, audit. A client of the Case API like any other. | Nothing. |
| **Postgres** | Cases, timeline, actions, customers, identities, facts, ingest batches, policy versions, audit events. | Written only by the Case API. |
| **Temporal** | Durable execution: timers, signals, Updates, retries, history. | Workflow history (IDs and small payloads only). |

### Why the Case API is the only path to Temporal

- Temporal stays private. Neither the gateway nor the console can start or
  change a workflow except through an authenticated, scoped, audited API call.
- Auth and owner scoping live in one place.
- Integrations get a stable, versioned contract while workflow internals change.
- The case store outlives Temporal's history retention and powers lists,
  filters and reporting without querying workflows.

## The life of a case

```mermaid
sequenceDiagram
    autonumber
    participant S as Stripe
    participant G as Gateway
    participant A as Case API
    participant DB as Postgres
    participant T as Temporal
    participant W as Worker

    S->>G: invoice.payment_failed (signed)
    G->>G: verify signature, dedupe event ID
    G->>A: POST /v1/internal/events (Bearer dev-gateway)
    A->>DB: upsert case on (provider, invoice_id), pin policy version
    A->>T: signal-with-start recovery-stripe-{invoice_id}
    A-->>G: 202 case_id
    T->>W: run RecoveryWorkflow
    W->>A: GET snapshot, evaluate policy
    W->>A: PUT /v1/internal/cases/{id}/state (expected_version)
    Note over W: durable timers: owner reminder, access stages, charges
    participant O as Owner (console)
    O->>A: POST /v1/cases/{id}/actions (promise to pay)
    A->>T: Update apply_action (validator first)
    T-->>A: result or rejection (422)
    S->>G: invoice.payment_succeeded
    G->>A: POST /v1/internal/events
    A->>T: signal event
    W->>A: write state: resolved, recovered
```

1. **Intake.** The gateway checks the `Stripe-Signature` header
   (`t=…,v1=HMAC-SHA256("<t>.<raw body>")`, five-minute tolerance), drops
   duplicates, and posts a normalized `DomainEvent`. The Case API upserts the
   case on (provider, invoice ID) and calls **signal-with-start** on workflow ID
   `recovery-{provider}-{invoice_id}`. A duplicate webhook or a retried call lands
   on the same case and the same run.
2. **Start.** The workflow reads the customer snapshot and evaluates the case's
   **pinned** policy version (an activity, so the workflow stays deterministic).
   The policy picks the starting mode, grace period, retry schedule, access
   stages and whether the account owner is involved. An open billing ticket holds
   automated outreach.
3. **Active.** The workflow waits on durable timers (owner reminder, owner
   escalation, access stage changes, managed-mode charge attempts) and wakes early
   for signals and Updates. Every change is written back to the Case API with
   `expected_version`; a stale write is rejected.
4. **People act.** Owner and support actions go to the Case API, which checks
   scopes and owner scoping, records the action, then sends a Temporal **Update**
   `apply_action`. The validator rejects what the workflow can't do in its current
   state (a promise date beyond the policy limit, a pause while already suspended,
   any action on a resolved case) before anything reaches history, and the caller
   gets the rejection synchronously.
5. **New facts.** When an ingest touches the customer of an open case, the Case API
   sends the `facts_changed` signal. The workflow re-reads the snapshot and records
   the changed flags on the timeline.
   When someone links the unmatched payment that opened a case under a provisional
   customer, the Case API moves the case to the linked customer and sends
   `context_changed`; the workflow reads that customer's snapshot from then on.
6. **Resolution.** A `payment_succeeded` event resolves the case as recovered,
   restores access and cancels pending timers. Other terminal states are
   written off and canceled.

### Modes and access

Mode and access are tracked separately, so collection can stop without cutting
access.

```mermaid
stateDiagram-v2
    [*] --> pending_start
    pending_start --> active: workflow started
    state active {
        direction LR
        delegated --> suspended: owner outreach, pause,<br/>promise, dispute
        suspended --> managed: resume, promise due
        managed --> suspended
        delegated --> managed
    }
    active --> resolved: recovered, written off, canceled
    resolved --> [*]
```

- **Delegated:** the provider retries; the workflow waits for events.
- **Managed:** the workflow triggers charge attempts on its own schedule, through
  the `PaymentProvider` interface (idempotent per attempt).
- **Suspended:** no automatic collection, for a reason: owner outreach, support
  pause, promise to pay, or dispute. Each has its own timer.
- **Access stages:** full during grace, then read-only, then locked, by policy.
  Never reduced while suspended, and restored when payment lands.

## Temporal design

| Concept | How Recoup uses it |
| --- | --- |
| Workflow | `RecoveryWorkflow`, one per failed invoice, on task queue `recovery`. |
| Workflow ID | `recovery-{provider}-{invoice_id}`, derived from the case's natural key so it never needs assigning. |
| Start | Signal-with-start from the Case API, so "create if missing, otherwise deliver the event" is one call. |
| Signals | `event` (later provider events, deduplicated by event ID), `facts_changed`, and `context_changed` (someone linked the case's unmatched payment, so it now belongs to another customer). |
| Update | `apply_action` with a validator. Each `action_id` applies once; a duplicate gets the first result. |
| Query | `get_status`: mode, access stage, next step and when, attempts, owner. The Case API adds it to the case read. |
| Timers | Policy days after the failure. `DEMO_DAY_SECONDS` compresses a day (10 makes "7 days" 70 seconds). It's read by an activity, so replay never depends on the worker's environment. |
| Activities | All I/O: `get_snapshot`, `evaluate_policy`, `get_segment_policy`, `write_state`, owner notifications, charge attempts, and the advisory `assess_case` and `store_recommendation` (run on open and when the snapshot hash changes; a failure is logged, never fatal). Each has timeouts and a retry policy. |
| Determinism | The workflow never reads the clock, environment or database directly; the policy is evaluated in an activity and pinned per case. |
| Testing | The time-skipping test environment runs multi-week cases in seconds. |

Designed but not built in the prototype: a payload encryption codec, Continue-As-New
for very long cases, a daily reconciler Schedule for cases left in `pending_start`,
and Worker Versioning. See [assumptions-and-next-steps.md](assumptions-and-next-steps.md).

## The payment provider

The workflow talks to a `PaymentProvider` protocol (`worker/src/recoup_worker/payments.py`)
and branches on declared capabilities, never the provider's name. The prototype
ships a fake that declines every charge and makes no network calls, so a case
recovers only through a `payment_succeeded` event. A Stripe adapter would:

- delegate retries to Smart Retries in delegated mode;
- suspend collection on the failed invoice with `auto_advance=false`
  (unverified, see assumption A1);
- pay the invoice by API with an idempotency key in managed mode.

### Policy retry days and the provider's retries

The two never run together; the case's mode decides which one applies.

| Mode | Who retries | Policy `retry_schedule_days` |
| --- | --- | --- |
| Delegated | The provider (Stripe Smart Retries, on its own timing). The workflow waits for events. | Loaded, but nothing is scheduled from them. |
| Managed | The workflow, through `PaymentProvider`, idempotent per attempt. | Each day becomes a charge timer, counted from the original failure. |
| Suspended | Nobody. For Stripe, collection stops with `auto_advance=false`. | Not scheduled. |

Switching modes:

- **Into managed** (resume, a support pause ending, a promise date passing, or a
  card update during outreach): one charge right away (an hour out for a resume
  or card update), then only the retry days later than the current day. A
  self-serve case (`[1, 3, 5, 7]`) that switches on day 4 charges on days 5 and 7;
  one that switches on day 8 gets the single immediate charge and nothing more.
- **Back to delegated** (owner logs no response): pending charges are dropped
  and the provider takes over again.
- **At the start:** the seeded segments start delegated (self-serve, managed) or
  suspended (enterprise), so the retry days only apply after a switch to managed.

This relies on assumption A1: that `auto_advance=false` stops Smart Retries and
turning it back on resumes them. Resuming goes to managed rather than back to
delegated, so the restart doesn't depend on A1. The other half is unproven too:
if `auto_advance=false` doesn't stop Smart Retries, the provider and the workflow
could both charge the same invoice. The workflow doesn't track the provider's
retry schedule; a `provider_retry` next step in the seed data is display only.

## Auth (prototype)

Every request carries `Authorization: Bearer dev-<persona>`. Personas and their
scopes are seeded in Postgres:

| Token | Who | Notes |
| --- | --- | --- |
| `dev-owner` | Dana Ortiz, account owner | Owner-scoped: sees only their own customers' cases (others return 404). |
| `dev-support` | Priya Shah, support | Pause, extend, waive. |
| `dev-finance` | Lee Chen, finance | Policies, audit, metrics. |
| `dev-admin` | Sam Rivera, admin | Everything. |
| `dev-gateway` | The event gateway | `POST /v1/internal/events` only. |
| `dev-worker` | The worker | State write-back and the customer snapshot. |
| `dev-ingest` | A Direct API client | `POST /v1/ingest/*`. |

Production would replace these with OIDC (SSO for people, client credentials for
services) behind the same scope checks.

## API conventions

- `openapi.yaml` is the source of truth. Pydantic models
  (`shared/src/recoup_shared/api_models.py`) and the console's TypeScript types are
  generated from it.
- Every operation carries `x-status`: `built`, `stubbed` (returns its example with
  `X-Stub: true`) or `planned` (returns `501`).
- Errors are RFC 9457 problem details; every response has `X-Request-Id`.
- Writes take an `Idempotency-Key`.
- IDs are a typed prefix plus a UUIDv7 (`cas_`, `cus_`, `act_`…). Money is integer
  minor units with a currency.

## Deployment

The Case API and gateway can run as one process (`deploy/combined.py` mounts the
gateway at `/gateway` and the Case API at `/`; the gateway then calls the Case API
in-process) or as separate services. The worker always runs on its own. One
Docker image serves all three with a different command.

| Service | Local port |
| --- | --- |
| Case API | 8000 |
| Gateway | 8001 (or `/gateway` on 8000 in combined mode) |
| Console | 3000 |
| Postgres | 5432 (Docker Compose) |
| Temporal | 7233, Web UI on 8233 (Temporal CLI dev server) |
