"use server";

import { redirect } from "next/navigation";
import { refresh } from "next/cache";
import { api, asProblem, type Problem } from "@/lib/api/client";

export type UploadState = { problem?: Problem };

export async function uploadCsv(_prev: UploadState, form: FormData): Promise<UploadState> {
  const file = form.get("file");
  if (!(file instanceof File) || file.size === 0)
    return {
      problem: { type: "about:blank", title: "Choose a CSV file", status: 400, code: "bad_request", request_id: "n/a" },
    };
  const body = new FormData();
  body.set("file", file);
  body.set("dry_run", "true");
  const client = await api();
  const { data, error, response } = await client.POST("/v1/ingest/csv", {
    params: { header: { "Idempotency-Key": String(form.get("idempotency_key")) } },
    // multipart: openapi-fetch passes FormData through and lets fetch set the boundary
    body: body as unknown as { file: string; dry_run?: boolean },
    bodySerializer: (b) => b as unknown as FormData,
  });
  if (error || !data) return { problem: asProblem(error, response) };
  redirect(`/import/${data.id}`);
}

export async function commitBatch(batchId: string, _prev: UploadState, form: FormData): Promise<UploadState> {
  const client = await api();
  const { error, response } = await client.POST("/v1/ingest/batches/{batch_id}/commit", {
    params: { path: { batch_id: batchId }, header: { "Idempotency-Key": String(form.get("idempotency_key")) } },
  });
  if (error) return { problem: asProblem(error, response) };
  refresh();
  return {};
}
