import type { ReactNode } from "react";

type Tone = "gray" | "blue" | "violet" | "amber" | "green" | "red" | "teal";

const tones: Record<Tone, string> = {
  gray: "bg-slate-100 text-slate-700 ring-slate-200",
  blue: "bg-blue-50 text-blue-700 ring-blue-200",
  violet: "bg-violet-50 text-violet-700 ring-violet-200",
  amber: "bg-amber-50 text-amber-800 ring-amber-200",
  green: "bg-emerald-50 text-emerald-700 ring-emerald-200",
  red: "bg-rose-50 text-rose-700 ring-rose-200",
  teal: "bg-teal-50 text-teal-700 ring-teal-200",
};

export function Badge({ tone = "gray", children, title }: { tone?: Tone; children: ReactNode; title?: string }) {
  return (
    <span
      title={title}
      className={`inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-xs font-medium whitespace-nowrap ring-1 ring-inset ${tones[tone]}`}
    >
      {children}
    </span>
  );
}

/** Marks UI backed by a stubbed or planned operation, matching x-status in the contract. */
export function StatusTag({ status }: { status: "stubbed" | "planned" }) {
  return status === "stubbed" ? (
    <Badge tone="amber" title="Stubbed in the contract: returns example data">
      Stubbed
    </Badge>
  ) : (
    <Badge tone="gray" title="Planned in the contract: returns 501 today">
      Planned
    </Badge>
  );
}

export function Card({
  title,
  actions,
  children,
  className = "",
}: {
  title?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={`rounded-lg border border-slate-200 bg-white shadow-xs ${className}`}>
      {(title || actions) && (
        <header className="flex items-center justify-between gap-3 border-b border-slate-100 px-4 py-2.5">
          <h2 className="text-sm font-semibold text-slate-800">{title}</h2>
          {actions}
        </header>
      )}
      <div className="p-4">{children}</div>
    </section>
  );
}

export function PageHeader({
  title,
  subtitle,
  actions,
}: {
  title: ReactNode;
  subtitle?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 className="text-xl font-semibold tracking-tight text-slate-900">{title}</h1>
        {subtitle && <p className="mt-1 text-sm text-slate-500">{subtitle}</p>}
      </div>
      {actions}
    </div>
  );
}

export function ProblemCard({
  problem,
}: {
  problem: {
    title: string;
    status: number;
    detail?: string;
    code?: string;
    request_id?: string;
    errors?: { field: string; message: string }[];
  };
}) {
  const forbidden = problem.status === 403;
  const missing = problem.status === 404;
  return (
    <div
      className={`rounded-lg border p-4 text-sm ${forbidden || missing ? "border-slate-200 bg-slate-50 text-slate-700" : "border-rose-200 bg-rose-50 text-rose-800"}`}
    >
      <p className="font-semibold">
        {forbidden
          ? "You don't have access to this"
          : missing
            ? "Not found, or not one of your accounts"
            : problem.title}
      </p>
      {problem.detail && <p className="mt-1">{problem.detail}</p>}
      {problem.errors?.map((e) => (
        <p key={e.field} className="mt-1">
          <span className="font-mono text-xs">{e.field}</span>: {e.message}
        </p>
      ))}
      <p className="mt-2 font-mono text-[11px] opacity-60">
        {problem.status} {problem.code} · {problem.request_id}
      </p>
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="py-6 text-center text-sm text-slate-500">{children}</p>;
}

export function Dl({ items }: { items: [ReactNode, ReactNode][] }) {
  return (
    <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1.5 text-sm">
      {items.map(([k, v], i) => (
        <div key={i} className="contents">
          <dt className="text-slate-500">{k}</dt>
          <dd className="text-slate-900">{v}</dd>
        </div>
      ))}
    </dl>
  );
}

export const btn = {
  primary:
    "inline-flex items-center justify-center gap-1.5 rounded-md bg-slate-900 px-3 py-1.5 text-sm font-medium text-white hover:bg-slate-700 disabled:opacity-50",
  secondary:
    "inline-flex items-center justify-center gap-1.5 rounded-md border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50",
  danger:
    "inline-flex items-center justify-center gap-1.5 rounded-md border border-rose-200 bg-white px-3 py-1.5 text-sm font-medium text-rose-700 hover:bg-rose-50 disabled:opacity-50",
  link: "text-sm font-medium text-blue-700 hover:underline",
};

export const inputBase =
  "rounded-md border border-slate-300 bg-white px-2.5 py-1.5 text-sm text-slate-900 shadow-xs focus:border-slate-500 focus:outline-none focus:ring-2 focus:ring-slate-200";
export const input = `${inputBase} w-full`;
export const label = "mb-1 block text-xs font-medium text-slate-600";
export const th = "px-3 py-2 text-left text-xs font-medium uppercase tracking-wide text-slate-500";
export const td = "px-3 py-2.5 align-top text-sm";
