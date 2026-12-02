import "server-only";

/** The time this request is rendered at. Pages render per request, so relative times stay correct. */
export async function requestTime() {
  return Date.now();
}
