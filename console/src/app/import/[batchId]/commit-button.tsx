"use client";

import { useState } from "react";
import { useFormStatus } from "react-dom";
import { btn } from "@/components/ui";
import { commitBatch } from "../actions";

export function CommitButton({ batchId }: { batchId: string }) {
  const [key] = useState(() => crypto.randomUUID());
  return (
    <form action={commitBatch.bind(null, batchId)}>
      <input type="hidden" name="idempotency_key" value={key} />
      <Submit />
    </form>
  );
}

function Submit() {
  const { pending } = useFormStatus();
  return (
    <button className={btn.primary} disabled={pending}>
      {pending ? "Committing…" : "Commit import"}
    </button>
  );
}
