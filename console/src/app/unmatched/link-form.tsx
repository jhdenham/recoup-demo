"use client";

import { useActionState, useState } from "react";
import { btn, input, ProblemCard } from "@/components/ui";
import { submitWithoutReset } from "@/components/use-submit";
import { linkRecord, type LinkState } from "./actions";

type Option = { id: string; name: string; segment: string };

export function LinkForm({ unmatchedId, customers }: { unmatchedId: string; customers: Option[] }) {
  const [key, setKey] = useState(() => crypto.randomUUID());
  const [query, setQuery] = useState("");
  const [state, action, pending] = useActionState<LinkState, FormData>(async (prev, form) => {
    const result = await linkRecord(unmatchedId, prev, form);
    if (result.problem && result.problem.status < 500) setKey(crypto.randomUUID());
    return result;
  }, {});
  const shown = customers.filter((c) => c.name.toLowerCase().includes(query.toLowerCase()));
  return (
    <form onSubmit={submitWithoutReset(action)} className="space-y-2">
      <input type="hidden" name="idempotency_key" value={key} />
      <input
        type="search"
        placeholder="Find a customer"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        className={input}
      />
      <select name="customer_id" required className={input} size={Math.min(5, Math.max(2, shown.length))}>
        {shown.map((c) => (
          <option key={c.id} value={c.id}>
            {c.name} ({c.segment.replace("_", "-")})
          </option>
        ))}
      </select>
      <input name="reason" placeholder="Reason (optional for link, required to ignore)" className={input} />
      <div className="flex gap-2">
        <button name="intent" value="link" className={btn.primary} disabled={pending}>
          Link to customer
        </button>
        <button
          name="intent"
          value="ignore"
          formNoValidate
          className={btn.secondary}
          disabled={pending}
          title="Stubbed in the contract"
        >
          Ignore
        </button>
      </div>
      {state.problem && <ProblemCard problem={state.problem} />}
    </form>
  );
}
