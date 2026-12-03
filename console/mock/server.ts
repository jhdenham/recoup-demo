/* eslint-disable @typescript-eslint/no-explicit-any, @typescript-eslint/no-unused-vars -- dev-only mock */
// Stateful mock of the Case API, typed from openapi.yaml at the repo root.
//
// It implements the operations the ops console uses, with in-memory seed data, owner scoping,
// scopes, Idempotency-Key replay and problem+json errors, so the console can be built and demoed
// before the real FastAPI service exists. Stubbed operations answer with `X-Stub: true`;
// planned ones answer 501, as the contract says.
//
//   pnpm mock            # http://localhost:4010
//   MOCK_PORT=5000 pnpm mock
import { createServer, type IncomingMessage, type ServerResponse } from "node:http";
import { createHash, createHmac, randomBytes } from "node:crypto";
import { readFile } from "node:fs/promises";
import type { components } from "../src/lib/api/schema";
import { buildSeed, iso, liveVersion, newId, ownerNames, personas, type PersonaKey } from "./seed";

type S = components["schemas"];
type Me = S["Me"];

const PORT = Number(process.env.MOCK_PORT ?? 4010);
const DAY = 86_400_000;
const HOUR = 3_600_000;

let db = buildSeed();
const batchRows = new Map<string, CsvRow[]>();
const idempotency = new Map<string, { hash: string; status: number; body: unknown; headers: Record<string, string> }>();
const secrets = new Map<string, string>();
for (const s of db.subscriptions) secrets.set(s.id, "whsec_" + randomBytes(16).toString("hex"));

// ───────────────────────── HTTP helpers ─────────────────────────
class HttpError extends Error {
  constructor(
    public status: number,
    public code: string,
    public title: string,
    public detail?: string,
    public errors?: S["Problem"]["errors"],
  ) {
    super(title);
  }
}
const problemTypes: Record<number, string> = {
  400: "bad-request",
  401: "unauthorized",
  403: "forbidden",
  404: "not-found",
  409: "conflict",
  422: "validation",
  501: "not-implemented",
};

function json(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(body === undefined ? null : JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json", ...headers },
  });
}
function problem(e: HttpError, requestId: string) {
  const body: S["Problem"] = {
    type: `https://recoup.example/errors/${problemTypes[e.status] ?? "error"}`,
    title: e.title,
    status: e.status,
    detail: e.detail,
    code: e.code,
    errors: e.errors,
    request_id: requestId,
  };
  return new Response(JSON.stringify(body), {
    status: e.status,
    headers: { "content-type": "application/problem+json" },
  });
}
const notFound = (what = "Resource") => new HttpError(404, "not_found", `${what} not found`);
const planned = (op: string) =>
  new HttpError(501, "not_implemented", "Not implemented yet", `${op} is planned in the contract but not built.`);
const invalid = (field: string, code: string, message: string) =>
  new HttpError(422, "validation_failed", "Validation failed", message, [{ field, code, message }]);

function page<T>(items: T[], url: URL) {
  const limit = Math.min(Math.max(Number(url.searchParams.get("limit") ?? 25) || 25, 1), 100);
  const offset =
    Number(url.searchParams.get("cursor") ? Buffer.from(url.searchParams.get("cursor")!, "base64url").toString() : 0) ||
    0;
  const data = items.slice(offset, offset + limit);
  const more = offset + limit < items.length;
  return { data, next_cursor: more ? Buffer.from(String(offset + limit)).toString("base64url") : null, has_more: more };
}

const byNewest = <T extends { created_at: string }>(a: T, b: T) => b.created_at.localeCompare(a.created_at);
const userActor = (me: Me): S["Actor"] => ({ type: "user", id: me.id, display_name: me.display_name });

// ───────────────────────── Auth ─────────────────────────
const gatewayIdentity: Me = {
  id: "svc_event_gateway",
  display_name: "Event gateway",
  role: "service",
  scopes: ["internal:events"],
  owner_scoped: false,
};

function authenticate(req: Request): Me {
  const token = req.headers.get("authorization")?.replace(/^Bearer\s+/i, "");
  if (!token) throw new HttpError(401, "unauthorized", "Missing bearer token");
  if (token === "dev-gateway") return gatewayIdentity;
  const key = token.replace(/^dev-/, "") as PersonaKey;
  const me = personas[key];
  if (!me)
    throw new HttpError(401, "unauthorized", "Unknown token", "Use dev-owner, dev-support, dev-finance or dev-admin.");
  return me;
}
function need(me: Me, scope: string) {
  if (!me.scopes.includes(scope))
    throw new HttpError(
      403,
      "scope_missing",
      "Missing scope",
      `This operation needs the ${scope} scope; ${me.display_name} (${me.role}) does not have it.`,
    );
}
const canSeeCase = (me: Me, c: S["Case"]) => !me.owner_scoped || c.owner_id === me.id;
const canSeeCustomer = (me: Me, c: S["Customer"]) => !me.owner_scoped || c.account_owner_id === me.id;

function findCase(me: Me, id: string) {
  const c = db.cases.find((x) => x.id === id);
  if (!c || !canSeeCase(me, c)) throw notFound("Case");
  return c;
}

// ───────────────────────── Domain helpers ─────────────────────────
function audit(
  me: Me,
  action: string,
  target: S["AuditEvent"]["target"],
  requestId: string,
  reason: string | null = null,
  outcome: S["AuditEvent"]["outcome"] = "success",
  changes?: Record<string, unknown>,
) {
  db.audit.unshift({
    id: newId("aud"),
    at: iso(Date.now()),
    actor: userActor(me),
    client_id: me.role === "service" ? me.id : "ops-console",
    action,
    target,
    reason,
    outcome,
    request_id: requestId,
    changes,
  });
}
function addTimeline(
  c: S["Case"],
  type: S["TimelineEntry"]["type"],
  summary: string,
  actor: S["Actor"],
  data?: Record<string, unknown>,
) {
  db.timeline.push({ id: newId("tle"), case_id: c.id, at: iso(Date.now()), type, summary, actor, data });
}
function policyFor(version: string) {
  return db.policies.find((p) => p.version === version) ?? db.policies.find((p) => p.status === "live")!;
}
function segmentPolicy(c: S["Case"]) {
  return policyFor(c.policy_version).segments[c.customer.segment]!;
}
function supportFact(customerId: string) {
  const f = db.facts
    .filter((x) => x.customer_id === customerId && x.fact_type === "support")
    .sort((a, b) => b.as_of.localeCompare(a.as_of))[0];
  return f?.value as S["SupportFactValue"] | undefined;
}
function touch(c: S["Case"]) {
  c.version += 1;
  c.updated_at = iso(Date.now());
}

