"use client";

import { useActionState, useState } from "react";
import { btn, input, ProblemCard } from "@/components/ui";
import { submitWithoutReset } from "@/components/use-submit";
import { uploadCsv, type UploadState } from "./actions";

export function UploadForm() {
  const [key, setKey] = useState(() => crypto.randomUUID());
  const [state, action, pending] = useActionState<UploadState, FormData>(async (prev, form) => {
    const result = await uploadCsv(prev, form);
    if (result.problem && result.problem.status < 500) setKey(crypto.randomUUID());
    return result;
  }, {});
  return (
    <form onSubmit={submitWithoutReset(action)} className="space-y-3">
      <input type="hidden" name="idempotency_key" value={key} />
      <input type="file" name="file" accept=".csv,text/csv" required className={input} />
      <button className={btn.primary} disabled={pending}>
        {pending ? "Uploading…" : "Upload and dry run"}
      </button>
      {state.problem && <ProblemCard problem={state.problem} />}
    </form>
  );
}
