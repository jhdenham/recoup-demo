# Assumptions, limitations and next steps

What Recoup assumes, what the prototype does and doesn't do, and what comes next.
The full system it is a slice of is described in [requirements.md](requirements.md).

Three things to know when reading this:

- **The prototype is a vertical slice.** It runs the most important path end to
  end with fake data and a fake payment provider. It is not the full system.
- **Every business number is illustrative.** No real company's data was used.
- **Scope is B2B subscriptions paying by card through a provider like Stripe.**
  Invoiced, accounts-receivable collection is a later phase.

## Prototype status

> Status as of December 3, 2026. Update this table as the remaining items land.

| Area | Status |
| --- | --- |
| Event gateway: Stripe signature check, dedupe, normalize, forward | Built |
| Case API: case intake with signal-with-start, reads, timeline, actions, state write-back with versions | Built |
| Recovery workflow: modes, access stages, owner alert, reminder and escalation, promise to pay, pause, resume, extend grace, waive, outreach, outcomes, owner reassignment | Built |
| Auth: dev personas, scopes, owner scoping | Built (dev tokens, not SSO) |
| Audit log for actions, state writes, ingests | Built |
| Policies: versioned rows, pinned per case, evaluate endpoint | Built |
| Customer data: Direct API ingest, append-only facts, matching, derived flags, snapshot with staleness and hash, `facts_changed` signal | Built |
| Holdout assignment (deterministic, by customer) | Built, off by default (`HOLDOUT_PERCENT`) |
| Demo script with signed webhooks and ingest steps | Built |
| Ops console against the real API | Built (also runs against a mock) |
| CSV import with dry run, unmatched queue and linking (`context_changed` signal when a case moves customer) | Built (runs inline, not as an `ImportWorkflow`; ignoring a record is stubbed) |
| Assessment and recommendation from the snapshot: rules always, optional LLM behind an adapter layer, accept/override audited | Built (rules only unless `LLM_PROVIDER` and a key are set) |
| LLM call metering: outcome, latency, tokens and cost per call in `llm_calls` | Built (reporting with SQL; no read API) |
| Policy drafts and publishing | Not built (stubbed; policies change only through the seed today) |
| Telling the product and other systems about decisions (access, resolution) | Not built: entitlements are simulated, outbound webhooks are stubbed, no event stream |

Operations the contract defines but the prototype doesn't implement answer with
their example response and `X-Stub: true`, or `501` for planned ones. The
`x-status` of each operation in [`openapi.yaml`](../openapi.yaml) says which.

## Assumptions

### Technical and data

| # | Assumption | Status | If wrong |
| --- | --- | --- | --- |
| A1 | Turning Stripe's `auto_advance` off on an open invoice stops Smart Retries and reminder emails, and turning it back on resumes them. | **Unverified.** Not documented by Stripe. | Resume in managed mode: the workflow pays the invoice by API on its own schedule. Test in a Stripe sandbox. |
| A2 | Stripe's `pause_collection` affects only invoices created after the pause. | Documented | Not relevant: the design controls the failed invoice directly. |
| A3 | The payment provider sends signed webhooks for payment failed, succeeded and payment method updated. | Standard for Stripe | Poll the provider on a schedule as a fallback. |
| A4 | Some source (CRM, roster file or API) can supply an account owner and segment for each customer, plus an ID that links it to the payment provider's customer. | Typical for B2B; a CSV roster is the minimum | Default to the cautious policy and a shared finance queue. Unmatched payments still open a case under a provisional customer. |
| A5 | The product exposes an API to set access to full, read-only or locked. | Often needs building | Fall back to a feature flag per account. |
| A6 | Temporal is available, as Temporal Cloud or self-hosted. | Platform team decision | Not applicable. |
| A7 | A Postgres database is available for the case store. | Standard | Any relational database with unique constraints works. |
| A8 | Customer facts can be sent to an approved LLM provider under a data processing agreement. | Needs security and legal sign-off | Turn off the LLM. Rules-based assessment still works, and nothing else depends on it. |

### Business (illustrative)

| # | Assumption | How we'd validate it |
| --- | --- | --- |
| B1 | The reference company bills about $1M a month, with self-serve accounts paying by card and sales-led accounts by invoice. | Use the pilot company's billing data. |
| B2 | About 10% of card billings fail, and recovery rises from 57% (provider only) to 65% with Recoup. | 30-day baseline, then lift against a holdout by day 90. |
| B3 | About 300 failed payments a month need a manual touch at ~15 minutes each; Recoup automates about half. | A one-week time study with RevOps. |
| B4 | About 2% of recovered payments land after a lockout and stay locked until a sync catches up. | Review a quarter of access-related support tickets. |
| B5 | One engineer for a quarter to build; about $1K a month to run. | Platform cost review. |
| B6 | Sales-led accounts have a named owner who responds to an alert within a few days. | Ask account managers. The design doesn't depend on it: a silent owner hands the case back to automation. |

