# Customer data model and pipeline

Every recovery decision depends on knowing the customer: their segment, account
owner, contract value, payment history, how much they use the product, and
whether they have an open billing ticket. This document describes how that data
arrives, how it's matched to one customer, how it's stored, and how it becomes
the **snapshot** the workflow and any AI assessment read.

## The pipeline

```mermaid
flowchart LR
    subgraph sources[Sources]
        api[Direct API<br/>POST /v1/ingest/*]
        csv[CSV upload]
        hooks[Payment webhooks]
    end
    match{Match to<br/>one customer}
    unmatched[(Unmatched queue)]
    facts[(customer_facts<br/>append-only, dated)]
    snap[Snapshot<br/>latest facts + derived flags<br/>+ staleness + hash]
    wf[Workflow and policy]
    ai[Assessment<br/>rules, optional LLM]

    api --> match
    csv --> match
    hooks --> match
    match -- matched --> facts
    match -- no match --> unmatched
    unmatched -- a person links it --> facts
    facts --> snap
    snap --> wf
    snap --> ai
```

1. **Sources.** Customer data comes straight into the Case API, not through the
   gateway: the Direct API (`POST /v1/ingest/customers`, `/identities`, `/facts`)
   and CSV upload. Payment events from the gateway also add payment facts.
2. **Matching.** Each record is resolved to one customer: an exact identity match
   first, then mapping rules in priority order (for example Stripe
   `metadata.crm_account_id`), then the unmatched queue for a person to link once.
3. **Facts.** Matched data is stored as dated, append-only facts with their source.
4. **Derived flags.** Deterministic rules turn facts into flags each time a
   snapshot is built.
5. **Snapshot.** `GET /v1/internal/customers/{id}/snapshot` returns the customer,
   the latest fact of each type, the derived flags, staleness per fact type and a
   `snapshot_hash`. The workflow and the assessment read only this, never tables.

Every ingest call is one **ingest batch** that counts rows as matched, unmatched
or errored. A bad row is reported and the rest still go in.

## Tables

```mermaid
erDiagram
    CUSTOMERS ||--o{ CUSTOMER_IDENTITIES : "is known by"
    CUSTOMERS ||--o{ CUSTOMER_FACTS : "has"
    CUSTOMERS ||--o{ CASES : "has"
    CUSTOMERS |o--o{ CUSTOMERS : "merged into"
    CASES ||--o{ RECOMMENDATIONS : "gets"
    CASES |o--o{ LLM_CALLS : "about"
    INGEST_BATCHES ||--o{ CUSTOMER_FACTS : "loaded"
    INGEST_BATCHES ||--o{ CUSTOMER_IDENTITIES : "loaded"
    INGEST_BATCHES ||--o{ UNMATCHED_RECORDS : "left"
    CUSTOMERS |o--o{ UNMATCHED_RECORDS : "linked to"

    CUSTOMERS {
        text id PK
        text tenant_id
        text display_name
        text segment
        text account_owner_id
        text status "active, provisional, merged"
        text merged_into_id FK
    }
    CUSTOMER_IDENTITIES {
        text id PK
        text customer_id FK
        text source "stripe, zendesk, crm, product, csv"
        text id_type
        text external_id
        text linked_by "rule, manual, import"
        text batch_id FK
    }
    MAPPING_RULES {
        text id PK
        text source
        text field_path "e.g. metadata.crm_account_id"
        text id_type
        int priority
        bool active
    }
    CUSTOMER_FACTS {
        text id PK
        text customer_id FK
        text fact_type "payment, usage_daily, account, support"
        int schema_version
        timestamptz as_of
        jsonb value
        text source
        text source_ref
        text batch_id FK
    }
    INGEST_BATCHES {
        text id PK
        text kind "api, csv"
        text status
        int rows_in
        int rows_matched
        int rows_unmatched
    }
    UNMATCHED_RECORDS {
        text id PK
        text source
        jsonb candidate_keys
        text status "open, linked, ignored"
        text linked_customer_id FK
    }
    CASES {
        text id PK
        text customer_id FK
        text provider
        text invoice_id
        text workflow_id
        text state
        text policy_version
        int version
    }
    RECOMMENDATIONS {
        text id PK
        text case_id FK
        text snapshot_hash
        timestamptz facts_as_of
        text model
        text suggestion
        jsonb reasons
        text decision "accepted, overridden"
        text decided_by
    }
    LLM_CALLS {
        text id PK
        text purpose "case_assessment, ..."
        text provider
        text model
        text case_id FK "nullable"
        text subject_ref "e.g. snapshot_hash"
        text outcome "ok, rejected, timeout, refusal, invalid_output, error"
        int latency_ms
        int input_tokens
        int output_tokens
        bigint cost_micros "at call time"
    }
```

