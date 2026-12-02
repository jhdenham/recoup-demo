import Link from "next/link";
import { api, asProblem } from "@/lib/api/client";
import { requestTime } from "@/lib/time";
import { humanize, relative, sourceLabel } from "@/lib/format";
import { Badge, Card, Empty, PageHeader, ProblemCard, StatusTag, td, th } from "@/components/ui";
import { LinkForm } from "./link-form";

export const metadata = { title: "Unmatched queue" };

const TABS = ["open", "linked", "ignored"] as const;

export default async function UnmatchedPage({ searchParams }: PageProps<"/unmatched">) {
  const sp = await searchParams;
  const status = TABS.find((t) => t === sp.status) ?? "open";
  const client = await api();
  const [records, customers, rules] = await Promise.all([
    client.GET("/v1/unmatched", { params: { query: { status, limit: 100 } } }),
    client.GET("/v1/customers", { params: { query: { status: "active", limit: 100 } } }),
    client.GET("/v1/mapping-rules"),
  ]);
  const now = await requestTime();
  const options = (customers.data?.data ?? []).map((c) => ({ id: c.id, name: c.display_name, segment: c.segment }));

  return (
    <>
      <PageHeader
        title="Unmatched queue"
        subtitle="Events and rows that didn't resolve to a customer. Link one once; it saves the identity and replays the record."
      />
      <div className="mb-3 flex gap-1 border-b border-slate-200">
        {TABS.map((t) => (
          <Link
            key={t}
            href={`?status=${t}`}
            className={`-mb-px border-b-2 px-3 py-2 text-sm ${t === status ? "border-slate-900 font-medium" : "border-transparent text-slate-500 hover:text-slate-800"}`}
          >
            {humanize(t)}
          </Link>
        ))}
      </div>

      {records.error || !records.data ? (
        <ProblemCard problem={asProblem(records.error, records.response)} />
      ) : records.data.data.length === 0 ? (
        <Card>
          <Empty>
            {status === "open" ? "Nothing waiting. Every record matched a customer." : `No ${status} records.`}
          </Empty>
        </Card>
      ) : (
        <div className="space-y-3">
          {records.data.data.map((u) => (
            <Card key={u.id}>
              <div className="grid gap-4 lg:grid-cols-[1fr_420px]">
                <div className="space-y-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge tone="violet">{sourceLabel(u.source)}</Badge>
                    <Badge>{humanize(u.record_kind ?? "record")}</Badge>
                    <span className="text-xs text-slate-500">{relative(u.created_at, now)}</span>
                  </div>
                  <p className="text-sm font-medium">{u.summary}</p>
                  <dl className="flex flex-wrap gap-x-4 gap-y-1 text-xs">
                    {Object.entries(u.candidate_keys).map(([k, v]) => (
                      <div key={k}>
                        <dt className="inline text-slate-500">{k}: </dt>
                        <dd className="inline font-mono">{v}</dd>
                      </div>
                    ))}
                  </dl>
                  {u.case_id && (
                    <p className="text-sm text-slate-600">
                      Opened{" "}
                      <Link href={`/cases/${u.case_id}`} className="text-blue-700 hover:underline">
                        a case
                      </Link>{" "}
                      under a provisional customer with the cautious default policy, so recovery isn&apos;t waiting on
                      this.
                    </p>
                  )}
                </div>
                {u.status === "open" ? (
                  <LinkForm unmatchedId={u.id} customers={options} />
                ) : (
                  <p className="text-sm text-slate-600">
                    {humanize(u.status)} {u.resolved_at && relative(u.resolved_at, now)} by {u.resolved_by}
                  </p>
                )}
              </div>
            </Card>
          ))}
        </div>
      )}

      <Card
        title={
          <span className="flex items-center gap-2">
            Mapping rules <StatusTag status="stubbed" />
          </span>
        }
        className="mt-6"
      >
        {rules.data ? (
          <table className="w-full">
            <thead>
              <tr className="border-b border-slate-100">
                <th className={th}>Priority</th>
                <th className={th}>Source</th>
                <th className={th}>Field</th>
                <th className={th}>Matches</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {rules.data.data.map((r) => (
                <tr key={r.id}>
                  <td className={`${td} tabular-nums`}>{r.priority}</td>
                  <td className={td}>{sourceLabel(r.source)}</td>
                  <td className={`${td} font-mono text-xs`}>{r.field_path}</td>
                  <td className={td}>{humanize(r.id_type)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <ProblemCard problem={asProblem(rules.error, rules.response)} />
        )}
        <p className="mt-3 text-xs text-slate-500">
          Exact identity match first, then these rules in priority order, then this queue.
        </p>
      </Card>
    </>
  );
}