## Limitations

### The prototype

- **A fake payment provider.** Charges go through a `PaymentProvider` interface
  whose fake declines every charge and makes no network calls. A case recovers
  only through a payment-succeeded webhook. The Stripe adapter waits on the A1
  sandbox test.
- **Fake data and simulated integrations.** Customers, invoices and facts are
  fake. Owner alerts and access changes are recorded on the case timeline; Slack
  is optional (`SLACK_WEBHOOK_URL`). There is no CRM or support desk connector.
- **One tenant.** Every row carries `tenant_id`, but there's one operating company
  and per-tenant row-level security is designed, not built.
- **Dev sign-in, not SSO.** Dev personas stand in for OIDC. Scopes and owner
  scoping are enforced as designed.
- **Designed, not built:** a payload encryption codec for Temporal history
  (payloads carry IDs and small values only today), a reconciler Schedule for cases
  left in `pending_start`, Continue-As-New for very long cases, recovery metrics
  and holdout analysis, the ops copilot, customer merge, batch rollback, and
  chargeback response.
- **Nothing tells the product about decisions yet.** The workflow decides access
  (stages per policy, never reduced while suspended, `full` again on payment or a
  waive) and records it, but the `set_access` activity that would apply it only logs
  "(simulated)". A product, CRM or warehouse can learn a case's decisions three ways;
  none is built:
  - **Direct API calls (polling).** The product reads `GET /v1/cases` and
    `GET /v1/cases/{id}` (`state`, `resolution`, `access_stage`) on a schedule. The
    reads exist, but there's no product-facing scope, change feed or "changed since"
    filter, so polling means rereading cases.
  - **Webhooks.** Signed `case.opened`, `case.mode_changed`, `case.access_changed`,
    `case.resolved` and other events to subscribed URLs, sent from an activity with
    Temporal's retries. The events and `/v1/webhook-subscriptions` are in the
    contract, but the endpoints answer with stubs and nothing is sent.
  - **Event streams.** The same lifecycle events published to a stream (for example
    Kafka or Kinesis) for systems that consume many cases at once. Not in the
    contract yet.

  Separately, `set_access` could call the product's entitlements API directly
  (A5), keeping access changes under the workflow's control and retries. Which of
  these the product uses is a decision for the pilot company.
- **Local only.** It runs on one machine against the Temporal dev server, with no
  deployment pipeline, monitoring or alerting.

### The design

- **Disputes stop at pausing.** Collection pauses, access stays, the owner is
  flagged. Responding to the chargeback is a later phase.
- **Stripe's resume behavior is unverified (A1).** Until a sandbox test confirms
  it, suspended Stripe cases resume in managed mode.
- **The AI is advisory and not yet evaluated.** There's no evaluation set until
  there are real outcomes to compare against. AI never charges, changes access
  or writes off.
- **Out of scope:** refunds, credit notes, partial payments, tax, multiple
  currencies, collections agencies.
- **Not tested at scale.** Throughput, renewal-day spikes and cost are reasoned
  from Temporal's model, not measured.

## Next steps

In order, with what each settles:

1. **Test A1 in a Stripe sandbox.** Decides whether Stripe cases can hand retries
   back to Stripe or always resume in managed mode.
2. **Pick a pilot company and segment, and capture a baseline.** Measure failure
   rate, recovery rate, RevOps time and wrongful lockouts (B2 to B4). Interview
   RevOps, account managers, support and finance.
3. **Confirm the data and systems.** The CRM's owner and segment fields (A4), the
   product's access API (A5) and how the product should hear about decisions
   (direct calls, webhooks or an event stream), webhooks pointed at the gateway
   (A3), and sign-off on LLM data use (A8).
4. **Make the platform decision.** Temporal Cloud or self-hosted (A6); confirm
   run cost (B5).
5. **Harden the slice for production.** The Stripe adapter, real integrations,
   OIDC, row-level security, the payload codec and reconciler, deployment as code,
   monitoring and runbooks.
6. **Run the pilot.** One segment, a holdout group and a kill switch back to
   provider-only, with a go or no-go at day 90.
7. **Then extend.** Invoiced, sales-led accounts; a CRM connector; a second
   payment provider; more segment rules; chargeback response.
8. **Evaluate the AI before relying on it.** Build an evaluation set from pilot
   outcomes, compare recommendations with what owners decided, then widen its role.
