// Seed data for the mock Case API. Everything here is fictional.
import type { components } from "../src/lib/api/schema";

type S = components["schemas"];

// ── IDs: prefix + 26-char Crockford base32 (ULID-shaped, sorts by time) ──
const B32 = "0123456789ABCDEFGHJKMNPQRSTVWXYZ";
let lastMs = 0;
let seq = 0;
export function newId(prefix: string, at = Date.now()): string {
  if (at === lastMs) seq++;
  else {
    lastMs = at;
    seq = 0;
  }
  let t = at;
  let time = "";
  for (let i = 0; i < 10; i++) {
    time = B32[t % 32] + time;
    t = Math.floor(t / 32);
  }
  let rand = "";
  for (let i = 0; i < 16; i++) rand += B32[Math.floor(Math.random() * 32)];
  // keep IDs created in the same millisecond in order
  rand = B32[seq % 32] + rand.slice(1);
  return `${prefix}_${time}${rand}`;
}

const DAY = 86_400_000;
const HOUR = 3_600_000;
export const iso = (ms: number) => new Date(ms).toISOString();

// ── Personas (dev tokens: "dev-<persona>") ──
export type PersonaKey = "owner" | "support" | "finance" | "admin";
export const personas: Record<PersonaKey, S["Me"]> = {
  owner: {
    id: "usr_owner_dana",
    display_name: "Dana Ortiz",
    role: "account_owner",
    scopes: ["cases:read", "cases:act", "customers:read", "metrics:read"],
    owner_scoped: true,
  },
  support: {
    id: "usr_support_priya",
    display_name: "Priya Shah",
    role: "support_agent",
    scopes: ["cases:read", "cases:act", "customers:read", "ingest:read", "ingest:write", "audit:read"],
    owner_scoped: false,
  },
  finance: {
    id: "usr_finance_lee",
    display_name: "Lee Chen",
    role: "finance",
    scopes: [
      "cases:read",
      "cases:write_off",
      "customers:read",
      "policies:read",
      "policies:write",
      "audit:read",
      "metrics:read",
    ],
    owner_scoped: false,
  },
  admin: {
    id: "usr_admin_sam",
    display_name: "Sam Rivera",
    role: "admin",
    scopes: [
      "cases:read",
      "cases:act",
      "cases:write_off",
      "customers:read",
      "customers:write",
      "ingest:read",
      "ingest:write",
      "ingest:admin",
      "policies:read",
      "policies:write",
      "policies:publish",
      "audit:read",
      "metrics:read",
      "webhooks:manage",
    ],
    owner_scoped: false,
  },
};

export const ownerNames: Record<string, string> = {
  usr_owner_dana: "Dana Ortiz",
  usr_owner_marco: "Marco Bianchi",
  usr_support_priya: "Priya Shah",
  usr_finance_lee: "Lee Chen",
  usr_admin_sam: "Sam Rivera",
};

// ── Policies ──
export const liveVersion = "2026-11-28.1";
export function seedPolicies(now: number): S["Policy"][] {
  // Thresholds for the snapshot's derived flags (the same in every segment).
  const flagThresholds = {
    late_payment_count: 2,
    late_payment_window_days: 365,
    usage_decline_pct: 30,
    usage_window_days: 30,
  };
  const live: S["Policy"] = {
    version: liveVersion,
    status: "live",
    notes: "Enterprise owners get 14 days for a promise to pay.",
    created_by: "usr_finance_lee",
    created_at: iso(now - 4 * DAY),
    published_at: iso(now - 4 * DAY + 6 * HOUR),
    default_segment: "managed",
    segments: {
      self_serve: {
        start_mode: "delegated",
        grace_days: 7,
        retry_schedule_days: [1, 3, 5, 7],
        access_stages: [
          { stage: "read_only", after_days: 7 },
          { stage: "locked", after_days: 21 },
        ],
        owner_outreach: false,
        owner_silence_days: 1,
        max_promise_days: 0,
        pause_on_open_billing_ticket: true,
        high_value_threshold: 0,
        ...flagThresholds,
      },
      managed: {
        start_mode: "delegated",
        grace_days: 14,
        retry_schedule_days: [2, 5, 9, 14],
        access_stages: [
          { stage: "read_only", after_days: 21 },
          { stage: "locked", after_days: 45 },
        ],
        owner_outreach: true,
        owner_silence_days: 5,
        max_promise_days: 10,
        pause_on_open_billing_ticket: true,
        high_value_threshold: 300000,
        ...flagThresholds,
      },
      enterprise: {
        start_mode: "suspended",
        grace_days: 30,
        retry_schedule_days: [7, 14, 21],
        access_stages: [{ stage: "read_only", after_days: 60 }],
        owner_outreach: true,
        owner_silence_days: 3,
        max_promise_days: 14,
        pause_on_open_billing_ticket: true,
        high_value_threshold: 500000,
        ...flagThresholds,
      },
    },
  };
  const old: S["Policy"] = {
    ...structuredClone(live),
    version: "2026-10-14.1",
    status: "retired",
    notes: "First version. Enterprise promise limit was 7 days.",
    created_at: iso(now - 49 * DAY),
    published_at: iso(now - 48 * DAY),
  };
  old.segments.enterprise!.max_promise_days = 7;
  return [live, old];
}