// Outbound webhooks: real signed POSTs, except to example.com, which is simulated.
async function emit(type: S["WebhookEventType"], data: S["WebhookEvent"]["data"], onlySub?: S["WebhookSubscription"]) {
  const subs = onlySub ? [onlySub] : db.subscriptions.filter((s) => s.active && s.events.includes(type));
  for (const sub of subs) {
    const event: S["WebhookEvent"] = { id: newId("evt"), type, created_at: iso(Date.now()), data };
    const delivery: S["WebhookDelivery"] = {
      id: newId("whd"),
      subscription_id: sub.id,
      event_id: event.id,
      event_type: type,
      status: "pending",
      attempts: 0,
      last_response_status: null,
      last_error: null,
      next_attempt_at: null,
      created_at: iso(Date.now()),
    };
    db.deliveries.unshift(delivery);
    void deliver(sub, event, delivery);
  }
}
async function deliver(sub: S["WebhookSubscription"], event: S["WebhookEvent"], d: S["WebhookDelivery"]) {
  d.attempts += 1;
  const body = JSON.stringify(event);
  const t = Math.floor(Date.now() / 1000);
  const sig = createHmac("sha256", secrets.get(sub.id) ?? "")
    .update(`${t}.${body}`)
    .digest("hex");
  if (new URL(sub.url).hostname.endsWith("example.com")) {
    d.status = "succeeded";
    d.last_response_status = 200;
    return;
  }
  try {
    const res = await fetch(sub.url, {
      method: "POST",
      headers: { "content-type": "application/json", "webhook-id": event.id, "webhook-signature": `t=${t},v1=${sig}` },
      body,
      signal: AbortSignal.timeout(5000),
    });
    d.last_response_status = res.status;
    d.status = res.ok ? "succeeded" : "failed";
    d.last_error = res.ok ? null : `HTTP ${res.status} from receiver`;
  } catch (e) {
    d.status = "failed";
    d.last_error = (e as Error).message;
  }
}

function allowedActions(me: Me, c: S["Case"]): S["ActionType"][] {
  if (c.state === "resolved") return [];
  const out: S["ActionType"][] = [];
  if (me.scopes.includes("cases:act")) {
    if (c.owner_id && !db.actions.some((a) => a.case_id === c.id && a.type === "start_outreach"))
      out.push("start_outreach");
    if (c.owner_id) out.push("log_outcome");
    if (c.mode !== "suspended") out.push("pause");
    if (c.mode === "suspended" && c.suspension_reason !== "dispute") out.push("resume");
    if (c.access_stage !== "locked") out.push("extend_grace");
    out.push("waive", "assign_owner");
  }
  if (me.scopes.includes("cases:write_off")) out.push("write_off");
  return out;
}

function caseDetail(me: Me, c: S["Case"]): S["CaseDetail"] {
  const support = supportFact(c.customer.id);
  return {
    ...c,
    live: true,
    allowed_actions: allowedActions(me, c),
    open_billing_ticket_url: support?.open_billing_ticket ? (support.ticket_url ?? null) : null,
    recent_timeline: db.timeline
      .filter((t) => t.case_id === c.id)
      .sort((a, b) => b.at.localeCompare(a.at))
      .slice(0, 5),
  };
}

function applyAction(
  me: Me,
  c: S["Case"],
  body: S["ActionRequest"],
  requestId: string,
  idemKey: string,
): { status: number; action: S["Action"]; stub?: boolean } {
  if (!body || typeof body !== "object" || !("type" in body))
    throw new HttpError(400, "bad_request", "Body must be an action with a type");
  if (!body.reason || body.reason.trim().length < 3)
    throw invalid("reason", "too_short", "Give a reason of at least 3 characters; it goes in the audit log.");
  if (c.state === "resolved")
    throw new HttpError(
      409,
      "action_not_allowed",
      "Action not allowed in the current state",
      `Case ${c.id} is resolved (${c.resolution}); no further actions are accepted.`,
    );
  if (body.type === "write_off") {
    need(me, "cases:write_off");
    throw planned("The write_off action");
  }
  need(me, "cases:act");
  if (!allowedActions(me, c).includes(body.type)) {
    throw new HttpError(
      409,
      "action_not_allowed",
      "Action not allowed in the current state",
      `${body.type} is not available while the case is ${c.mode ?? c.state}${c.suspension_reason ? ` (${c.suspension_reason})` : ""}.`,
    );
  }

  const now = Date.now();
  const before = { mode: c.mode, access_stage: c.access_stage, suspension_reason: c.suspension_reason };
  const pol = segmentPolicy(c);
  let status = 200;
  let summary = "";
  let stub = false;
  const { type, reason, ...params } = body as S["ActionRequest"] & Record<string, unknown>;
  const owner = ownerNames[me.id] ?? me.display_name;

  switch (body.type) {
    case "start_outreach": {
      status = 202; // signal
      c.mode = "suspended";
      c.suspension_reason = "owner_outreach";
      c.next_step = {
        type: "owner_reminder",
        at: iso(now + (pol.owner_silence_days ?? 3) * DAY),
        description: `Remind ${owner} if no outcome is logged`,
      };
      summary = `${owner} started outreach by ${body.channel ?? "email"}. Automated messages are held.`;
      break;
    }
    case "log_outcome": {
      if (body.outcome === "promise_to_pay") {
        if (!body.promise_date) throw invalid("promise_date", "required", "A promise to pay needs a date.");
        const promised = Date.parse(body.promise_date + "T00:00:00Z");
        const today = Date.parse(new Date(now).toISOString().slice(0, 10) + "T00:00:00Z");
        const days = Math.round((promised - today) / DAY);
        if (Number.isNaN(promised) || days < 0)
          throw invalid("promise_date", "in_past", "The promise date must be today or later.");
        if (days > pol.max_promise_days) {
          throw new HttpError(
            422,
            "promise_date_beyond_limit",
            "Validation failed",
            "The promise date is past the policy limit.",
            [
              {
                field: "promise_date",
                code: "max_days_exceeded",
                message: `Policy ${c.policy_version} allows at most ${pol.max_promise_days} days for the ${c.customer.segment.replace("_", "-")} segment (this is ${days}).`,
              },
            ],
          );
        }
        c.mode = "suspended";
        c.suspension_reason = "promise_to_pay";
        c.next_step = {
          type: "resume_collection",
          at: new Date(promised + 15 * HOUR).toISOString(),
          description: "Resume collection in managed mode if unpaid (A1 unverified)",
        };
        summary = `${owner} logged a promise to pay by ${body.promise_date}. Durable timer set.`;
      } else if (body.outcome === "card_updated") {
        c.mode = "managed";
        c.suspension_reason = null;
        c.next_step = {
          type: "charge_attempt",
          at: iso(now + HOUR),
          description: "Charge the invoice by API with an idempotency key",
        };
        summary = `${owner} logged that the card was updated. Charge attempt in 1 hour.`;
      } else if (body.outcome === "dispute") {
        c.mode = "suspended";
        c.suspension_reason = "dispute";
        c.next_step = { type: "close", at: null, description: "Routed to support; access kept while disputed" };
        summary = `${owner} logged a dispute. Collection suspended, support notified.`;
      } else if (body.outcome === "churn_risk") {
        summary = `${owner} flagged churn risk. Finance notified.`;
      } else {
        c.mode = "delegated";
        c.suspension_reason = null;
        c.next_step = {
          type: "provider_retry",
          at: iso(now + DAY),
          description: "Automation resumed after no response",
        };
        summary = `${owner} logged no response. Automation resumed.`;
      }
      break;
    }
    case "pause": {
      if (!(body.pause_days >= 1 && body.pause_days <= 30))
        throw invalid("pause_days", "out_of_range", "Pause for 1 to 30 days.");
      c.mode = "suspended";
      c.suspension_reason = "support_pause";
      c.next_step = {
        type: "resume_collection",
        at: iso(now + body.pause_days * DAY),
        description: `Pause ends; resume in managed mode`,
      };
      summary = `${owner} paused collection for ${body.pause_days} days.`;
      break;
    }
    case "resume": {
      // On Stripe, resume in managed mode until assumption A1 is verified.
      c.mode = "managed";
      c.suspension_reason = null;
      c.next_step = {
        type: "charge_attempt",
        at: iso(now + HOUR),
        description: "Charge by API (managed mode until A1 is verified)",
      };
      summary = `${owner} resumed collection in managed mode.`;
      break;
    }
    case "extend_grace": {
      if (!(body.extra_days >= 1 && body.extra_days <= 30))
        throw invalid("extra_days", "out_of_range", "Extend by 1 to 30 days.");
      if (c.next_step?.at)
        c.next_step = {
          ...c.next_step,
          at: iso(Date.parse(c.next_step.at) + body.extra_days * DAY),
          description: `${c.next_step.description ?? ""} (grace +${body.extra_days}d)`.trim(),
        };
      summary = `${owner} extended grace by ${body.extra_days} days.`;
      break;
    }
    case "waive": {
      if (body.waive === "access_downgrade") {
        c.access_stage = "full";
        summary = `${owner} waived the access downgrade. Access restored to full.`;
      } else summary = `${owner} waived the late fee.`;
      break;
    }
    case "assign_owner": {
      status = 202;
      stub = true;
      summary = `Owner change to ${ownerNames[body.owner_id] ?? body.owner_id} requested (stubbed).`;
      break;
    }
  }

  touch(c);
  const action: S["Action"] = {
    id: newId("act"),
    case_id: c.id,
    type: body.type,
    params,
    reason,
    status: status === 202 ? "accepted" : "applied",
    result:
      status === 200
        ? { mode: c.mode ?? undefined, access_stage: c.access_stage, next_step: c.next_step ?? undefined }
        : null,
    actor: userActor(me),
    temporal_ref:
      status === 202
        ? `signal:${body.type === "start_outreach" ? "outreach_started" : "owner_assigned"}`
        : `upd-${idemKey}`,
    created_at: iso(now),
  };
  db.actions.unshift(action);
  addTimeline(c, "action_recorded", summary, userActor(me), { action_id: action.id, reason });
  if (before.mode !== c.mode)
    addTimeline(
      c,
      "mode_changed",
      `Mode ${before.mode ?? "none"} → ${c.mode}${c.suspension_reason ? ` (${c.suspension_reason.replaceAll("_", " ")})` : ""}`,
      { type: "workflow", id: "recovery-worker", display_name: "Recovery workflow" },
    );
  if (before.access_stage !== c.access_stage)
    addTimeline(c, "access_changed", `Access ${before.access_stage} → ${c.access_stage}`, {
      type: "workflow",
      id: "recovery-worker",
      display_name: "Recovery workflow",
    });
  audit(me, `case.action.${body.type}`, { type: "case", id: c.id }, requestId, reason, "success", {
    before,
    after: { mode: c.mode, access_stage: c.access_stage, suspension_reason: c.suspension_reason },
  });
  void emit("case.action_recorded", { case: c, action });
  if (before.mode !== c.mode) void emit("case.mode_changed", { case: c, previous: { mode: before.mode } });
  if (before.access_stage !== c.access_stage)
    void emit("case.access_changed", { case: c, previous: { access_stage: before.access_stage } });
  return { status, action, stub };
}

