# Requirements

Recoup is a prototype. This document describes the full system it is a slice of,
so the design choices in the code have context. What the prototype builds, and
what it leaves out, is in [assumptions-and-next-steps.md](assumptions-and-next-steps.md).

## Problem

Cards expire, banks decline and limits get hit, so failed payments are a steady
source of churn that customers didn't choose. Recurly's benchmarks put average
involuntary churn at 1.25% against 2.34% voluntary, so roughly a third of churn
comes from failed payments.

Payment providers already retry and send dunning emails well. What no single
system owns is everything around them: what the customer can still access, who
the account owner is and whether they're stepping in, whether support is
handling a dispute, what the policy for this kind of customer is, and a record
of what happened. Teams fill that gap with webhook handlers and cron jobs that
drop events and drift out of sync.

**Positioning:** the payment provider owns payment execution. Recoup owns
recovery decisions, business policy and coordination across systems.

The reference customer is a B2B software company with self-serve, managed and
enterprise segments.

## Personas

| Persona | Needs |
| --- | --- |
| Customer | Clear notice, an easy card update, no surprise lockout, no duplicate or clashing messages |
| Account owner (AM or CSM) | Knows when a valued account is at risk, can step in, and automation backs off while they do |
| Finance / RevOps | Sets policy by segment without engineering, sees recovery and lift, has an audit trail |
| Support agent | Sees recovery status during a billing ticket, can pause for a dispute |
| Engineering / platform | Reliable, testable, observable glue that is easy to change |
| Security / IT | Least-privilege access to payment and customer data, auditability |

## Goals

- Recover more revenue than the payment provider alone, measured against a holdout.
- Never lock out a customer who has paid, is disputing, or is being handled by
  their account owner.
- Put the right account in front of the right person, where they already work.
- Give every failed payment one durable, queryable record from failure to resolution.
- Let finance change recovery policy without a deploy.
- Work with any payment provider: hand off what it does well, fill gaps with simple rules.

## Non-goals

- A payment processor, card vault or billing platform.
- A replacement for the provider's retry timing (for example Stripe Smart Retries).
- A CRM, support desk, accounting or AR system.
- An autonomous AI collections agent. AI may summarize, draft and recommend;
  policy and people decide.

## Functional requirements

Priority is for a first production release: **Must**, **Should** or **Could**.

### Intake

| ID | Requirement | Priority |
| --- | --- | --- |
| IN-1 | Exactly one case and one workflow per failed invoice. The case is unique on (provider, invoice ID) and the workflow ID derives from the same key, so duplicate webhooks can't create a second case or run. | Must |
| IN-2 | Verify provider webhook signatures; reject unsigned or replayed events. | Must |
| IN-3 | Normalize provider events into domain events (payment failed, paid, payment method updated, dispute opened). | Must |
| IN-4 | Deliver later events for the same invoice to the running workflow; deduplicate by event ID. The gateway sends every event through the Case API and never calls Temporal. | Must |

### Policy

| ID | Requirement | Priority |
| --- | --- | --- |
| PO-1 | Enrich each case with segment, account owner, contract value and support signals from the customer data the Case API holds. | Must |
| PO-2 | Choose recovery mode, grace period, retry schedule, access stages and escalation from a policy keyed by segment. | Must |
| PO-3 | Pin the policy version when a case starts, so in-flight cases never change mid-run. | Must |
| PO-4 | Finance edits policy as reviewed, versioned data, without a code deploy. | Should |

### Customer data

| ID | Requirement | Priority |
| --- | --- | --- |
| CD-1 | One customer record per paying account, with segment and account owner; every case links to one customer. | Must |
| CD-2 | Resolve outside IDs to a customer through an identity table: exact match, then per-source mapping rules, then an unmatched queue where a person links the record once. | Must |
| CD-3 | Accept customer data straight into the Case API without the gateway: a Direct API and a CSV upload with a dry run. | Must |
| CD-4 | A payment that matches no customer still opens a case, under a provisional customer and the cautious default policy. | Must |
| CD-5 | Store facts append-only, each with an as-of date, a source and a source reference so re-imports don't duplicate. Each AI recommendation records the snapshot it used; stale or missing facts drop it back to rules. | Must |
| CD-6 | Store no support ticket text. Classify on the way in; keep only category, date and link. | Must |
| CD-7 | Every row carries the operating company's tenant ID, enforced with row-level security. | Must |
| CD-8 | Run imports, syncs and backfills as Temporal workflows. | Should |
| CD-9 | Merge duplicate customers in the console, with an audit record. | Should |
| CD-10 | Monitor match rate and data age per source. | Should |

### Payment control