// ── Customers, identities, facts ──
type CustomerSeed = {
  key: string;
  name: string;
  segment: S["Segment"];
  owner: string | null;
  status?: S["CustomerStatus"];
  stripe: string;
  crm?: string;
  latePayments?: number;
  openTicket?: string;
};

const customerSeeds: CustomerSeed[] = [
  {
    key: "northwind",
    name: "Northwind Analytics",
    segment: "enterprise",
    owner: "usr_owner_dana",
    stripe: "cus_Qx81NwAnLy7ix",
    crm: "001Nw00000A1",
    latePayments: 3,
  },
  {
    key: "brightline",
    name: "Brightline Health",
    segment: "managed",
    owner: "usr_owner_dana",
    stripe: "cus_Qx81BrHl22kd",
    crm: "001Bh00000B2",
    latePayments: 1,
  },
  {
    key: "quillon",
    name: "Quillon Software",
    segment: "managed",
    owner: "usr_owner_dana",
    stripe: "cus_Qx81QuSw91ab",
    crm: "001Qs00000C3",
    openTicket: "https://support.example.com/tickets/48213",
  },
  {
    key: "halcyon",
    name: "Halcyon Logistics",
    segment: "managed",
    owner: "usr_owner_marco",
    stripe: "cus_Qx81HaLg55zz",
    crm: "001Hl00000D4",
    openTicket: "https://support.example.com/tickets/48190",
  },
  {
    key: "orbital",
    name: "Orbital Freight",
    segment: "enterprise",
    owner: "usr_owner_marco",
    stripe: "cus_Qx81OrFr08qq",
    crm: "001Of00000E5",
  },
  { key: "fernway", name: "Fernway Studio", segment: "self_serve", owner: null, stripe: "cus_Qx81FeSt31mm" },
  {
    key: "copperleaf",
    name: "Copperleaf Bakery Co",
    segment: "self_serve",
    owner: null,
    stripe: "cus_Qx81CoBk77pp",
    latePayments: 2,
  },
  { key: "juniper", name: "Juniper Labs", segment: "self_serve", owner: null, stripe: "cus_Qx81JuLb12tt" },
  {
    key: "pinecrest",
    name: "Pinecrest Dental",
    segment: "self_serve",
    owner: null,
    stripe: "cus_Qx81PiDn64rr",
    latePayments: 4,
  },
  {
    key: "marlow",
    name: "Marlow & Finch",
    segment: "managed",
    owner: "usr_owner_dana",
    stripe: "cus_Qx81MaFn40cc",
    crm: "001Mf00000F6",
  },
  {
    key: "acme",
    name: "acme-labs.io (provisional)",
    segment: "managed",
    owner: null,
    status: "provisional",
    stripe: "cus_Qx99ZzUnknown",
  },
];

// ── Cases ──
type CaseSeed = {
  customer: string;
  kind: S["CaseKind"];
  amount: number;
  ageDays: number;
  state: S["CaseState"];
  mode: S["RecoveryMode"] | null;
  reason?: S["SuspensionReason"];
  access: S["AccessStage"];
  resolution?: S["Resolution"];
  attempts: number;
  next?: { type: S["NextStep"]["type"]; inHours: number; description: string };
  flags?: S["Case"]["flags"];
  holdout?: boolean;
  invoice: string;
};

