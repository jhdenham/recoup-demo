"use server";

import { refresh } from "next/cache";
import { api, asProblem, type Problem, type Schemas } from "@/lib/api/client";

export type CreateState = { secret?: string; url?: string; problem?: Problem };

export async function createSubscription(_prev: CreateState, form: FormData): Promise<CreateState> {
  const client = await api();
  const { data, error, response } = await client.POST("/v1/webhook-subscriptions", {
    params: { header: { "Idempotency-Key": String(form.get("idempotency_key")) } },
    body: {
      url: String(form.get("url") ?? ""),
      events: form.getAll("events").map(String) as Schemas["WebhookEventType"][],
      description: String(form.get("description") ?? "") || undefined,
    },
  });
  if (error || !data) return { problem: asProblem(error, response) };
  refresh();
  return { secret: data.secret, url: data.url };
}

export async function deleteSubscription(id: string) {
  const client = await api();
  await client.DELETE("/v1/webhook-subscriptions/{subscription_id}", { params: { path: { subscription_id: id } } });
  refresh();
}

export async function sendTest(id: string) {
  const client = await api();
  await client.POST("/v1/webhook-subscriptions/{subscription_id}/test", {
    params: { path: { subscription_id: id }, header: { "Idempotency-Key": crypto.randomUUID() } },
  });
  refresh();
}

export async function redeliver(id: string) {
  const client = await api();
  await client.POST("/v1/webhook-deliveries/{delivery_id}/redeliver", {
    params: { path: { delivery_id: id }, header: { "Idempotency-Key": crypto.randomUUID() } },
  });
  refresh();
}
