# Recoup

> **Prototype / proof of concept.** Recoup is a demonstration of a
> [Temporal](https://temporal.io) application. It is not production software, is
> not affiliated with or endorsed by Temporal or Stripe, and should only ever be
> run against test-mode payment accounts with fake data.

Recoup orchestrates failed-payment recovery for B2B subscription software. When
a payment fails, the payment provider (Stripe first) keeps doing what it does
well: retries and dunning emails. Recoup handles what sits around them:

- choosing a recovery path per customer (let the provider retry, pause
  collection while an account owner steps in, or collect on its own schedule)
- deciding what the customer can still access while a payment is outstanding
- involving the right person (account owner, support, finance) at the right time
- keeping an auditable record of every case from failure to resolution

Each failed invoice becomes one durable Temporal workflow, so timers, human
input and retries survive restarts and deploys.

## Architecture

```
 Event data                       Customer data
 (Stripe, support desk,           (Direct API, CSV upload,
  event stream)                    CRM sync)
      │                                 │
      ▼                                 │
 ┌──────────┐   POST /v1/internal/events│
 │ gateway  │──────────────┐            │
 └──────────┘              ▼            ▼
                     ┌────────────────────────┐      ┌──────────┐
   console ────────▶ │ cases (Case API)       │◀────▶│ Postgres │
                     │ only service that      │      └──────────┘
                     │ starts/signals         │
                     │ workflows              │
                     └───────────┬────────────┘
                                 ▼
                         ┌───────────────┐   poll    ┌──────────┐
                         │   Temporal    │◀──────────│  worker  │
                         └───────────────┘           └──────────┘
```

- **gateway**: verifies and deduplicates inbound webhooks, then posts them to
  the Case API. Holds no Temporal credentials.
- **cases**: the Case API (FastAPI). Owns the Postgres case and customer store
  and is the only service that starts or signals workflows.
- **worker**: Temporal workflows and activities. Opens outbound connections
  only, and writes case state back through the Case API.
- **console**: the ops console, a client of the Case API.

The Case API and gateway can run as one process (`deploy/combined.py`) or as
separate deployments. The worker always runs on its own.

## Repository layout

| Path | Contents |
| --- | --- |
| `cases/` | Case API (FastAPI), database models, migrations |
| `gateway/` | Event gateway (FastAPI) |
| `worker/` | Temporal workflows and activities |
| `shared/` | Event and contract models, settings shared by the Python services |
| `console/` | Ops console (Next.js), plus a mock Case API for development |
| `deploy/` | Dockerfile, docker-compose, and the combined one-process entrypoint |
| `demo/` | Webhook fixtures, sample CSV roster, demo scripts |
| `docs/` | Design notes and guides |
| `openapi.yaml` | The Case API contract |

## Getting started

Requires [uv](https://docs.astral.sh/uv/), Docker (for Postgres), the
[Temporal CLI](https://docs.temporal.io/cli) (`brew install temporal`), and Node
with pnpm for the console.

```sh
uv sync                                  # install all Python packages
docker compose -f deploy/docker-compose.yml up -d   # Postgres
./deploy/temporal-dev.sh                 # Temporal dev server; Web UI at http://localhost:8233

# run everything in one process ...
uv run uvicorn combined:app --app-dir deploy --reload
# ... or each service on its own
uv run uvicorn recoup_cases.main:app --port 8000 --reload
uv run uvicorn recoup_gateway.main:app --port 8001 --reload

uv run python -m recoup_worker           # Temporal worker
```

Ops console (Next.js). It reads `API_BASE_URL` from `console/.env.local`: set it to
`http://localhost:8000` for the real Case API, or run it against the stateful mock:

```sh
cd console
pnpm install
pnpm dev            # console on :3000, against API_BASE_URL
pnpm dev:all        # or: mock Case API on :4010 + console on :3000
```

See [`console/README.md`](console/README.md) for details, and
[`demo/RUNBOOK.md`](demo/RUNBOOK.md) to set up and run the demo end to end.

## Development

```sh
uv run ruff format . && uv run ruff check .   # Python: format, lint
uv run pytest                                  # Python tests
cd console && pnpm format && pnpm lint && pnpm typecheck   # console
```

CI runs the same checks on every push and pull request.

### The contract

`openapi.yaml` is the source of truth. After changing it, regenerate both clients of it:

```sh
uv run datamodel-codegen        # Pydantic models -> shared/src/recoup_shared/api_models.py
cd console && pnpm gen:api      # TypeScript types -> console/src/lib/api/schema.d.ts
```

The Case API answers every operation in the contract from startup. Operations without a real
handler return their example response with `X-Stub: true`; `x-status: planned` operations return
`501` with `code: not_implemented`. Real routes are registered first and replace stubs one at a
time. Errors are RFC 9457 problem details, and every response carries `X-Request-Id`.

## Status

The main demo path runs end to end: the gateway verifies and forwards Stripe webhooks, the Case
API opens cases and starts workflows, the recovery workflow handles owner and support actions
(including promise to pay with a durable timer), and the console runs against the real API.
Customer data ingest through the Direct API, with facts, derived flags and the snapshot, is built
too, and so is the advisory assessment: a recommendation from the snapshot (rules, or a model
behind the worker's adapter layer when `LLM_PROVIDER` and a key are set) that an owner accepts
or overrides.

CSV roster import (dry run, then commit) and the unmatched queue, where a person links a
record to a customer, are built too. Still in progress: policy drafts and publishing, and
outbound case webhooks. Contract operations not yet
built return stubbed or `501` responses (see each operation's `x-status` in `openapi.yaml`).

The full table is in
[docs/assumptions-and-next-steps.md](docs/assumptions-and-next-steps.md#prototype-status).

## License

MIT. See [LICENSE](LICENSE).
