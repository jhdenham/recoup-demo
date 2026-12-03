"use client";

import { useActionState, useState } from "react";
import { btn, ProblemCard } from "@/components/ui";
import { commitBatch, type UploadState } from "../actions";

export function CommitButton({ batchId }: { batchId: string }) {
  const [key] = useState(() => crypto.randomUUID());
  const [state, formAction, pending] = useActionState<UploadState, FormData>(commitBatch.bind(null, batchId), {});
  return (
    <div className="space-y-2">
      <form action={formAction}>
        <input type="hidden" name="idempotency_key" value={key} />
        <button className={btn.primary} disabled={pending}>
          {pending ? "Committing…" : "Commit import"}
        </button>
      </form>
      {state.problem && <ProblemCard problem={state.problem} />}
    </div>
  );
}
