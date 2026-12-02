"use client";

import { useActionState } from "react";
import { ModeBadge } from "@/components/case-badges";
import { btn, input, label, ProblemCard } from "@/components/ui";
import { submitWithoutReset } from "@/components/use-submit";
import { evaluatePolicy, type EvalState } from "./actions";

export function TryIt({ version, customers }: { version: string; customers: { id: string; name: string }[] }) {
  const [state, action, pending] = useActionState<EvalState, FormData>(evaluatePolicy.bind(null, version), {});
  const d = state.decision;
  return (
    <div className="space-y-3">
      <p className="text-sm text-slate-600">
        See what this version would do for a customer, without touching any case.
      </p>
      <form onSubmit={submitWithoutReset(action)} className="space-y-2">
        <label className="block">
          <span className={label}>Customer</span>
          <select name="customer_id" className={input} required>
            {customers.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
              </option>
            ))}
          </select>
        </label>
        <label className="block">
          <span className={label}>Amount due (USD)</span>
          <input name="amount" type="number" min={0} step="0.01" defaultValue={12000} className={input} />
        </label>
        <button className={btn.primary} disabled={pending}>
          {pending ? "Evaluating…" : "Evaluate"}
        </button>
      </form>
      {state.problem && <ProblemCard problem={state.problem} />}
      {d && (
        <div className="space-y-2 rounded-md bg-slate-50 p-3 text-sm">
          <p className="flex items-center gap-2">
            Starts <ModeBadge mode={d.start_mode} /> with {d.grace_days} days grace
          </p>
          <ul className="list-disc space-y-1 pl-5 text-slate-700">
            {d.reasons.map((r) => (
              <li key={r}>{r}</li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