// ───────────────────────── CSV import ─────────────────────────
type CsvRow = {
  row: number;
  external_id: string;
  source: string;
  display_name: string;
  segment: string;
  account_owner_email: string;
  stripe_customer_id: string;
  open_billing_ticket: string;
  ticket_url: string;
};
const ownerByEmail: Record<string, string> = {
  "dana@example.com": "usr_owner_dana",
  "marco@example.com": "usr_owner_marco",
};

function parseCsv(text: string): { rows: CsvRow[]; errors: S["Batch"]["errors"] } {
  const lines = text
    .replace(/\r/g, "")
    .split("\n")
    .filter((l) => l.trim());
  const header = (lines.shift() ?? "").split(",").map((h) => h.trim());
  const errors: NonNullable<S["Batch"]["errors"]> = [];
  for (const col of ["external_id", "display_name", "segment"])
    if (!header.includes(col)) errors.push({ row: 1, field: col, message: "missing column" });
  const rows = lines.map((line, i) => {
    const cells = line.split(",").map((c) => c.trim());
    const r = Object.fromEntries(header.map((h, j) => [h, cells[j] ?? ""])) as unknown as CsvRow;
    r.row = i + 2;
    return r;
  });
  return { rows, errors };
}
function validateRow(r: CsvRow): NonNullable<S["Batch"]["errors"]> {
  const e: NonNullable<S["Batch"]["errors"]> = [];
  if (!r.external_id) e.push({ row: r.row, field: "external_id", message: "required" });
  if (!r.display_name) e.push({ row: r.row, field: "display_name", message: "required" });
  if (!["self_serve", "managed", "enterprise"].includes(r.segment))
    e.push({ row: r.row, field: "segment", message: `'${r.segment}' is not one of self_serve, managed, enterprise` });
  if (r.account_owner_email && !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(r.account_owner_email))
    e.push({ row: r.row, field: "account_owner_email", message: "not a valid email" });
  if (r.open_billing_ticket && !["true", "false", ""].includes(r.open_billing_ticket.toLowerCase()))
    e.push({ row: r.row, field: "open_billing_ticket", message: "must be true or false" });
  return e;
}
const stripeIdentity = (id: string) => db.identities.find((i) => i.source === "stripe" && i.external_id === id);

function dryRun(batch: S["Batch"], rows: CsvRow[], headerErrors: S["Batch"]["errors"]) {
  const errors = [...(headerErrors ?? [])];
  let matched = 0,
    unmatched = 0,
    errored = 0;
  for (const r of rows) {
    const e = validateRow(r);
    if (e.length) {
      errored++;
      errors.push(...e);
      continue;
    }
    if (r.stripe_customer_id) matched++;
    else unmatched++;
  }
  batch.rows_in = rows.length;
  batch.rows_matched = matched;
  batch.rows_unmatched = unmatched;
  batch.rows_errored = errored;
  batch.match_rate = matched + unmatched ? Math.round((matched / (matched + unmatched)) * 1000) / 1000 : 0;
  batch.errors = errors.slice(0, 100);
}

