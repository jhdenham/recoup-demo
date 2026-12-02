"use client";

import { useActionState, useState } from "react";
import type { components } from "@/lib/api/schema";
import { btn, input, label, ProblemCard, StatusTag } from "@/components/ui";
import { submitWithoutReset } from "@/components/use-submit";
import { takeAction, type FormState } from "./actions";

type ActionType = components["schemas"]["ActionType"];

const META: Record<ActionType, { label: string; help: string; temporal: string; status?: "stubbed" | "planned" }> = {
  start_outreach: {
    label: "Start outreach",
    help: "You're contacting the customer. Automated messages are held while you do.",
    temporal: "Signal outreach_started",
  },
  log_outcome: {
    label: "Log outcome",
    help: "Record what the customer said. The workflow checks it against policy.",
    temporal: "Update log_owner_outcome",
  },
  pause: {
    label: "Pause collection",
    help: "Stop automatic collection for a few days, for example during a billing question.",
    temporal: "Update support_action",
  },
  resume: {
    label: "Resume collection",
    help: "Restart collection. On Stripe this resumes in managed mode until A1 is verified.",
    temporal: "Update support_action",
  },
  extend_grace: { label: "Extend grace", help: "Push the next access change back.", temporal: "Update support_action" },
  waive: { label: "Waive", help: "Waive a late fee, or undo an access downgrade.", temporal: "Update support_action" },
  assign_owner: {
    label: "Assign owner",
    help: "Hand the case to another account owner.",
    temporal: "Signal owner_assigned",
    status: "stubbed",
  },
  write_off: {
    label: "Write off",
    help: "Write off part or all of the balance.",
    temporal: "Update support_action",
    status: "planned",
  },
};

const today = () => new Date().toISOString().slice(0, 10);
const inDays = (n: number) => new Date(Date.now() + n * 86_400_000).toISOString().slice(0, 10);

export function ActionPanel({ caseId, allowed }: { caseId: string; allowed: ActionType[] }) {
  const [picked, setType] = useState<ActionType | undefined>(allowed[0]);
  const type = picked && allowed.includes(picked) ? picked : allowed[0];
  const [key, setKey] = useState(() => crypto.randomUUID());
  const [outcome, setOutcome] = useState("promise_to_pay");
  const [done, setDone] = useState(0); // bumps after a success to clear the form
  const [state, formAction, pending] = useActionState<FormState, FormData>(
    async (prev, form) => {
      const result = await takeAction(caseId, prev, form);
      // Keep the key only when the outcome is unknown (network error or 5xx), so a retry can't apply twice.
      // Any definite answer, success or a 4xx, means the next submit is a new request.
      if (result.ok || (result.problem && result.problem.status < 500)) setKey(crypto.randomUUID());
      if (result.ok) setDone((n) => n + 1);
      return result;
    },
    { ok: false },
  );

  if (!allowed.length) return <p className="text-sm text-slate-500">No actions are available to you on this case.</p>;
  const meta = type ? META[type] : undefined;

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-1.5">
        {allowed.map((t) => (
          <button
            key={t}
            type="button"
            onClick={() => setType(t)}
            className={`rounded-md border px-2.5 py-1 text-xs font-medium ${t === type ? "border-slate-900 bg-slate-900 text-white" : "border-slate-300 bg-white text-slate-700 hover:bg-slate-50"}`}
          >
            {META[t].label}
          </button>
        ))}
      </div>

      {type && meta && (
        <form onSubmit={submitWithoutReset(formAction)} className="space-y-3" key={`${type}-${done}`}>
          <input type="hidden" name="type" value={type} />
          <input type="hidden" name="idempotency_key" value={key} />
          <p className="text-sm text-slate-600">{meta.help}</p>
          <p className="flex items-center gap-2 font-mono text-[11px] text-slate-500">
            {meta.temporal} {meta.status && <StatusTag status={meta.status} />}
          </p>

          {type === "start_outreach" && (
            <Field name="channel" title="Channel">
              <select name="channel" className={input} defaultValue="phone">
                <option value="phone">Phone</option>
                <option value="email">Email</option>
                <option value="meeting">Meeting</option>
                <option value="other">Other</option>
              </select>
            </Field>
          )}
          {type === "log_outcome" && (
            <>
              <Field name="outcome" title="Outcome">
                <select name="outcome" className={input} value={outcome} onChange={(e) => setOutcome(e.target.value)}>
                  <option value="promise_to_pay">Promise to pay</option>
                  <option value="card_updated">Card updated</option>
                  <option value="dispute">Disputes the charge</option>
                  <option value="churn_risk">Churn risk</option>
                  <option value="no_response">No response</option>
                </select>
              </Field>
              {outcome === "promise_to_pay" && (
                <Field name="promise_date" title="Promised payment date">
                  <input
                    type="date"
                    name="promise_date"
                    required
                    min={today()}
                    defaultValue={inDays(7)}
                    className={input}
                  />
                </Field>
              )}
            </>
          )}
          {type === "pause" && (
            <Field name="pause_days" title="Pause for (days)">
              <input type="number" name="pause_days" min={1} max={30} defaultValue={7} className={input} />
            </Field>
          )}
          {type === "extend_grace" && (
            <Field name="extra_days" title="Extra days">
              <input type="number" name="extra_days" min={1} max={30} defaultValue={7} className={input} />
            </Field>
          )}
          {type === "waive" && (
            <Field name="waive" title="Waive">
              <select name="waive" className={input} defaultValue="access_downgrade">
                <option value="access_downgrade">Access downgrade (restore full access)</option>
                <option value="late_fee">Late fee</option>
              </select>
            </Field>
          )}
          {type === "assign_owner" && (
            <Field name="owner_id" title="New owner">
              <select name="owner_id" className={input} defaultValue="usr_owner_marco">
                <option value="usr_owner_dana">Dana Ortiz</option>
                <option value="usr_owner_marco">Marco Bianchi</option>
              </select>
            </Field>
          )}
          {type === "write_off" && (
            <Field name="amount" title="Amount (USD)">
              <input type="number" name="amount" step="0.01" min={0.01} className={input} required />
            </Field>
          )}

          <Field name="reason" title="Reason (goes in the audit log)">
            <textarea
              name="reason"
              rows={2}
              required
              minLength={3}
              className={input}
              placeholder="e.g. CFO confirmed payment by wire next week"
            />
          </Field>

          <button type="submit" disabled={pending} className={btn.primary}>
            {pending ? "Sending…" : meta.label}
          </button>
        </form>
      )}

      {state.problem && <ProblemCard problem={state.problem} />}
      {state.ok && state.message && (
        <p className="rounded-md bg-emerald-50 px-3 py-2 text-sm text-emerald-800">{state.message}</p>
      )}
    </div>
  );
}

function Field({ title, children }: { name: string; title: string; children: React.ReactNode }) {
  return (
    <label className="block">
      <span className={label}>{title}</span>
      {children}
    </label>
  );
}
