import "server-only";
import createClient from "openapi-fetch";
import type { components, paths } from "./schema";
import { getPersona } from "../session";

export type Schemas = components["schemas"];
export type Problem = Schemas["Problem"];

export const API_BASE_URL = process.env.API_BASE_URL ?? "http://localhost:4010";

/** A typed Case API client that calls as the current persona. Server-side only, so tokens never reach the browser. */
export async function api() {
  const persona = await getPersona();
  return createClient<paths>({
    baseUrl: API_BASE_URL,
    headers: { Authorization: `Bearer dev-${persona}` },
  });
}

/** Turns a failed call into a problem object, including network failures. */
export function asProblem(error: unknown, response?: Response): Problem {
  if (error && typeof error === "object" && "status" in error && "title" in error) return error as Problem;
  return {
    type: "about:blank",
    title: response ? `Request failed (${response.status})` : "Case API unreachable",
    status: response?.status ?? 503,
    code: "unavailable",
    detail: response ? undefined : `Could not reach ${API_BASE_URL}. Is the mock running (pnpm mock)?`,
    request_id: response?.headers.get("x-request-id") ?? "n/a",
  };
}