function commitRows(me: Me, batch: S["Batch"], rows: CsvRow[], requestId: string) {
  const now = Date.now();
  for (const r of rows) {
    if (validateRow(r).length) continue;
    const owner = ownerByEmail[r.account_owner_email?.toLowerCase()] ?? null;
    const existingStripe = r.stripe_customer_id ? stripeIdentity(r.stripe_customer_id) : undefined;
    let cust = existingStripe ? db.customers.find((c) => c.id === existingStripe.customer_id) : undefined;
    if (!r.stripe_customer_id) {
      db.unmatched.unshift({
        id: newId("unm"),
        source: "csv",
        record_kind: "customer",
        candidate_keys: { external_id: r.external_id, display_name: r.display_name },
        summary: `Roster row ${r.row}: no Stripe customer ID`,
        case_id: null,
        status: "open",
        linked_customer_id: null,
        resolved_by: null,
        batch_id: batch.id,
        created_at: iso(now),
        resolved_at: null,
      });
      continue;
    }
    const wasProvisional = cust?.status === "provisional";
    if (!cust) {
      cust = {
        id: newId("cus"),
        display_name: r.display_name,
        segment: r.segment as S["Segment"],
        account_owner_id: owner,
        status: "active",
        merged_into_id: null,
        open_case_count: 0,
        created_at: iso(now),
        updated_at: iso(now),
      };
      db.customers.push(cust);
      db.identities.push({
        id: newId("idn"),
        customer_id: cust.id,
        source: "stripe",
        id_type: "customer",
        external_id: r.stripe_customer_id,
        linked_by: "import",
        batch_id: batch.id,
      });
    } else {
      Object.assign(cust, {
        display_name: r.display_name,
        segment: r.segment,
        account_owner_id: owner ?? cust.account_owner_id,
        status: "active",
        updated_at: iso(now),
      });
    }
    db.identities.push({
      id: newId("idn"),
      customer_id: cust.id,
      source: (r.source as S["Source"]) || "csv",
      id_type: "account",
      external_id: r.external_id,
      linked_by: "import",
      batch_id: batch.id,
    });
    const open = r.open_billing_ticket?.toLowerCase() === "true";
    db.facts.push({
      id: newId("fct"),
      customer_id: cust.id,
      fact_type: "support",
      schema_version: 1,
      as_of: iso(now),
      value: open
        ? {
            open_billing_ticket: true,
            category: "billing_complaint",
            ticket_url: r.ticket_url || undefined,
            opened_at: iso(now),
          }
        : { open_billing_ticket: false },
      source: "csv",
      source_ref: `${batch.id}:${r.row}`,
      batch_id: batch.id,
    });
    // A roster row that names a provisional customer's Stripe ID resolves it: the case moves to the real customer.
    if (wasProvisional) {
      for (const u of db.unmatched.filter(
        (u) => u.status === "open" && u.candidate_keys.stripe_customer_id === r.stripe_customer_id,
      )) {
        Object.assign(u, {
          status: "linked",
          linked_customer_id: cust.id,
          resolved_by: `batch ${batch.id}`,
          resolved_at: iso(now),
        });
      }
      for (const c of db.cases.filter((c) => c.customer.id === cust!.id)) {
        c.customer = { id: cust.id, display_name: cust.display_name, segment: cust.segment, status: "active" };
        c.owner_id = cust.account_owner_id ?? null;
        c.flags = (c.flags ?? []).filter((f) => f !== "provisional_customer");
        touch(c);
        addTimeline(
          c,
          "customer_linked",
          `Matched to ${cust.display_name} by roster import (${r.segment.replace("_", "-")}, owner ${ownerNames[c.owner_id ?? ""] ?? "none"})`,
          userActor(me),
        );
        void emit("case.owner_assigned", { case: c });
      }
    }
  }
  batch.status = "committed";
  batch.dry_run = false;
  batch.committed_at = iso(now);
  audit(me, "ingest.batch.commit", { type: "batch", id: batch.id }, requestId);
}

// ───────────────────────── Router ─────────────────────────
type Ctx = {
  req: Request;
  url: URL;
  params: Record<string, string>;
  me: Me;
  requestId: string;
  idemKey: string;
  body: () => Promise<any>;
};
type Handler = (ctx: Ctx) => Promise<Response> | Response;
const routes: { method: string; pattern: RegExp; keys: string[]; handler: Handler; auth: boolean }[] = [];
function route(method: string, path: string, handler: Handler, auth = true) {
  const keys: string[] = [];
  const pattern = new RegExp("^" + path.replace(/\{(\w+)\}/g, (_, k) => (keys.push(k), "([^/]+)")) + "$");
  routes.push({ method, pattern, keys, handler, auth });
}

route(
  "GET",
  "/healthz",
  () =>
    json(200, {
      status: "ok",
      checks: { postgres: "ok", temporal: "ok" },
      version: "mock-1.0.0-draft.1",
    } satisfies S["Health"]),
  false,
);
route("GET", "/v1/me", ({ me }) => json(200, me));

// Cases
route("GET", "/v1/cases", ({ me, url }) => {
  need(me, "cases:read");
  const q = url.searchParams;
  let list = db.cases.filter((c) => canSeeCase(me, c));
  for (const k of ["state", "mode", "kind", "access_stage"] as const)
    if (q.get(k)) list = list.filter((c) => c[k] === q.get(k));
  if (q.get("segment")) list = list.filter((c) => c.customer.segment === q.get("segment"));
  if (q.get("owner_id"))
    list = list.filter((c) => c.owner_id === (q.get("owner_id") === "me" ? me.id : q.get("owner_id")));
  if (q.get("customer_id")) list = list.filter((c) => c.customer.id === q.get("customer_id"));
  if (q.get("amount_min")) list = list.filter((c) => c.amount_due >= Number(q.get("amount_min")));
  if (q.get("q")) {
    const s = q.get("q")!.toLowerCase();
    list = list.filter((c) => [c.customer.display_name, c.invoice_id, c.id].some((v) => v.toLowerCase().includes(s)));
  }
  const sort = q.get("sort") ?? "-created_at";
  const key = sort.replace("-", "");
  const dir = sort.startsWith("-") ? -1 : 1;
  list = [...list].sort((a, b) => {
    const av = key === "next_step_at" ? (a.next_step?.at ?? "9999") : (a as any)[key];
    const bv = key === "next_step_at" ? (b.next_step?.at ?? "9999") : (b as any)[key];
    return (av > bv ? 1 : av < bv ? -1 : 0) * dir;
  });
  return json(200, page(list, url));
});
route("GET", "/v1/cases/{case_id}", ({ me, params }) => {
  need(me, "cases:read");
  return json(200, caseDetail(me, findCase(me, params.case_id)));
});
route("GET", "/v1/cases/{case_id}/timeline", ({ me, params, url }) => {
  need(me, "cases:read");
  const c = findCase(me, params.case_id);
  const dir = url.searchParams.get("order") === "desc" ? -1 : 1;
  return json(
    200,
    page(
      db.timeline.filter((t) => t.case_id === c.id).sort((a, b) => a.at.localeCompare(b.at) * dir),
      url,
    ),
  );
});
route("POST", "/v1/cases/{case_id}/actions", async ({ me, params, body, requestId, idemKey }) => {
  need(me, "cases:read");
  const c = findCase(me, params.case_id);
  const { status, action, stub } = applyAction(me, c, await body(), requestId, idemKey);
  return json(status, action, stub ? { "x-stub": "true" } : {});
});
route("GET", "/v1/cases/{case_id}/actions", ({ me, params, url }) => {
  need(me, "cases:read");
  const c = findCase(me, params.case_id);
  return json(
    200,
    page(
      db.actions.filter((a) => a.case_id === c.id),
      url,
    ),
  );
});
route("GET", "/v1/actions/{action_id}", ({ me, params }) => {
  need(me, "cases:read");
  const a = db.actions.find((x) => x.id === params.action_id);
  if (!a) throw notFound("Action");
  findCase(me, a.case_id);
  return json(200, a);
});
route("GET", "/v1/cases/{case_id}/recommendations", ({ me, params }) => {
  need(me, "cases:read");
  const c = findCase(me, params.case_id);
  const recs = db.recommendations.filter((r) => r.case_id === c.id);
  return json(200, { data: recs.sort((a, b) => b.created_at.localeCompare(a.created_at)) });
});
route(
  "POST",
  "/v1/cases/{case_id}/recommendations/{recommendation_id}/decision",
  async ({ me, params, body, requestId }) => {
    need(me, "cases:act");
    const c = findCase(me, params.case_id);
    const r = db.recommendations.find((x) => x.id === params.recommendation_id && x.case_id === c.id);
    if (!r) throw notFound("Recommendation");
    const b = await body();
    if (!["accepted", "overridden"].includes(b?.decision))
      throw invalid("decision", "enum", "decision must be accepted or overridden");
    if (r.decision)
      throw new HttpError(
        409,
        "already_decided",
        "Recommendation already decided",
        `Recommendation ${r.id} was already ${r.decision}.`,
      );
    Object.assign(r, { decision: b.decision, decided_by: me.id, decided_at: iso(Date.now()) });
    addTimeline(
      c,
      "recommendation_added",
      `${me.display_name} ${b.decision} the suggestion${b.reason ? `: ${b.reason}` : ""}`,
      userActor(me),
    );
    audit(me, `recommendation.${b.decision}`, { type: "recommendation", id: r.id }, requestId, b.reason ?? null);
    return json(200, r);
  },
);
route("POST", "/v1/cases/{case_id}/drafts", () => {
  throw planned("POST /v1/cases/{case_id}/drafts");
});
route("GET", "/v1/cases/{case_id}/dispute", () => {
  throw planned("GET /v1/cases/{case_id}/dispute");
});