| Table | Holds | Keys and rules |
| --- | --- | --- |
| `customers` | One row per paying account: name, segment, account owner, status. | `status` is active, provisional (created from an unmatched payment) or merged. A merged row keeps `merged_into_id` so old links still resolve. |
| `customer_identities` | Every outside ID that points at a customer: Stripe customer, support org, CRM account, product account. | Unique on (tenant, source, id_type, external_id), so an outside ID belongs to one customer. `linked_by` records whether a rule, a person or an import made the link. |
| `mapping_rules` | Per-source config for where to find the join key. | Tried in `priority` order. |
| `customer_facts` | Dated facts: payments, daily usage, account context, support signals. | Append-only. Unique on (tenant, source, source_ref), so replays and re-imports don't duplicate. Only each fact type's contract fields are stored. |
| `ingest_batches` | One row per API call or import, with counts. | Gives the dry-run report and lets a bad batch be rolled back by `batch_id`. |
| `unmatched_records` | Records that matched no customer, with the keys tried. | A person links one, which writes a `manual` identity and replays it. |
| `cases` | One row per failed invoice. | Unique on (provider, invoice_id). Pins `policy_version`. `version` guards the workflow's write-backs. |
| `recommendations` | Each assessment of a case and what a person did with it. | `snapshot_hash` and `facts_as_of` show exactly what data it saw. |
| `llm_calls` | Every model call, failures included: purpose, provider, model, outcome, latency, tokens, cost. | For cost and latency reporting with SQL. Cost is stored with the unit prices in effect at call time (per model from `LLM_PRICES_PER_MTOK`, in micros; a model with no price gets no cost, never a default), since prices change; tokens are kept to recompute it. Never the prompt or the answer. An assessment's call joins to its recommendation on `case_id` and `subject_ref` = `snapshot_hash`. |

Every row carries `tenant_id` (the operating company). The prototype uses one
fixed tenant; row-level security per tenant is designed, not built.

## Fact types

| `fact_type` | Example `value` | Used for |
| --- | --- | --- |
| `payment` | status (failed, late, paid), amount, invoice | `repeat_late_payer` |
| `usage_daily` | active users that day | `usage_declining` |
| `account` | plan, contract value, currency | `high_value` |
| `support` | category, status, opened date, ticket link | `open_billing_ticket` |

**No support ticket text is stored.** Tickets are classified on the way in
(support desk tags first, AI classification only if tags are missing), and only
the category, status, date and a link back to the ticket are kept. The ticket
link lets a person read the full conversation in the support desk when they need it.

## Derived flags

Flags are **computed in the snapshot, not stored.** There is no flags table to
keep in sync or backfill, a flag can't go out of date, and the facts remain the
only system of record. Thresholds come from the case's pinned policy version, so
finance can tune them without a deploy.

| Flag | Rule (default thresholds) |
| --- | --- |
| `repeat_late_payer` | 2 or more failed or late payments in the last 365 days |
| `usage_declining` | Active users in the last 30 days down 30% or more on the 30 days before |
| `open_billing_ticket` | An open support fact with category `billing` |
| `high_value` | Contract value at or above the segment's high-value threshold |
| `provisional_customer` | The customer was created from an unmatched payment |

Each flag carries:

- `reason`, in plain English, for example "3 failed or late payments (2 failed)
  in the last 365 days (policy: 2 or more)";
- `derived_from`, the IDs and dates of the facts behind it;
- `rules_version`, the policy version whose thresholds were used.