| ID | Requirement | Priority |
| --- | --- | --- |
| PC-1 | Three modes per case: delegated (the provider retries), suspended (no automatic collection) and managed (the workflow triggers attempts). | Must |
| PC-2 | Choose the payment step from each provider's declared capabilities, never its name. | Must |
| PC-3 | Every workflow-triggered charge is idempotent. | Must |
| PC-4 | Re-check the invoice balance before any charge, suspension or downgrade. | Must |
| PC-5 | Treat hard declines as non-retryable: wait for a new payment method. | Must |

### Customer communication and access

| ID | Requirement | Priority |
| --- | --- | --- |
| CC-1 | Send a notice at each step, through the provider where it does so. | Must |
| CC-2 | Include a secure link to update the payment method. | Must |
| CC-3 | Suppress automated messages while an account owner is reaching out. | Should |
| AC-1 | Apply access stages by policy: full during grace, then read-only, then locked. | Must |
| AC-2 | Restore full access within 5 minutes of payment. | Must |
| AC-3 | Never reduce access while a dispute, promise to pay or owner outreach is open. | Must |

### Account owners and exceptions

| ID | Requirement | Priority |
| --- | --- | --- |
| OW-1 | For high-value segments, assign the case to the account owner. | Should |
| OW-2 | Alert the owner where they work (Slack, email, CRM task), with no payment-system login. | Should |
| OW-3 | The owner starts outreach, which suspends automated collection. | Should |
| OW-4 | If the owner is silent for N days, remind them, then escalate and resume automation. | Should |
| OW-5 | The owner records an outcome (promise to pay, card updated, dispute, no response) through a validated workflow Update. | Should |
| EX-1 | Dispute opened: suspend collection, keep access, route to support, flag the owner. | Should |
| EX-2 | Promise to pay: wait until the agreed date on a durable timer, then resume. | Should |
| EX-3 | The customer pays by any route: close the case and cancel pending timers, messages and downgrades. | Must |
| EX-4 | Support can pause, extend or waive with a reason; role-checked and audited. | Should |

### Resolution, visibility and measurement

| ID | Requirement | Priority |
| --- | --- | --- |
| RS-1 | Every case ends in a defined state: recovered, suspended, written off or canceled. | Must |
| VI-1 | Return a case's state, next step and history on request. | Must |
| VI-2 | List and filter cases by segment, state, owner and amount. | Should |
| VI-3 | Audit every decision, actor and reason. | Must |
| ME-1 | Assign each eligible case to treatment or holdout at start, deterministically, and record it. | Should |
| ME-2 | Emit events for lift, outreach, access and collision metrics. | Must |

### AI assist (advisory only)

| ID | Requirement | Priority |
| --- | --- | --- |
| AI-1 | Draft the owner's email and a case summary; a person sends it. | Could |
| AI-2 | Recommend a treatment (mode, grace, whether to offer more time) from the customer snapshot, with plain-language reasons that cite facts. Never beyond policy limits. | Could |
| AI-3 | Flag support tickets that read as billing disputes. | Could |
| AI-4 | Log every suggestion with its inputs, reasons, the person's decision and the outcome. Keep protected attributes out of its inputs. | Should |
| AI-5 | An ops copilot that answers questions by calling read-only Case API queries under the user's own scopes. | Could |

### Case API

| ID | Requirement | Priority |
| --- | --- | --- |
| API-1 | A versioned REST API (`/v1`) over cases: list, filter, get with timeline, and actions. | Must |
| API-2 | The console and the gateway use only this API; neither touches Temporal. | Must |
| API-3 | Actions map to Temporal Updates; validation errors return to the caller synchronously. | Must |
| API-4 | OIDC / OAuth 2.0: SSO for people, client credentials for services, scopes per action, owners scoped to their own accounts. | Must |
| API-5 | An idempotency key on every write. | Must |
| API-6 | A published OpenAPI contract; additive changes only within v1. | Should |
| API-7 | Signed outbound webhooks (`case.opened`, `case.mode_changed`, `case.resolved`...) with retries. | Should |
| API-8 | Per-client rate limits and an audit log of every call. | Should |
| API-9 | The API owns a durable case store that outlives Temporal history retention. | Must |
| API-10 | The workflow writes each state change back with a version number; stale writes are rejected. | Must |

## Non-functional requirements

- **Durability:** a case survives worker, API and Temporal restarts with no lost
  timers or events.
- **Correctness under retries:** every external write is idempotent; duplicate
  webhooks are harmless.
- **Least privilege:** the gateway holds no Temporal credentials; the worker
  makes only outbound connections; workflow history carries IDs, not personal data.
- **Auditability:** every action, state change, import and policy change is recorded.
- **Changeability:** policy is data; providers sit behind an interface; the API
  contract is versioned.
