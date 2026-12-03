# Recoup ops console

The ops console for the revenue recovery prototype. It is a Next.js 16 app (App Router, Server
Components, Server Actions, Tailwind 4) and the first client of the Case API.

It is **contract-first**: every request and response type comes from [`../openapi.yaml`](../openapi.yaml).
If the contract changes, run `pnpm gen:api` and the compiler shows every screen that needs to change.

## Run it

```bash
pnpm install
cp .env.example .env.local     # API_BASE_URL=http://localhost:4010
pnpm dev:all                # mock Case API on :4010 + console on :3000
```

Open http://localhost:3000. Switch persona at the bottom left. API docs are at http://localhost:4010/docs.

To use the real Case API instead, start it (see the [root README](../README.md#getting-started)), set
`API_BASE_URL=http://localhost:8000` in `.env.local` and run `pnpm dev` without the mock. Nothing else
changes. The mock stays useful for console work without Postgres or Temporal running.

## How it's put together

| Path                       | What it is                                                                                                                                    |
| -------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------- |
| `src/lib/api/schema.d.ts`  | Generated from `openapi.yaml` by `openapi-typescript`. Never edit by hand.                                                                    |
| `src/lib/api/client.ts`    | Typed `openapi-fetch` client. Server-side only, so the bearer token never reaches the browser.                                                |
| `src/app/**/page.tsx`      | Server Components that read through the client.                                                                                               |
| `src/app/**/actions.ts`    | Server Actions for every write. Each form carries an `Idempotency-Key`.                                                                       |
| `mock/`                    | A stateful mock of the Case API, typed from the same schema. Owner scoping, scopes, idempotency replay, problem+json errors, signed webhooks. |
| `public/sample-roster.csv` | Roster for the import demo.                                                                                                                   |

**Idempotency in the UI.** Each form gets a key when it renders. The key is kept only when the result is
unknown (network error or 5xx), so a retry can't apply an action twice. Any definite answer, a success or a 4xx,
rotates the key.

**Stubbed and planned.** UI backed by a stubbed operation shows an amber _Stubbed_ tag; a planned one shows
_Planned_ and the API answers `501`. These match `x-status` in the contract.

## Screens

| Screen                         | Route                          | Endpoints                                                                                                             |
| ------------------------------ | ------------------------------ | --------------------------------------------------------------------------------------------------------------------- |
| Persona switcher, nav by scope | layout                         | `GET /v1/me`                                                                                                          |
| Case queue                     | `/cases`                       | `GET /v1/cases`                                                                                                       |
| Case detail                    | `/cases/[caseId]`              | `GET /v1/cases/{id}`, `/timeline`, `/actions`, `/recommendations`; `POST /v1/cases/{id}/actions`, `POST .../decision` |
| Data import                    | `/import`, `/import/[batchId]` | `POST /v1/ingest/csv`, `GET /v1/ingest/batches[/{id}]`, `POST .../commit`                                             |
| Unmatched queue                | `/unmatched`                   | `GET /v1/unmatched`, `GET /v1/customers`, `POST /v1/unmatched/{id}/link`, `/ignore`, `GET /v1/mapping-rules`          |
| Policies                       | `/policies`                    | `GET /v1/policies[/{version}]`, `POST /v1/policies/evaluate`                                                          |
| Webhooks                       | `/webhooks`                    | `GET/POST /v1/webhook-subscriptions`, `DELETE`, `/deliveries`, `/test`, `POST /v1/webhook-deliveries/{id}/redeliver`  |

Not built yet: Customers, Audit log and Metrics screens (the API endpoints exist in the contract).

## Demo walk-through

1. **Dana (account owner)** sees only her four accounts. Open _Northwind Analytics_ ($12,000, enterprise).
2. _Log outcome → Promise to pay_ 30 days out. The workflow Update rejects it (`422`, policy allows 14 days).
   Change it to 7 days: it's applied, the next step becomes "resume collection" on that date, and the timeline,
   action history and audit log all record it.
3. Switch to **Sam (admin)**. All cases are visible. _Data import_ → upload `sample-roster.csv` → see the dry run
   (match rate, the `smb` segment error) → _Commit_. The roster names Acme Labs' Stripe ID, so the provisional
   case is matched to the real customer and gets Dana as its owner.
4. _Unmatched queue_: link the Zendesk billing ticket to Brightline Health.
5. _Policies → Try it_: what the live policy does for Northwind at $12,000, and why.
6. _Webhooks_: add `http://localhost:4020/hooks` (any local receiver), _Send test_, and watch the signed delivery.
   Every case action also sends `case.action_recorded`.
7. Back as **Dana**, open a case owned by Marco by URL: _Not found, or not one of your accounts_ (owner scoping, `404`).
8. As **Lee (finance)**, try _Write off_: it's _Planned_, and the API answers `501`.

Simulate the event gateway with the `dev-gateway` token:

```bash
curl -X POST localhost:4010/v1/internal/events -H 'Authorization: Bearer dev-gateway' \
  -H 'Idempotency-Key: evt_demo_0001' -H 'Content-Type: application/json' \
  -d '{"event_id":"evt_demo_0001","type":"payment_succeeded","provider":"stripe","occurred_at":"2026-12-02T12:00:00Z","invoice_id":"in_1QXyZ2NwAnLy7ix","provider_customer_id":"cus_Qx81NwAnLy7ix"}'
```

`POST /__reset` on the mock restores the seed data.

## Scripts

| Script                    | Does                                      |
| ------------------------- | ----------------------------------------- |
| `pnpm dev:all`            | Mock API and console together             |
| `pnpm mock`               | Mock API only (`MOCK_PORT`, default 4010) |
| `pnpm gen:api`            | Regenerate types from `../openapi.yaml`   |
| `pnpm typecheck`          | Type-check the console and the mock       |
| `pnpm lint`, `pnpm build` | Lint, production build                    |
