import Link from "next/link";
import { api, asProblem } from "@/lib/api/client";
import { date, humanize, money } from "@/lib/format";
import { ModeBadge } from "@/components/case-badges";
import { Badge, Card, PageHeader, ProblemCard, StatusTag, td, th } from "@/components/ui";
import { TryIt } from "./try-it";

export const metadata = { title: "Policies" };

export default async function PoliciesPage({ searchParams }: PageProps<"/policies">) {
  const sp = await searchParams;
  const client = await api();
  const list = await client.GET("/v1/policies");
  if (!list.data) return <ProblemCard problem={asProblem(list.error, list.response)} />;
  const version =
    (typeof sp.version === "string" && sp.version) ||
    list.data.data.find((p) => p.status === "live")?.version ||
    list.data.data[0].version;
  const [policy, customers] = await Promise.all([
    client.GET("/v1/policies/{version}", { params: { path: { version } } }),
    client.GET("/v1/customers", { params: { query: { limit: 100 } } }),
  ]);
  if (!policy.data) return <ProblemCard problem={asProblem(policy.error, policy.response)} />;
  const p = policy.data;

  return (
    <>
      <PageHeader
        title="Recovery policy"
        subtitle="Versioned rules per segment. A case pins the version it started with, so a change only affects new cases."
        actions={
          <span className="flex items-center gap-2 text-sm text-slate-500">
            New draft <StatusTag status="stubbed" /> · Publish <StatusTag status="planned" />
          </span>
        }
      />
      <div className="mb-4 flex flex-wrap gap-2">
        {list.data.data.map((v) => (
          <Link
            key={v.version}
            href={`?version=${v.version}`}
            className={`rounded-md border px-3 py-1.5 text-sm ${v.version === version ? "border-slate-900 bg-white font-medium" : "border-slate-200 bg-white text-slate-600 hover:border-slate-400"}`}
          >
            <span className="font-mono">{v.version}</span>{" "}
            <Badge tone={v.status === "live" ? "green" : "gray"}>{humanize(v.status)}</Badge>
          </Link>
        ))}
      </div>

      <div className="grid gap-4 xl:grid-cols-[1fr_360px]">
        <Card
          title={
            <>
              Rules in {p.version}
              {p.published_at && (
                <span className="font-normal text-slate-500"> · published {date(p.published_at)}</span>
              )}
            </>
          }
        >
          {p.notes && <p className="mb-3 text-sm text-slate-600">{p.notes}</p>}
          <div className="overflow-x-auto">
            <table className="w-full">
              <thead>
                <tr className="border-b border-slate-100">
                  <th className={th}>Segment</th>
                  <th className={th}>Starts</th>
                  <th className={`${th} text-right`}>Grace</th>
                  <th className={th}>Retries (days)</th>
                  <th className={th}>Access</th>
                  <th className={th}>Owner outreach</th>
                  <th className={`${th} text-right`}>Max promise</th>
                  <th className={`${th} text-right`}>High value from</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {(["self_serve", "managed", "enterprise"] as const).map((seg) => {
                  const r = p.segments[seg];
                  if (!r) return null;
                  return (
                    <tr key={seg}>
                      <td className={`${td} font-medium`}>
                        {seg === "self_serve" ? "Self-serve" : humanize(seg)}
                        {p.default_segment === seg && (
                          <span className="block text-xs font-normal text-slate-500">default for provisional</span>
                        )}
                      </td>
                      <td className={td}>
                        <ModeBadge mode={r.start_mode} />
                      </td>
                      <td className={`${td} text-right tabular-nums`}>{r.grace_days}d</td>
                      <td className={`${td} tabular-nums`}>{r.retry_schedule_days?.join(", ") || "—"}</td>
                      <td className={`${td} text-xs`}>
                        {r.access_stages
                          .map((a) => `${a.stage === "read_only" ? "read-only" : a.stage} day ${a.after_days}`)
                          .join(", ")}
                      </td>
                      <td className={td}>{r.owner_outreach ? `Yes, remind after ${r.owner_silence_days}d` : "No"}</td>
                      <td className={`${td} text-right tabular-nums`}>{r.max_promise_days}d</td>
                      <td className={`${td} text-right tabular-nums`}>
                        {r.high_value_threshold ? money(r.high_value_threshold) : "—"}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <p className="mt-3 text-xs text-slate-500">
            Access is never reduced while a case is suspended for a dispute, a promise to pay or owner outreach.
          </p>
        </Card>

        <Card title="Try it">
          <TryIt
            key={version}
            version={version}
            customers={(customers.data?.data ?? []).map((c) => ({ id: c.id, name: c.display_name }))}
          />
        </Card>
      </div>
    </>
  );
}