const caseSeeds: CaseSeed[] = [
  {
    customer: "northwind",
    kind: "failed_payment",
    amount: 1_200_000,
    ageDays: 1.2,
    state: "active",
    mode: "suspended",
    reason: "owner_outreach",
    access: "full",
    attempts: 1,
    next: { type: "owner_reminder", inHours: 50, description: "Remind Dana if no outreach is logged" },
    flags: ["high_value"],
    invoice: "in_1QXyZ2NwAnLy7ix",
  },
  {
    customer: "brightline",
    kind: "overdue_invoice",
    amount: 340_000,
    ageDays: 6,
    state: "active",
    mode: "delegated",
    access: "full",
    attempts: 2,
    next: { type: "provider_retry", inHours: 20, description: "Stripe Smart Retry #3" },
    flags: ["high_value"],
    invoice: "in_1QXb81BrHl22kd",
  },
  {
    customer: "quillon",
    kind: "failed_payment",
    amount: 125_000,
    ageDays: 3,
    state: "active",
    mode: "suspended",
    reason: "support_pause",
    access: "full",
    attempts: 1,
    next: {
      type: "resume_collection",
      inHours: 96,
      description: "Resume when the billing ticket closes, or in 4 days",
    },
    flags: ["open_billing_ticket"],
    invoice: "in_1QXc11QuSw91ab",
  },
  {
    customer: "marlow",
    kind: "failed_payment",
    amount: 89_000,
    ageDays: 0.3,
    state: "active",
    mode: "delegated",
    access: "full",
    attempts: 1,
    next: { type: "provider_retry", inHours: 40, description: "Stripe Smart Retry #2" },
    invoice: "in_1QXd52MaFn40cc",
  },
  {
    customer: "halcyon",
    kind: "failed_payment",
    amount: 580_000,
    ageDays: 8,
    state: "active",
    mode: "suspended",
    reason: "support_pause",
    access: "full",
    attempts: 3,
    next: { type: "resume_collection", inHours: 30, description: "Pause ends; resume in managed mode" },
    flags: ["open_billing_ticket", "high_value"],
    invoice: "in_1QXe90HaLg55zz",
  },
  {
    customer: "orbital",
    kind: "dispute",
    amount: 2_200_000,
    ageDays: 4,
    state: "active",
    mode: "suspended",
    reason: "dispute",
    access: "full",
    attempts: 0,
    next: { type: "close", inHours: 24 * 9, description: "Dispute response due in the Stripe dashboard" },
    flags: ["high_value"],
    invoice: "in_1QXf33OrFr08qq",
  },
  {
    customer: "fernway",
    kind: "failed_payment",
    amount: 4_900,
    ageDays: 2,
    state: "active",
    mode: "delegated",
    access: "full",
    attempts: 2,
    next: { type: "provider_retry", inHours: 26, description: "Stripe Smart Retry #3" },
    invoice: "in_1QXg71FeSt31mm",
  },
  {
    customer: "copperleaf",
    kind: "failed_payment",
    amount: 9_900,
    ageDays: 9,
    state: "active",
    mode: "managed",
    access: "read_only",
    attempts: 4,
    next: { type: "access_downgrade", inHours: 24 * 12, description: "Lock access on day 21" },
    flags: ["hard_decline"],
    invoice: "in_1QXh02CoBk77pp",
  },
  {
    customer: "acme",
    kind: "failed_payment",
    amount: 48_000,
    ageDays: 0.8,
    state: "active",
    mode: "delegated",
    access: "full",
    attempts: 1,
    next: { type: "provider_retry", inHours: 30, description: "Stripe Smart Retry #2 (cautious default policy)" },
    flags: ["provisional_customer"],
    invoice: "in_1QXi44AcLb00zz",
  },
  {
    customer: "juniper",
    kind: "failed_payment",
    amount: 2_900,
    ageDays: 5,
    state: "resolved",
    mode: null,
    access: "full",
    resolution: "recovered",
    attempts: 2,
    invoice: "in_1QXj18JuLb12tt",
  },
  {
    customer: "pinecrest",
    kind: "failed_payment",
    amount: 7_900,
    ageDays: 26,
    state: "resolved",
    mode: null,
    access: "locked",
    resolution: "account_suspended",
    attempts: 4,
    holdout: true,
    invoice: "in_1QXk77PiDn64rr",
  },
];

