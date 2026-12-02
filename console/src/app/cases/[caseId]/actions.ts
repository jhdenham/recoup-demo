"use server";

import { refresh } from "next/cache";
import { api, asProblem, type Problem, type Schemas } from "@/lib/api/client";

export type FormState = { ok: boolean; message?: string; problem?: Problem; at?: number };

const str = (f: FormData, k: string) => String(f.get(k) ?? "").trim();
const int = (f: FormData, k: string) => Number.parseInt(str(f, k), 10);

/** Builds a typed ActionRequest from the form, then POSTs it with the form's Idempotency-Key. */
export async function takeAction(caseId: string, _prev: FormState, form: FormData): Promise<FormState> {
  const type = str(form, "type") as Schemas["ActionType"];
  const reason = str(form, "reason");
  let body: Schemas["ActionRequest"];
  switch (type) {
    case "start_outreach":
      body = { type, reason, channel: (str(form, "channel") || "email") as "phone" | "email" | "meeting" | "other" };
      break;
    case "log_outcome": {
      const outcome = str(form, "outcome") as Schemas["LogOutcomeAction"]["outcome"];
      body = {
        type,
        reason,
        outcome,
        ...(outcome === "promise_to_pay" && { promise_date: str(form, "promise_date") }),
      };
      break;
    }
    case "pause":
      body = { type, reason, pause_days: int(form, "pause_days") };
      break;
    case "extend_grace":
      body = { type, reason, extra_days: int(form, "extra_days") };
      break;
    case "waive":
      body = { type, reason, waive: str(form, "waive") as "late_fee" | "access_downgrade" };
      break;
    case "assign_owner":
      body = { type, reason, owner_id: str(form, "owner_id") };
      break;
    case "write_off":
      body = { type, reason, amount: Math.round(Number(str(form, "amount")) * 100) };
      break;
    default:
      body = { type: "resume", reason };
  }

  const client = await api();
  const { data, error, response } = await client.POST("/v1/cases/{case_id}/actions", {
    params: { path: { case_id: caseId }, header: { "Idempotency-Key": str(form, "idempotency_key") } },
    body,
  });
  if (error || !data) return { ok: false, problem: asProblem(error, response), at: Date.now() };
  refresh();
  const replay = response.headers.get("idempotent-replayed") === "true";
  return {
    ok: true,
    at: Date.now(),
    message: `${data.status === "accepted" ? "Sent to the workflow (signal)" : "Applied by the workflow (Update)"}${replay ? ", replayed from an earlier identical request" : ""}.`,
  };
}

export async function decideRecommendation(
  caseId: string,
  recommendationId: string,
  decision: "accepted" | "overridden",
  form: FormData,
) {
  const client = await api();
  await client.POST("/v1/cases/{case_id}/recommendations/{recommendation_id}/decision", {
    params: {
      path: { case_id: caseId, recommendation_id: recommendationId },
      header: { "Idempotency-Key": String(form.get("idempotency_key")) },
    },
    body: { decision },
  });
  refresh();
}