// Customers
route("GET", "/v1/customers", ({ me, url }) => {
  need(me, "customers:read");
  const q = url.searchParams;
  let list = db.customers.filter((c) => canSeeCustomer(me, c) && c.status !== "merged");
  if (q.get("q")) {
    const s = q.get("q")!.toLowerCase();
    list = list.filter(
      (c) =>
        c.display_name.toLowerCase().includes(s) ||
        db.identities.some((i) => i.customer_id === c.id && i.external_id.toLowerCase().includes(s)),
    );
  }
  for (const k of ["segment", "status", "account_owner_id"] as const)
    if (q.get(k)) list = list.filter((c) => c[k] === q.get(k));
  return json(
    200,
    page(
      [...list].sort((a, b) => a.display_name.localeCompare(b.display_name)),
      url,
    ),
  );
});
route("GET", "/v1/customers/{customer_id}", ({ me, params }) => {
  need(me, "customers:read");
  const c = db.customers.find((x) => x.id === params.customer_id);
  if (!c || !canSeeCustomer(me, c)) throw notFound("Customer");
  const facts = db.facts.filter((f) => f.customer_id === c.id).sort((a, b) => b.as_of.localeCompare(a.as_of));
  const latest = [...new Map(facts.map((f) => [f.fact_type, f] as const)).values()];
  const detail: S["CustomerDetail"] = {
    ...c,
    identities: db.identities.filter((i) => i.customer_id === c.id),
    latest_facts: latest,
    open_cases: db.cases.filter((x) => x.customer.id === c.id && x.state !== "resolved"),
  };
  return json(200, detail);
});
route("GET", "/v1/customers/{customer_id}/facts", ({ me, params, url }) => {
  need(me, "customers:read");
  let facts = db.facts.filter((f) => f.customer_id === params.customer_id);
  if (url.searchParams.get("fact_type")) facts = facts.filter((f) => f.fact_type === url.searchParams.get("fact_type"));
  return json(
    200,
    page(
      facts.sort((a, b) => b.as_of.localeCompare(a.as_of)),
      url,
    ),
  );
});
route("PATCH", "/v1/customers/{customer_id}", () => {
  throw planned("PATCH /v1/customers/{customer_id} (stubbed in the contract; not wired in the mock)");
});
route("POST", "/v1/customers/{customer_id}/merge", () => {
  throw planned("POST /v1/customers/{customer_id}/merge");
});

// Ingest
route("POST", "/v1/ingest/csv", async ({ me, req, requestId }) => {
  need(me, "ingest:write");
  const form = await req.formData();
  const file = form.get("file");
  if (!(file instanceof File))
    throw new HttpError(400, "bad_request", "Missing file", "Send the CSV as multipart field 'file'.");
  if (file.size > 20 * 1024 * 1024) throw new HttpError(413, "too_large", "File larger than 20 MB");
  const dry = String(form.get("dry_run") ?? "true") !== "false";
  const { rows, errors } = parseCsv(await file.text());
  const id = newId("bat");
  const batch: S["Batch"] = {
    id,
    kind: "csv",
    status: "validating",
    dry_run: dry,
    filename: file.name,
    rows_in: rows.length,
    rows_matched: 0,
    rows_unmatched: 0,
    rows_errored: 0,
    match_rate: 0,
    errors: [],
    workflow_id: `import-${id}`,
    created_by: userActor(me),
    created_at: iso(Date.now()),
    committed_at: null,
  };
  db.batches.unshift(batch);
  batchRows.set(id, rows);
  audit(me, "ingest.csv.upload", { type: "batch", id }, requestId);
  // The import workflow validates asynchronously; the console polls the batch.
  setTimeout(() => {
    dryRun(batch, rows, errors);
    batch.status = "dry_run_ready";
    if (!dry) {
      batch.status = "committing";
      setTimeout(() => commitRows(me, batch, rows, requestId), 800);
    }
  }, 1200);
  return json(202, batch, { location: `/v1/ingest/batches/${id}` });
});
route("GET", "/v1/ingest/batches", ({ me, url }) => {
  need(me, "ingest:read");
  return json(200, page(db.batches, url));
});
route("GET", "/v1/ingest/batches/{batch_id}", ({ me, params }) => {
  need(me, "ingest:read");
  const b = db.batches.find((x) => x.id === params.batch_id);
  if (!b) throw notFound("Batch");
  return json(200, b);
});
route("POST", "/v1/ingest/batches/{batch_id}/commit", ({ me, params, requestId }) => {
  need(me, "ingest:write");
  const b = db.batches.find((x) => x.id === params.batch_id);
  if (!b) throw notFound("Batch");
  if (b.status !== "dry_run_ready")
    throw new HttpError(409, "batch_not_ready", "Batch can't be committed", `The batch is ${b.status}.`);
  b.status = "committing";
  setTimeout(() => commitRows(me, b, batchRows.get(b.id) ?? [], requestId), 900);
  return json(202, b);
});
route("POST", "/v1/ingest/batches/{batch_id}/rollback", () => {
  throw planned("POST /v1/ingest/batches/{batch_id}/rollback");
});
for (const kind of ["customers", "identities", "facts"]) {
  route("POST", `/v1/ingest/${kind}`, () => {
    throw planned(`POST /v1/ingest/${kind} (built in the real API; not mocked)`);
  });
}
route("GET", "/v1/unmatched", ({ me, url }) => {
  need(me, "ingest:read");
  let list = db.unmatched;
  const status = url.searchParams.get("status");
  if (status) list = list.filter((u) => u.status === status);
  if (url.searchParams.get("source")) list = list.filter((u) => u.source === url.searchParams.get("source"));
  return json(
    200,
    page(
      [...list].sort((a, b) => a.created_at.localeCompare(b.created_at)),
      url,
    ),
  );
});
route("POST", "/v1/unmatched/{unmatched_id}/link", async ({ me, params, body, requestId }) => {
  need(me, "ingest:write");
  const u = db.unmatched.find((x) => x.id === params.unmatched_id);
  if (!u) throw notFound("Unmatched record");
  if (u.status !== "open")
    throw new HttpError(409, "already_resolved", "Record already resolved", `This record is ${u.status}.`);
  const b = await body();
  const target = db.customers.find((c) => c.id === b?.customer_id && c.status === "active");
  if (!target) throw invalid("customer_id", "not_found", "Pick an active customer to link to.");
  const now = Date.now();
  const [key, value] = Object.entries(u.candidate_keys)[0] ?? [];
  if (key && value) {
    const source: S["Source"] = key.startsWith("stripe") ? "stripe" : key.startsWith("zendesk") ? "zendesk" : u.source;
    const idType: S["IdType"] =
      key === "email_domain"
        ? "email_domain"
        : key.startsWith("zendesk")
          ? "org"
          : key.startsWith("stripe")
            ? "customer"
            : "account";
    db.identities.push({
      id: newId("idn"),
      customer_id: target.id,
      source,
      id_type: idType,
      external_id: value,
      linked_by: "manual",
      batch_id: null,
    });
  }
  Object.assign(u, { status: "linked", linked_customer_id: target.id, resolved_by: me.id, resolved_at: iso(now) });
  if (u.case_id) {
    const c = db.cases.find((x) => x.id === u.case_id)!;
    const provisional = db.customers.find((x) => x.id === c.customer.id);
    if (provisional?.status === "provisional")
      Object.assign(provisional, { status: "merged", merged_into_id: target.id, updated_at: iso(now) });
    c.customer = { id: target.id, display_name: target.display_name, segment: target.segment, status: target.status };
    c.owner_id = target.account_owner_id ?? null;
    c.flags = (c.flags ?? []).filter((f) => f !== "provisional_customer");
    target.open_case_count = (target.open_case_count ?? 0) + 1;
    touch(c);
    addTimeline(
      c,
      "customer_linked",
      `${me.display_name} linked this case to ${target.display_name}. Workflow signalled context_changed.`,
      userActor(me),
      { reason: b.reason },
    );
    if (c.owner_id) void emit("case.owner_assigned", { case: c });
  }
  audit(me, "unmatched.link", { type: "unmatched_record", id: u.id }, requestId, b.reason ?? null, "success", {
    linked_customer_id: target.id,
  });
  return json(200, u);
});
route("POST", "/v1/unmatched/{unmatched_id}/ignore", async ({ me, params, body, requestId }) => {
  need(me, "ingest:write");
  const u = db.unmatched.find((x) => x.id === params.unmatched_id);
  if (!u) throw notFound("Unmatched record");
  if (u.status !== "open") throw new HttpError(409, "already_resolved", "Record already resolved");
  const b = await body();
  if (!b?.reason) throw invalid("reason", "required", "Say why this record is being ignored.");
  Object.assign(u, { status: "ignored", resolved_by: me.id, resolved_at: iso(Date.now()) });
  audit(me, "unmatched.ignore", { type: "unmatched_record", id: u.id }, requestId, b.reason);
  return json(200, u, { "x-stub": "true" });
});
route("GET", "/v1/mapping-rules", ({ me }) => {
  need(me, "ingest:read");
  return json(200, { data: db.mappingRules }, { "x-stub": "true" });
});
route("POST", "/v1/mapping-rules", () => {
  throw planned("POST /v1/mapping-rules");
});

