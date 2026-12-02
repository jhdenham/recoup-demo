"use server";

import { api, asProblem, type Problem, type Schemas } from "@/lib/api/client";

export type EvalState = { decision?: Schemas["PolicyDecision"]; problem?: Problem };

export async function evaluatePolicy(version: string, _prev: EvalState, form: FormData): Promise<EvalState> {
  const client = await api();
  const { data, error, response } = await client.POST("/v1/policies/evaluate", {
    body: {
      customer_id: String(form.get("customer_id")),
      amount_due: Math.round(Number(form.get("amount")) * 100),
      currency: "usd",
      policy_version: version,
    },
  });
  if (error || !data) return { problem: asProblem(error, response) };
  return { decision: data };
}
