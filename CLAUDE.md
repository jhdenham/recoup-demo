# Recoup

Prototype of failed-payment recovery orchestration on Temporal: one durable
`RecoveryWorkflow` per failed invoice. Not production software; test-mode
accounts and fake data only.

## Read first

- `README.md`: overview, layout, how to run things.
- `docs/`: design notes. Read the one that fits the task before changing code:
  - `docs/architecture.md`: components, life of a case, Temporal design, auth, API conventions
  - `docs/data-model.md`: customer data sources, matching, facts, derived flags, snapshot, assessment
  - `docs/decisions.md`: main design choices and what each traded away
  - `docs/requirements.md`: problem, personas, functional requirements
  - `docs/demo.md`: running the demo end to end
  - `docs/assumptions-and-next-steps.md`: what the prototype does and doesn't do
- `openapi.yaml`: the Case API contract and source of truth for shapes, enums,
  errors (RFC 9457), pagination, `Idempotency-Key` rules and scopes. Each
  operation has `x-status: built | stubbed | planned`.
- `console/mock/server.ts`: an in-memory reference implementation of every
  endpoint. When behavior is unclear, port the logic from there.
  `console/mock/seed.ts` holds the personas, customers, policies and sample cases.

## Architectural boundaries (do not break these)

- `gateway/` verifies, dedupes and normalizes webhooks, then posts a
  `DomainEvent` to the Case API. No Temporal credentials, no database.
- `cases/` (Case API, FastAPI + Postgres) is the **only** service that starts,
  signals, updates or queries workflows, and the only writer of Postgres.
- `worker/` runs workflows and activities. Outbound connections only; writes
  case state back through the Case API (`PUT /v1/internal/cases/{id}/state`),
  never to the database directly.
- `shared/` holds code used by more than one Python service. `gateway` and
  `cases` must never import from each other, so they can run in one process
  (`deploy/combined.py`) or separately.
- `console/` (Next.js) is just a client of the Case API.

## Temporal rules

- Workflow ID is `recovery-{provider}-{invoice_id}`; task queue `recovery`.
- Workflow code stays deterministic: no clock, env or DB reads in the workflow.
  All I/O (snapshot, policy evaluation, state write-back, notifications) goes in
  activities. `DEMO_DAY_SECONDS` is read through an activity for the same reason.
- Owner/support actions are an Update (`apply_action`) with a validator.
- Policies are versioned rows, pinned to a case at creation.

## Conventions

- Python 3.12, uv workspace (`cases`, `gateway`, `worker`, `shared`), src layout
  (`<pkg>/src/recoup_<pkg>/`), tests in `<pkg>/tests/`.
- Settings come from env via `recoup_shared.settings.Settings`; add new ones
  there and to `.env.example` (secrets left blank), not as constants.
- IDs are typed prefixes plus UUIDv7 (`cas_`, `cus_`, `act_`...). Money is
  integer minor units plus currency. Every table has `tenant_id`.
- After changing `openapi.yaml`, regenerate both clients:
  `uv run datamodel-codegen` (writes `shared/src/recoup_shared/api_models.py`,
  never edit it by hand) and `cd console && pnpm gen:api`.
- Prototype trade-offs are fine (no Alembic, `Bearer dev-<persona>` auth), as
  long as the boundaries above hold. Owner-scoped personas get **404**, not 403,
  for things they don't own.
- The console's Next.js version differs from what you may know; see
  `console/AGENTS.md` before writing console code.

## Checks (run before calling a task done; CI runs the same)

```sh
uv run ruff format . && uv run ruff check . && uv run pytest
cd console && pnpm format && pnpm lint && pnpm typecheck
```

## Local ports

Case API `:8000`, gateway `:8001`, console `:3000`, mock API `:4010`, Postgres
`:5432` (`docker compose -f deploy/docker-compose.yml up -d`), Temporal `:7233`
with Web UI `:8233` (`./deploy/temporal-dev.sh`).