// Policies
route("GET", "/v1/policies", ({ me }) => {
  need(me, "policies:read");
  return json(200, { data: db.policies.map(({ segments, default_segment, ...s }) => s) });
});
route("POST", "/v1/policies", async ({ me, body }) => {
  need(me, "policies:write");
  const b = await body();
  const base = policyFor(b?.based_on ?? liveVersion);
  const draft: S["Policy"] = {
    ...structuredClone(base),
    version: `${new Date().toISOString().slice(0, 10)}.draft`,
    status: "draft",
    notes: b?.notes ?? "",
    created_by: me.id,
    created_at: iso(Date.now()),
    published_at: null,
  };
  return json(201, draft, { "x-stub": "true" });
});
route("POST", "/v1/policies/evaluate", async ({ me, body }) => {
  need(me, "policies:read");
  const b = await body();
  const cust = db.customers.find((c) => c.id === b?.customer_id);
  if (!cust) throw notFound("Customer");
  if (!(Number.isInteger(b.amount_due) && b.amount_due >= 0))
    throw invalid("amount_due", "type", "amount_due must be a whole number of cents.");
  const pol = policyFor(b.policy_version ?? liveVersion);
  const segment = cust.status === "provisional" ? pol.default_segment : cust.segment;
  const sp = pol.segments[segment]!;
  const support = supportFact(cust.id);
  const paused = !!(sp.pause_on_open_billing_ticket && support?.open_billing_ticket);
  const highValue = !!sp.high_value_threshold && b.amount_due >= sp.high_value_threshold;
  const usd = (n: number) => `$${(n / 100).toLocaleString("en-US", { minimumFractionDigits: 2 })}`;
  const reasons = [
    cust.status === "provisional"
      ? `Provisional customer, so the cautious default (${segment.replace("_", "-")}) policy applies`
      : `${segment === "self_serve" ? "Self-serve" : segment[0].toUpperCase() + segment.slice(1)} segment starts ${sp.start_mode}`,
    `${sp.grace_days}-day grace period before any access change`,
  ];
  if (highValue)
    reasons.push(
      `Amount ${usd(b.amount_due)} is at or above the high-value threshold of ${usd(sp.high_value_threshold!)}`,
    );
  if (sp.owner_outreach && cust.account_owner_id)
    reasons.push(
      `Owner ${ownerNames[cust.account_owner_id] ?? cust.account_owner_id} is alerted and automation backs off while they reach out`,
    );
  if (paused) reasons.push("Open billing ticket, so collection is paused until it closes");
  const decision: S["PolicyDecision"] = {
    policy_version: pol.version,
    segment,
    start_mode: paused ? "suspended" : sp.start_mode,
    grace_days: sp.grace_days,
    retry_schedule_days: sp.retry_schedule_days,
    access_stages: sp.access_stages,
    owner_outreach: sp.owner_outreach && !!cust.account_owner_id,
    paused_for_billing_ticket: paused,
    reasons,
  };
  return json(200, decision);
});
route("GET", "/v1/policies/{version}", ({ me, params }) => {
  need(me, "policies:read");
  const p = db.policies.find((x) => x.version === decodeURIComponent(params.version));
  if (!p) throw notFound("Policy version");
  return json(200, p);
});
route("POST", "/v1/policies/{version}/publish", () => {
  throw planned("POST /v1/policies/{version}/publish");
});

// Audit and metrics
route("GET", "/v1/audit-events", ({ me, url }) => {
  need(me, "audit:read");
  const q = url.searchParams;
  let list = db.audit;
  if (q.get("case_id")) list = list.filter((a) => a.target.id === q.get("case_id"));
  if (q.get("actor_id")) list = list.filter((a) => a.actor.id === q.get("actor_id"));
  if (q.get("action")) list = list.filter((a) => a.action.startsWith(q.get("action")!));
  return json(200, page(list, url));
});
route("GET", "/v1/metrics/recovery", ({ me }) => {
  need(me, "metrics:read");
  return json(
    200,
    {
      from: "2026-11-01",
      to: "2026-11-30",
      currency: "usd",
      groups: [
        {
          key: "self_serve",
          treatment: { cases: 412, recovered: 301, recovery_rate: 0.731, recovered_amount: 2489100 },
          holdout: { cases: 46, recovered: 30, recovery_rate: 0.652, recovered_amount: 241200 },
          lift_pts: 7.9,
        },
        {
          key: "enterprise",
          treatment: { cases: 9, recovered: 8, recovery_rate: 0.889, recovered_amount: 9650000 },
          holdout: null,
          lift_pts: null,
        },
      ],
    } satisfies S["RecoveryMetrics"],
    { "x-stub": "true" },
  );
});
route("POST", "/v1/copilot/questions", () => {
  throw planned("POST /v1/copilot/questions");
});

