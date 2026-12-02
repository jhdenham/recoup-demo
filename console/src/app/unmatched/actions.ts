"use server";

import { refresh } from "next/cache";
import { api, asProblem, type Problem } from "@/lib/api/client";

export type LinkState = { ok?: boolean; problem?: Problem };

export async function linkRecord(unmatchedId: string, _prev: LinkState, form: FormData): Promise<LinkState> {
  const client = await api();
  const key = { "Idempotency-Key": String(form.get("idempotency_key")) };
  const reason = String(form.get("reason") ?? "") || undefined;
  const intent = form.get("intent");
  const { error, response } =
    intent === "ignore"
      ? await client.POST("/v1/unmatched/{unmatched_id}/ignore", {
          params: {
            path: { unmatched_id: unmatchedId },
            header: { "Idempotency-Key": `${key["Idempotency-Key"]}-ignore` },
          },
          body: { reason: reason ?? "" },
        })
      : await client.POST("/v1/unmatched/{unmatched_id}/link", {
          params: { path: { unmatched_id: unmatchedId }, header: key },
          body: { customer_id: String(form.get("customer_id")), reason },
        });
  if (error) return { problem: asProblem(error, response) };
  refresh();
  return { ok: true };
}