export type Store = ReturnType<typeof buildSeed>;

export function buildSeed(now = Date.now()) {
  const customers: S["Customer"][] = [];
  const identities: S["Identity"][] = [];
  const facts: S["Fact"][] = [];
  const custByKey: Record<string, S["Customer"]> = {};

  for (const c of customerSeeds) {
    const created = now - 200 * DAY;
    const cust: S["Customer"] = {
      id: newId("cus", created),
      display_name: c.name,
      segment: c.segment,
      account_owner_id: c.owner,
      status: c.status ?? "active",
      merged_into_id: null,
      open_case_count: 0,
      created_at: iso(created),
      updated_at: iso(now - 3 * DAY),
    };
    customers.push(cust);
    custByKey[c.key] = cust;
    identities.push({
      id: newId("idn"),
      customer_id: cust.id,
      source: "stripe",
      id_type: "customer",
      external_id: c.stripe,
      linked_by: c.status === "provisional" ? "rule" : "import",
      batch_id: null,
    });
    if (c.crm)
      identities.push({
        id: newId("idn"),
        customer_id: cust.id,
        source: "crm",
        id_type: "account",
        external_id: c.crm,
        linked_by: "import",
        batch_id: null,
      });
    for (let i = 0; i < (c.latePayments ?? 0); i++) {
      facts.push({
        id: newId("fct"),
        customer_id: cust.id,
        fact_type: "payment",
        schema_version: 1,
        as_of: iso(now - (40 + i * 60) * DAY),
        value: { event: "paid_late", amount: 100000, currency: "usd", days_late: 6 + i * 3 },
        source: "stripe",
        source_ref: `ch_seed_${c.key}_${i}`,
        batch_id: null,
      });
    }
    facts.push({
      id: newId("fct"),
      customer_id: cust.id,
      fact_type: "support",
      schema_version: 1,
      as_of: iso(now - 2 * DAY),
      value: c.openTicket
        ? {
            open_billing_ticket: true,
            category: "billing_complaint",
            ticket_url: c.openTicket,
            opened_at: iso(now - 4 * DAY),
          }
        : { open_billing_ticket: false },
      source: c.openTicket ? "zendesk" : "csv",
      source_ref: `sup_seed_${c.key}`,
      batch_id: null,
    });
  }

  const cases: S["Case"][] = [];
  const timeline: S["TimelineEntry"][] = [];
  const system: S["Actor"] = { type: "workflow", id: "recovery-worker", display_name: "Recovery workflow" };
  const policyActor: S["Actor"] = { type: "policy", id: liveVersion, display_name: `Policy ${liveVersion}` };
  const gateway: S["Actor"] = { type: "service", id: "event-gateway", display_name: "Event gateway" };

  for (const s of caseSeeds) {
    const cust = custByKey[s.customer];
    const opened = now - s.ageDays * DAY;
    const c: S["Case"] = {
      id: newId("cas", opened),
      kind: s.kind,
      customer: { id: cust.id, display_name: cust.display_name, segment: cust.segment, status: cust.status },
      provider: "stripe",
      invoice_id: s.invoice,
      amount_due: s.amount,
      currency: "usd",
      state: s.state,
      mode: s.mode,
      suspension_reason: s.reason ?? null,
      access_stage: s.access,
      resolution: s.resolution ?? null,
      owner_id: cust.account_owner_id ?? null,
      next_step: s.next
        ? { type: s.next.type, at: iso(now + s.next.inHours * HOUR), description: s.next.description }
        : null,
      attempt_count: s.attempts,
      flags: s.flags ?? [],
      policy_version: liveVersion,
      holdout: s.holdout ?? false,
      workflow_id: `recovery-stripe-${s.invoice}`,
      version: 3,
      created_at: iso(opened),
      updated_at: iso(opened + 2 * HOUR),
      resolved_at: s.state === "resolved" ? iso(opened + 3 * DAY) : null,
    };
    cases.push(c);
    if (s.state !== "resolved") cust.open_case_count = (cust.open_case_count ?? 0) + 1;

    const t = (
      at: number,
      type: S["TimelineEntry"]["type"],
      summary: string,
      actor: S["Actor"],
      data?: Record<string, unknown>,
    ) => timeline.push({ id: newId("tle", at), case_id: c.id, at: iso(at), type, summary, actor, data });

    const eventName =
      s.kind === "dispute" ? "dispute_opened" : s.kind === "overdue_invoice" ? "invoice_overdue" : "payment_failed";
    t(
      opened,
      eventName,
      s.kind === "dispute"
        ? "Chargeback opened in Stripe (product_not_received)"
        : s.kind === "overdue_invoice"
          ? "Invoice 15 days past due"
          : "Card payment failed: insufficient_funds",
      gateway,
    );
    t(opened + 1000, "case_opened", `Case opened under policy ${liveVersion}${c.holdout ? " (holdout)" : ""}`, system);
    const startMode = s.reason === "owner_outreach" ? "suspended" : (s.mode ?? "delegated");
    t(
      opened + 2000,
      "mode_changed",
      `Mode set to ${startMode}${s.reason ? ` (${s.reason.replaceAll("_", " ")})` : ""}`,
      policyActor,
      { mode: startMode },
    );
    if (cust.account_owner_id && cust.segment !== "self_serve") {
      t(
        opened + 60_000,
        "owner_alerted",
        `${ownerNames[cust.account_owner_id]} alerted in Slack and a CRM task was created`,
        system,
      );
    }
    if (s.flags?.includes("open_billing_ticket")) {
      t(opened + 90_000, "action_recorded", "Collection paused: open billing ticket", policyActor);
    }
    if (s.flags?.includes("provisional_customer")) {
      t(
        opened + 1500,
        "case_opened",
        "No customer matched cus_Qx99ZzUnknown; opened under a provisional customer",
        system,
      );
    }
    if (s.mode === "delegated" || s.mode === "managed") {
      t(opened + 12 * HOUR, "notice_sent", "Payment failed email sent with card update link", system);
    }
    if (s.access === "read_only" || s.access === "locked") {
      t(opened + 7 * DAY, "access_changed", "Access set to read-only (day 7)", policyActor, {
        access_stage: "read_only",
      });
    }
    if (s.access === "locked")
      t(opened + 21 * DAY, "access_changed", "Access locked (day 21)", policyActor, { access_stage: "locked" });
    if (s.resolution === "recovered") {
      t(opened + 3 * DAY, "payment_succeeded", "Payment succeeded on retry #2", gateway);
      t(opened + 3 * DAY + 1000, "case_resolved", "Case resolved: recovered", system);
    }
    if (s.resolution === "account_suspended")
      t(opened + 3 * DAY, "case_resolved", "Case resolved: account suspended after final notice", system);
  }

  const northwind = cases[0];
  const acmeCase = cases.find((c) => c.flags?.includes("provisional_customer"))!;

  const recommendations: S["Recommendation"][] = [
    {
      id: newId("rec", now - DAY),
      case_id: northwind.id,
      suggestion: { mode: "suspended", grace_days: 0, offer_extension: false, route_to: "account_owner" },
      reasons: [
        "Three late payments in the last 12 months.",
        "Weekly active seats down 38% over 60 days.",
        "Enterprise segment, so an owner call comes before any access change.",
      ],
      facts_as_of: iso(now - 2 * DAY),
      snapshot_hash: "sha256:9b1f0c4e",
      policy_version: liveVersion,
      model: "rules",
      within_policy_limits: true,
      decision: null,
      decided_by: null,
      decided_at: null,
      created_at: iso(now - DAY),
    },
  ];

  const unmatched: S["UnmatchedRecord"][] = [
    {
      id: newId("unm", now - 0.8 * DAY),
      source: "stripe",
      record_kind: "event",
      candidate_keys: { stripe_customer_id: "cus_Qx99ZzUnknown", email_domain: "acme-labs.io" },
      summary: "Stripe invoice.payment_failed for $480.00",
      case_id: acmeCase.id,
      status: "open",
      linked_customer_id: null,
      resolved_by: null,
      batch_id: null,
      created_at: iso(now - 0.8 * DAY),
      resolved_at: null,
    },
    {
      id: newId("unm", now - 1.5 * DAY),
      source: "zendesk",
      record_kind: "fact",
      candidate_keys: { zendesk_org_id: "zd_org_88123", email_domain: "brightline-health.com" },
      summary: "Billing ticket opened (category: billing_complaint)",
      case_id: null,
      status: "open",
      linked_customer_id: null,
      resolved_by: null,
      batch_id: null,
      created_at: iso(now - 1.5 * DAY),
      resolved_at: null,
    },
    {
      id: newId("unm", now - 6 * DAY),
      source: "csv",
      record_kind: "customer",
      candidate_keys: { external_id: "crm-7781", display_name: "Tessellate Inc" },
      summary: "Roster row 112: no Stripe customer ID",
      case_id: null,
      status: "open",
      linked_customer_id: null,
      resolved_by: null,
      batch_id: null,
      created_at: iso(now - 6 * DAY),
      resolved_at: null,
    },
  ];

  const mappingRules: S["MappingRule"][] = [
    {
      id: newId("mpr"),
      source: "stripe",
      field_path: "metadata.crm_account_id",
      id_type: "account",
      priority: 10,
      active: true,
    },
    {
      id: newId("mpr"),
      source: "stripe",
      field_path: "email_domain",
      id_type: "email_domain",
      priority: 90,
      active: true,
    },
  ];

  const batches: S["Batch"][] = [
    {
      id: newId("bat", now - 6 * DAY),
      kind: "csv",
      status: "committed",
      dry_run: false,
      filename: "roster-2026-11-26.csv",
      rows_in: 214,
      rows_matched: 211,
      rows_unmatched: 1,
      rows_errored: 2,
      match_rate: 0.986,
      errors: [
        { row: 57, field: "segment", message: "'smb' is not one of self_serve, managed, enterprise" },
        { row: 140, field: "account_owner_email", message: "not a valid email" },
      ],
      workflow_id: null,
      created_by: { type: "user", id: "usr_admin_sam", display_name: "Sam Rivera" },
      created_at: iso(now - 6 * DAY),
      committed_at: iso(now - 6 * DAY + 5 * 60_000),
    },
  ];
  batches[0].workflow_id = `import-${batches[0].id}`;

  const subscriptions: S["WebhookSubscription"][] = [
    {
      id: newId("whs", now - 10 * DAY),
      url: "https://crm.example.com/hooks/recovery",
      events: ["case.opened", "case.mode_changed", "case.action_recorded", "case.resolved"],
      description: "CRM sync (Salesforce connector, future phase)",
      active: true,
      created_at: iso(now - 10 * DAY),
    },
  ];
  const deliveries: S["WebhookDelivery"][] = [];
  const addDelivery = (
    type: S["WebhookEventType"],
    at: number,
    status: S["DeliveryStatus"] = "succeeded",
    code: number | null = 200,
  ) =>
    deliveries.push({
      id: newId("whd", at),
      subscription_id: subscriptions[0].id,
      event_id: newId("evt", at),
      event_type: type,
      status,
      attempts: status === "succeeded" ? 1 : 3,
      last_response_status: code,
      last_error: status === "failed" ? "HTTP 503 from receiver" : null,
      next_attempt_at: null,
      created_at: iso(at),
    });
  addDelivery("case.opened", now - 1.2 * DAY);
  addDelivery("case.mode_changed", now - 1.2 * DAY + 2000);
  addDelivery("case.opened", now - 0.8 * DAY, "failed", 503);
  addDelivery("case.opened", now - 0.3 * DAY);

  const audit: S["AuditEvent"][] = [
    {
      id: newId("aud", now - 6 * DAY),
      at: iso(now - 6 * DAY),
      actor: { type: "user", id: "usr_admin_sam", display_name: "Sam Rivera" },
      client_id: "ops-console",
      action: "ingest.batch.commit",
      target: { type: "batch", id: batches[0].id },
      reason: null,
      outcome: "success",
      request_id: newId("req"),
    },
  ];

  return {
    customers,
    identities,
    facts,
    cases,
    timeline,
    actions: [] as S["Action"][],
    recommendations,
    unmatched,
    mappingRules,
    batches,
    policies: seedPolicies(now),
    subscriptions,
    deliveries,
    audit,
  };
}