// Webhooks
route("GET", "/v1/webhook-subscriptions", ({ me }) => {
  need(me, "webhooks:manage");
  return json(200, { data: db.subscriptions });
});
route("POST", "/v1/webhook-subscriptions", async ({ me, body, requestId }) => {
  need(me, "webhooks:manage");
  const b = await body();
  try {
    const u = new URL(b?.url);
    if (!/^https?:$/.test(u.protocol)) throw new Error();
  } catch {
    throw invalid("url", "format", "Enter a full http(s) URL.");
  }
  if (!Array.isArray(b.events) || !b.events.length) throw invalid("events", "min_items", "Pick at least one event.");
  const sub: S["WebhookSubscription"] = {
    id: newId("whs"),
    url: b.url,
    events: b.events,
    description: b.description ?? "",
    active: true,
    created_at: iso(Date.now()),
  };
  const secret = "whsec_" + randomBytes(16).toString("hex");
  secrets.set(sub.id, secret);
  db.subscriptions.push(sub);
  audit(me, "webhook_subscription.create", { type: "webhook_subscription", id: sub.id }, requestId);
  return json(201, { ...sub, secret });
});
route("DELETE", "/v1/webhook-subscriptions/{subscription_id}", ({ me, params, requestId }) => {
  need(me, "webhooks:manage");
  const i = db.subscriptions.findIndex((s) => s.id === params.subscription_id);
  if (i < 0) throw notFound("Subscription");
  db.subscriptions.splice(i, 1);
  audit(me, "webhook_subscription.delete", { type: "webhook_subscription", id: params.subscription_id }, requestId);
  return new Response(null, { status: 204 });
});
route("GET", "/v1/webhook-subscriptions/{subscription_id}/deliveries", ({ me, params, url }) => {
  need(me, "webhooks:manage");
  if (!db.subscriptions.some((s) => s.id === params.subscription_id)) throw notFound("Subscription");
  let list = db.deliveries.filter((d) => d.subscription_id === params.subscription_id);
  if (url.searchParams.get("status")) list = list.filter((d) => d.status === url.searchParams.get("status"));
  return json(200, page([...list].sort(byNewest), url));
});
route("POST", "/v1/webhook-subscriptions/{subscription_id}/test", async ({ me, params }) => {
  need(me, "webhooks:manage");
  const sub = db.subscriptions.find((s) => s.id === params.subscription_id);
  if (!sub) throw notFound("Subscription");
  await emit("ping", {}, sub);
  await new Promise((r) => setTimeout(r, 300));
  return json(
    202,
    db.deliveries.find((d) => d.subscription_id === sub.id),
  );
});
route("POST", "/v1/webhook-deliveries/{delivery_id}/redeliver", async ({ me, params }) => {
  need(me, "webhooks:manage");
  const d = db.deliveries.find((x) => x.id === params.delivery_id);
  if (!d) throw notFound("Delivery");
  const sub = db.subscriptions.find((s) => s.id === d.subscription_id);
  if (!sub) throw notFound("Subscription");
  d.status = "retrying";
  await deliver(sub, { id: d.event_id, type: d.event_type, created_at: d.created_at, data: {} }, d);
  return json(202, d, { "x-stub": "true" });
});

// Internal: lets you simulate the event gateway (token dev-gateway).
route("POST", "/v1/internal/events", async ({ me, body, requestId }) => {
  need(me, "internal:events");
  const e = (await body()) as S["DomainEvent"];
  if (!e?.invoice_id || !e?.provider_customer_id || !e?.type)
    throw invalid("event", "required", "event_id, type, invoice_id and provider_customer_id are required.");
  const now = Date.now();
  const gw: S["Actor"] = { type: "service", id: "event-gateway", display_name: "Event gateway" };
  let c = db.cases.find((x) => x.provider === e.provider && x.invoice_id === e.invoice_id);
  if (!c) {
    if (e.type !== "payment_failed" && e.type !== "invoice_overdue" && e.type !== "dispute_opened")
      throw new HttpError(409, "no_case", "No case for this invoice");
    let ident = stripeIdentity(e.provider_customer_id);
    let matchedBy: S["EventResult"]["matched_by"] = "identity";
    let unmatchedId: string | null = null;
    if (!ident) {
      matchedBy = "provisional";
      const cust: S["Customer"] = {
        id: newId("cus"),
        display_name: `${e.metadata?.email_domain ?? e.provider_customer_id} (provisional)`,
        segment: "managed",
        account_owner_id: null,
        status: "provisional",
        merged_into_id: null,
        open_case_count: 0,
        created_at: iso(now),
        updated_at: iso(now),
      };
      db.customers.push(cust);
      ident = {
        id: newId("idn"),
        customer_id: cust.id,
        source: "stripe",
        id_type: "customer",
        external_id: e.provider_customer_id,
        linked_by: "rule",
        batch_id: null,
      };
      db.identities.push(ident);
    }
    const cust = db.customers.find((x) => x.id === ident!.customer_id)!;
    const sp = policyFor(liveVersion).segments[cust.segment]!;
    c = {
      id: newId("cas"),
      kind:
        e.type === "dispute_opened" ? "dispute" : e.type === "invoice_overdue" ? "overdue_invoice" : "failed_payment",
      customer: { id: cust.id, display_name: cust.display_name, segment: cust.segment, status: cust.status },
      provider: e.provider,
      invoice_id: e.invoice_id,
      amount_due: e.amount_due ?? 0,
      currency: e.currency ?? "usd",
      state: "active",
      mode: e.type === "dispute_opened" ? "suspended" : sp.start_mode,
      suspension_reason:
        e.type === "dispute_opened" ? "dispute" : sp.start_mode === "suspended" ? "owner_outreach" : null,
      access_stage: "full",
      resolution: null,
      owner_id: cust.account_owner_id ?? null,
      next_step: { type: "provider_retry", at: iso(now + DAY), description: "Stripe Smart Retry #2" },
      attempt_count: e.attempt_count ?? 1,
      flags: [
        ...(matchedBy === "provisional" ? (["provisional_customer"] as const) : []),
        ...(e.hard_decline ? (["hard_decline"] as const) : []),
      ],
      policy_version: liveVersion,
      holdout: false,
      workflow_id: `recovery-${e.provider}-${e.invoice_id}`,
      version: 1,
      created_at: iso(now),
      updated_at: iso(now),
      resolved_at: null,
    };
    db.cases.unshift(c);
    cust.open_case_count = (cust.open_case_count ?? 0) + 1;
    if (matchedBy === "provisional") {
      unmatchedId = newId("unm");
      db.unmatched.push({
        id: unmatchedId,
        source: "stripe",
        record_kind: "event",
        candidate_keys: {
          stripe_customer_id: e.provider_customer_id,
          ...(e.metadata?.email_domain ? { email_domain: e.metadata.email_domain } : {}),
        },
        summary: `Stripe ${e.type} for $${((e.amount_due ?? 0) / 100).toFixed(2)}`,
        case_id: c.id,
        status: "open",
        linked_customer_id: null,
        resolved_by: null,
        batch_id: null,
        created_at: iso(now),
        resolved_at: null,
      });
      void emit("customer.unmatched", { unmatched_record: db.unmatched.at(-1) });
    }
    addTimeline(c, e.type, `${e.type.replaceAll("_", " ")}${e.decline_code ? `: ${e.decline_code}` : ""}`, gw);
    addTimeline(c, "case_opened", `Case opened under policy ${liveVersion}`, {
      type: "workflow",
      id: "recovery-worker",
      display_name: "Recovery workflow",
    });
    void emit("case.opened", { case: c });
    return json(201, {
      case_id: c.id,
      workflow_id: c.workflow_id,
      customer_id: cust.id,
      matched_by: matchedBy,
      case_created: true,
      unmatched_id: unmatchedId,
    } satisfies S["EventResult"]);
  }
  if (e.type === "payment_succeeded") {
    const prev = c.mode;
    Object.assign(c, {
      state: "resolved",
      resolution: "recovered",
      mode: null,
      suspension_reason: null,
      access_stage: "full",
      next_step: null,
      resolved_at: iso(now),
    });
    addTimeline(c, "payment_succeeded", "Payment succeeded", gw);
    addTimeline(
      c,
      "case_resolved",
      "Case resolved: recovered. Pending timers and messages cancelled.",
      { type: "workflow", id: "recovery-worker", display_name: "Recovery workflow" },
      { previous_mode: prev },
    );
    void emit("case.resolved", { case: c });
  } else {
    c.attempt_count = (c.attempt_count ?? 0) + (e.type === "payment_failed" ? 1 : 0);
    addTimeline(c, e.type, `${e.type.replaceAll("_", " ")}${e.decline_code ? `: ${e.decline_code}` : ""}`, gw);
  }
  touch(c);
  return json(200, {
    case_id: c.id,
    workflow_id: c.workflow_id,
    customer_id: c.customer.id,
    matched_by: "identity",
    case_created: false,
    unmatched_id: null,
  } satisfies S["EventResult"]);
});

