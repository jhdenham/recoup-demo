import Link from "next/link";
import { api, asProblem } from "@/lib/api/client";
import { requestTime } from "@/lib/time";
import type { paths } from "@/lib/api/schema";
import { money, relative } from "@/lib/format";
import { AccessBadge, Flags, KindBadge, ModeBadge, SegmentLabel, StateBadge } from "@/components/case-badges";
import { Empty, PageHeader, ProblemCard, td, th } from "@/components/ui";
import { CaseFilters } from "./filters";

export const metadata = { title: "Cases" };

type Query = NonNullable<paths["/v1/cases"]["get"]["parameters"]["query"]>;

const VIEWS: { key: string; label: string; query: Partial<Query> }[] = [
  { key: "open", label: "Open", query: { state: "active" } },
  { key: "mine", label: "My cases", query: { state: "active", owner_id: "me" } },
  { key: "next", label: "Next step soonest", query: { state: "active", sort: "next_step_at" } },
  { key: "high", label: "Over $1,000", query: { state: "active", amount_min: 100000, sort: "-amount_due" } },
  { key: "resolved", label: "Resolved", query: { state: "resolved" } },
];

export default async function CasesPage({ searchParams }: PageProps<"/cases">) {
  const sp = await searchParams;
  const get = (k: string) => (typeof sp[k] === "string" ? (sp[k] as string) : undefined);
  const view = VIEWS.find((v) => v.key === (get("view") ?? "open")) ?? VIEWS[0];
  const query: Query = {
    ...view.query,
    ...(get("mode") && { mode: get("mode") as Query["mode"] }),
    ...(get("kind") && { kind: get("kind") as Query["kind"] }),
    ...(get("segment") && { segment: get("segment") as Query["segment"] }),
    ...(get("q") && { q: get("q") }),
    ...(get("cursor") && { cursor: get("cursor") }),
    limit: 25,
  };

  const client = await api();
  const { data, error, response } = await client
    .GET("/v1/cases", { params: { query } })
    .catch((e) => ({ data: undefined, error: e, response: undefined }));
  const now = await requestTime();
  const params = (extra: Record<string, string | undefined>) => {
    const p = new URLSearchParams();
    for (const [k, v] of Object.entries({ ...sp, ...extra })) if (typeof v === "string" && v) p.set(k, v);
    return `?${p}`;
  };

  return (
    <>
      <PageHeader
        title="Cases"
        subtitle="Every failed payment, overdue invoice and dispute, with who owns it and what happens next."
      />
      <div className="mb-3 flex flex-wrap items-center gap-1 border-b border-slate-200">
        {VIEWS.map((v) => (
          <Link
            key={v.key}
            href={params({ view: v.key, cursor: undefined })}
            className={`-mb-px border-b-2 px-3 py-2 text-sm ${v.key === view.key ? "border-slate-900 font-medium text-slate-900" : "border-transparent text-slate-500 hover:text-slate-800"}`}
          >
            {v.label}
          </Link>
        ))}
      </div>
      <CaseFilters />
      {error || !data ? (
        <ProblemCard problem={asProblem(error, response)} />
      ) : (
        <div className="overflow-hidden rounded-lg border border-slate-200 bg-white">
          <table className="w-full">
            <thead className="border-b border-slate-200 bg-slate-50">
              <tr>
                <th className={th}>Customer</th>
                <th className={th}>Kind</th>
                <th className={`${th} text-right`}>Amount</th>
                <th className={th}>State</th>
                <th className={th}>Mode</th>
                <th className={th}>Access</th>
                <th className={th}>Next step</th>
                <th className={th}>Opened</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {data.data.map((c) => (
                <tr key={c.id} className="hover:bg-slate-50">
                  <td className={td}>
                    <Link href={`/cases/${c.id}`} className="font-medium text-slate-900 hover:underline">
                      {c.customer.display_name}
                    </Link>
                    <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-xs">
                      <SegmentLabel segment={c.customer.segment} />
                      <Flags flags={c.flags} />
                    </div>
                  </td>
                  <td className={td}>
                    <KindBadge kind={c.kind} />
                  </td>
                  <td className={`${td} text-right font-medium tabular-nums`}>{money(c.amount_due, c.currency)}</td>
                  <td className={td}>
                    <StateBadge state={c.state} resolution={c.resolution} />
                  </td>
                  <td className={td}>
                    <ModeBadge mode={c.mode} reason={c.suspension_reason} />
                  </td>
                  <td className={td}>
                    <AccessBadge stage={c.access_stage} />
                  </td>
                  <td className={`${td} max-w-64`}>
                    {c.next_step ? (
                      <>
                        <span className="text-slate-800">{c.next_step.description}</span>
                        {c.next_step.at && (
                          <span className="ml-1 text-xs text-slate-500">{relative(c.next_step.at, now)}</span>
                        )}
                      </>
                    ) : (
                      <span className="text-slate-400">—</span>
                    )}
                  </td>
                  <td className={`${td} whitespace-nowrap text-slate-500`}>{relative(c.created_at, now)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {data.data.length === 0 && <Empty>No cases match these filters.</Empty>}
          {(data.has_more || get("cursor")) && (
            <div className="flex justify-between border-t border-slate-100 px-3 py-2 text-sm">
              {get("cursor") ? (
                <Link className="text-blue-700 hover:underline" href={params({ cursor: undefined })}>
                  ← First page
                </Link>
              ) : (
                <span />
              )}
              {data.has_more && data.next_cursor && (
                <Link className="text-blue-700 hover:underline" href={params({ cursor: data.next_cursor })}>
                  Next page →
                </Link>
              )}
            </div>
          )}
        </div>
      )}
    </>
  );
}