## The snapshot

```jsonc
// GET /v1/internal/customers/cus_Qx81NwAnLy7ix/snapshot (abridged)
{
  "customer": { "id": "cus_Qx81NwAnLy7ix", "display_name": "Northwind Analytics", "segment": "enterprise" },
  "account_owner": { "id": "usr_owner_dana", "display_name": "Dana Ortiz" },
  "as_of": "2026-12-03T14:00:00Z",
  "policy_version": "...",
  "facts": [ /* the newest fact of each type */ ],
  "flags": [
    {
      "name": "repeat_late_payer",
      "reason": "3 failed or late payments (2 failed) in the last 365 days (policy: 2 or more)",
      "derived_from": [ /* fact IDs and dates */ ],
      "rules_version": "..."
    }
  ],
  "staleness": { "usage_daily": { "stale": false, "limit_days": 3 } },
  "stale": false,
  "snapshot_hash": "sha256:..."
}
```

- **Staleness.** Each fact type has a limit in days (`STALE_AFTER_DAYS_USAGE_DAILY`
  and friends; 0 means never stale). `staleness` reports each type and `stale` is true if any
  is, so anything reading the snapshot knows what it can't rely on.
- **`snapshot_hash`** covers the facts, flags, staleness and policy version. Two
  decisions with the same hash saw exactly the same data.
- **Pinned thresholds.** Called with a case's `policy_version`, the snapshot uses
  that version's thresholds; without it, the live version.

When an ingest touches a customer with an open case, the Case API refreshes the
case's flags, adds a timeline entry if they changed, and sends the workflow a
`facts_changed` signal.

## From snapshot to assessment

The assessment (the worker's `assess_case` activity, `worker/src/recoup_worker/assessment.py`)
reads the snapshot and suggests a treatment within policy limits, for example "no
extra grace period: 3 late payments this year and usage down 42%". The workflow runs it
when a case opens and whenever the snapshot hash changes, and stores the result through
`POST /v1/internal/cases/{id}/recommendations`.

- **Rules first.** A deterministic assessment always exists. Each reason cites a flag's
  reason with the date of the newest fact behind it.
- **LLM optional, behind an adapter.** With `LLM_PROVIDER` and that provider's key set, a
  model gets the snapshot, the segment's policy terms and the rules' answer, and nothing
  else (no tools), and must cite dated facts in its reasons. The worker only reaches models
  through `recoup_worker.llm` adapters, so providers and models can be swapped or compared.
  It never acts: a person or the policy decides.
- **Metered.** Every model call goes through `MeteredAdapter`, which records it in
  `llm_calls` (outcome, latency, tokens and cost), including calls that failed or whose
  answer our checks rejected, since those cost money too.
- **Within policy.** A model answer with more grace than the segment's is rejected, and the
  Case API checks every stored suggestion against the pinned policy itself
  (`within_policy_limits`).
- **Falls back to rules** when the snapshot is stale or missing key facts, or the
  model errors, times out, refuses or answers outside the schema, and the first reason
  says so ("Usage data is 6 days old (limit 3, …), so this uses rules only.").
- **Traceable.** Each recommendation stores the `snapshot_hash`, `facts_as_of`,
  the model (or `rules`) and the policy version, plus the person's decision, so
  acceptance and outcomes can be reviewed before AI is given a bigger role. A decision
  (`accepted` or `overridden`, once per recommendation) is on the timeline and in the
  audit log.

## Decisions

| Question | Decision |
| --- | --- |
| One database per operating company, or shared? | Shared, with `tenant_id` on every row and row-level security (designed). |
| Facts as current values or an append-only log? | Append-only with `as_of`. Decisions and audits need "what did we know when we decided"; current values are one query on top. |
| What happens to a payment that matches no customer? | It opens a case under a provisional customer and the cautious default policy, so recovery never waits on data cleanup. |
| Merge and split? | Merges only, in the console, audited. Splits stay a manual fix. |
| Support data? | No ticket text. Category, status, date and link only. |
| Flags stored or derived? | Derived in the snapshot. |