// The contract and interactive docs, as the real API serves them.
const specPath = new URL("../../openapi.yaml", import.meta.url);
route(
  "GET",
  "/openapi.yaml",
  async () => new Response(await readFile(specPath), { headers: { "content-type": "application/yaml" } }),
  false,
);
route(
  "GET",
  "/docs",
  () =>
    new Response(
      `<!doctype html><html><head><title>Case API docs</title><meta charset="utf-8"/></head>
<body style="margin:0"><redoc spec-url="/openapi.yaml" hide-download-button="false"></redoc>
<script src="https://cdn.redoc.ly/redoc/latest/bundles/redoc.standalone.js"></script></body></html>`,
      { headers: { "content-type": "text/html" } },
    ),
  false,
);

// Dev helper (not in the contract): reset the seed data.
route(
  "POST",
  "/__reset",
  () => {
    db = buildSeed();
    idempotency.clear();
    batchRows.clear();
    for (const s of db.subscriptions) secrets.set(s.id, "whsec_" + randomBytes(16).toString("hex"));
    return json(200, { ok: true });
  },
  false,
);

// ───────────────────────── Dispatch ─────────────────────────
async function handle(req: Request): Promise<Response> {
  const url = new URL(req.url);
  const requestId = newId("req");
  const start = Date.now();
  let res: Response;
  try {
    const match = routes.filter((r) => r.pattern.test(url.pathname)).find((r) => r.method === req.method);
    if (!match) {
      throw routes.some((r) => r.pattern.test(url.pathname))
        ? new HttpError(405, "method_not_allowed", "Method not allowed")
        : notFound("Route");
    }
    const m = url.pathname.match(match.pattern)!;
    const params = Object.fromEntries(match.keys.map((k, i) => [k, decodeURIComponent(m[i + 1])]));
    const me = match.auth ? authenticate(req) : gatewayIdentity;
    // Reads sent as POST (no Idempotency-Key in the contract).
    const readOnlyPosts = ["/v1/policies/evaluate", "/v1/copilot/questions"];
    const isWrite =
      ["POST", "PUT", "PATCH"].includes(req.method) && match.auth && !readOnlyPosts.includes(url.pathname);
    let raw = "";
    const isMultipart = req.headers.get("content-type")?.includes("multipart/form-data");
    if (req.method !== "GET" && req.method !== "DELETE" && !isMultipart) raw = await req.text();
    const body = async () => {
      if (!raw) return {};
      try {
        return JSON.parse(raw);
      } catch {
        throw new HttpError(400, "bad_request", "Body is not valid JSON");
      }
    };
    if (isWrite) {
      const key = req.headers.get("idempotency-key");
      if (!key || key.length < 8)
        throw new HttpError(
          400,
          "idempotency_key_missing",
          "Idempotency-Key header required",
          "Every POST, PUT and PATCH needs an Idempotency-Key of 8 to 255 characters.",
        );
      const cacheKey = `${me.id}:${key}`;
      const hash = createHash("sha256").update(`${req.method} ${url.pathname} ${raw}`).digest("hex");
      const prior = idempotency.get(cacheKey);
      if (prior) {
        if (prior.hash !== hash)
          throw new HttpError(
            409,
            "idempotency_key_reused",
            "Idempotency key reused",
            "This key was used for a different request.",
          );
        res = json(prior.status, prior.body, { ...prior.headers, "idempotent-replayed": "true" });
      } else {
        res = await match.handler({ req, url, params, me, requestId, idemKey: key, body });
        if (res.status < 500 && res.headers.get("content-type")?.includes("json")) {
          const clone = res.clone();
          const txt = await clone.text();
          idempotency.set(cacheKey, {
            hash,
            status: res.status,
            body: txt ? JSON.parse(txt) : undefined,
            headers: res.headers.get("x-stub") ? { "x-stub": "true" } : {},
          });
        }
      }
    } else {
      res = await match.handler({ req, url, params, me, requestId, idemKey: "", body });
    }
  } catch (e) {
    if (e instanceof HttpError) res = problem(e, requestId);
    else {
      console.error(e);
      res = problem(new HttpError(500, "internal", "Internal error", (e as Error).message), requestId);
    }
  }
  res.headers.set("x-request-id", requestId);
  console.log(`${req.method} ${url.pathname}${url.search} → ${res.status} (${Date.now() - start}ms)`);
  return res;
}

// node:http ↔ fetch Request/Response adapter
createServer(async (nreq: IncomingMessage, nres: ServerResponse) => {
  const chunks: Buffer[] = [];
  for await (const c of nreq) chunks.push(c as Buffer);
  const headers = new Headers();
  for (const [k, v] of Object.entries(nreq.headers)) if (typeof v === "string") headers.set(k, v);
  const req = new Request(`http://localhost:${PORT}${nreq.url}`, {
    method: nreq.method,
    headers,
    body: ["GET", "HEAD"].includes(nreq.method ?? "GET") ? undefined : Buffer.concat(chunks),
  });
  const res = await handle(req);
  nres.writeHead(res.status, Object.fromEntries(res.headers));
  nres.end(Buffer.from(await res.arrayBuffer()));
}).listen(PORT, () => {
  console.log(
    `Mock Case API on http://localhost:${PORT}  (tokens: dev-owner, dev-support, dev-finance, dev-admin, dev-gateway)`,
  );
});
