"use client";

import { useActionState, useState } from "react";
import { btn, input, label, ProblemCard } from "@/components/ui";
import { submitWithoutReset } from "@/components/use-submit";
import { createSubscription, type CreateState } from "./actions";

const EVENTS = [
  "case.opened",
  "case.mode_changed",
  "case.access_changed",
  "case.action_recorded",
  "case.owner_assigned",
  "case.resolved",
  "customer.unmatched",
];

export function CreateForm() {
  const [key, setKey] = useState(() => crypto.randomUUID());
  const [done, setDone] = useState(0);
  const [state, action, pending] = useActionState<CreateState, FormData>(async (prev, form) => {
    const result = await createSubscription(prev, form);
    if (result.secret || (result.problem && result.problem.status < 500)) setKey(crypto.randomUUID());
    if (result.secret) setDone((n) => n + 1);
    return result;
  }, {});
  return (
    <div className="space-y-3">
      <form onSubmit={submitWithoutReset(action)} className="space-y-3" key={done}>
        <input type="hidden" name="idempotency_key" value={key} />
        <label className="block">
          <span className={label}>Endpoint URL</span>
          <input name="url" type="url" required placeholder="http://localhost:4020/hooks" className={input} />
        </label>
        <label className="block">
          <span className={label}>Description</span>
          <input name="description" placeholder="e.g. Webhook receiver demo" className={input} />
        </label>
        <fieldset>
          <legend className={label}>Events</legend>
          <div className="grid grid-cols-1 gap-1">
            {EVENTS.map((e) => (
              <label key={e} className="flex items-center gap-2 text-sm">
                <input type="checkbox" name="events" value={e} defaultChecked={e.startsWith("case.")} />{" "}
                <span className="font-mono text-xs">{e}</span>
              </label>
            ))}
          </div>
        </fieldset>
        <button className={btn.primary} disabled={pending}>
          {pending ? "Adding…" : "Add endpoint"}
        </button>
      </form>
      {state.problem && <ProblemCard problem={state.problem} />}
      {state.secret && (
        <div className="rounded-md bg-amber-50 p-3 text-sm text-amber-900">
          <p className="font-medium">Signing secret for {state.url}</p>
          <p className="mt-1 font-mono text-xs break-all">{state.secret}</p>
          <p className="mt-1 text-xs">Shown once. Store it in the receiver to verify signatures.</p>
        </div>
      )}
    </div>
  );
}
