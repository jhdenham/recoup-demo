export function money(minor: number, currency = "usd") {
  return new Intl.NumberFormat("en-US", { style: "currency", currency: currency.toUpperCase() }).format(minor / 100);
}

export function dateTime(iso: string) {
  return new Intl.DateTimeFormat("en-US", {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
    timeZone: "UTC",
    timeZoneName: "short",
  }).format(new Date(iso));
}

export function date(iso: string) {
  return new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" }).format(
    new Date(iso),
  );
}

/** "in 2d", "3h ago", relative to `now`. */
export function relative(iso: string, now: number) {
  const diff = new Date(iso).getTime() - now;
  const abs = Math.abs(diff);
  const units: [number, string][] = [
    [86_400_000, "d"],
    [3_600_000, "h"],
    [60_000, "m"],
  ];
  const [size, label] = units.find(([s]) => abs >= s) ?? [60_000, "m"];
  const n = Math.max(1, Math.round(abs / size));
  return diff >= 0 ? `in ${n}${label}` : `${n}${label} ago`;
}

export const humanize = (s: string) => s.replaceAll("_", " ").replace(/^\w/, (c) => c.toUpperCase());

export function newIdempotencyKey() {
  return crypto.randomUUID();
}

const SOURCE_LABELS: Record<string, string> = {
  csv: "CSV",
  api: "API",
  crm: "CRM",
  stripe: "Stripe",
  zendesk: "Zendesk",
  product: "Product",
};
export const sourceLabel = (s: string) => SOURCE_LABELS[s] ?? humanize(s);
