import Link from "next/link";
import { api, asProblem } from "@/lib/api/client";
import { dateTime } from "@/lib/format";
import { Card, Dl, PageHeader, ProblemCard, td, th } from "@/components/ui";
import { BatchStatus } from "../page";
import { AutoRefresh } from "@/components/auto-refresh";
import { CommitButton } from "./commit-button";

export default async function BatchPage({ params }: PageProps<"/import/[batchId]">) {
  const { batchId } = await params;
  const client = await api();
  const {
    data: b,
    error,
    response,
  } = await client.GET("/v1/ingest/batches/{batch_id}", { params: { path: { batch_id: batchId } } });
  if (!b) return <ProblemCard problem={asProblem(error, response)} />;
  const working = b.status === "validating" || b.status === "committing";
  const valid = b.rows_matched + b.rows_unmatched;

  return (
    <>
      <Link href="/import" className="mb-3 inline-block text-sm text-slate-500 hover:text-slate-800">
        ← Data import
      </Link>
      <PageHeader
        title={b.filename ?? b.id}
        subtitle={
          <span className="flex items-center gap-2">
            Batch <span className="font-mono text-xs">{b.id}</span> <BatchStatus status={b.status} />
          </span>
        }
        actions={b.status === "dry_run_ready" ? <CommitButton batchId={b.id} /> : null}
      />
      {working && (
        <AutoRefresh
          everyMs={1000}
          label={b.status === "validating" ? "Import workflow is validating rows…" : "Saving rows…"}
        />
      )}

      <div className="mb-4 grid gap-3 sm:grid-cols-4">
        <Stat label="Rows" value={b.rows_in} />
        <Stat label="Matched to a Stripe customer" value={b.rows_matched} tone="green" />
        <Stat label="Unmatched (go to the queue)" value={b.rows_unmatched} tone="amber" />
        <Stat label="Errors (skipped)" value={b.rows_errored} tone="red" />
      </div>

      <div className="grid gap-4 lg:grid-cols-[1fr_340px]">
        <Card title="Row errors">
          {b.errors?.length ? (
            <table className="w-full">
              <thead>
                <tr className="border-b border-slate-100">
                  <th className={th}>Row</th>
                  <th className={th}>Field</th>
                  <th className={th}>Problem</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {b.errors.map((e, i) => (
                  <tr key={i}>
                    <td className={`${td} tabular-nums`}>{e.row}</td>
                    <td className={`${td} font-mono text-xs`}>{e.field}</td>
                    <td className={td}>{e.message}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <p className="text-sm text-slate-500">{working ? "Checking…" : "No errors."}</p>
          )}
        </Card>
        <Card title="Details">
          <Dl
            items={[
              ["Match rate", valid ? `${Math.round((b.match_rate ?? 0) * 100)}%` : "—"],
              ["Mode", b.dry_run ? "Dry run, nothing saved yet" : "Saved"],
              [
                "Workflow",
                <span key="w" className="font-mono text-xs break-all">
                  {b.workflow_id}
                </span>,
              ],
              ["Uploaded by", b.created_by?.display_name ?? b.created_by?.id ?? "—"],
              ["Uploaded", dateTime(b.created_at)],
              ["Committed", b.committed_at ? dateTime(b.committed_at) : "—"],
            ]}
          />
          {b.status === "committed" && b.rows_unmatched > 0 && (
            <Link href="/unmatched" className="mt-4 block text-sm text-blue-700 hover:underline">
              Review {b.rows_unmatched} unmatched in the queue →
            </Link>
          )}
        </Card>
      </div>
    </>
  );
}

function Stat({ label, value, tone }: { label: string; value: number; tone?: "green" | "amber" | "red" }) {
  const color =
    tone === "green"
      ? "text-emerald-700"
      : tone === "amber"
        ? "text-amber-700"
        : tone === "red"
          ? "text-rose-700"
          : "text-slate-900";
  return (
    <div className="rounded-lg border border-slate-200 bg-white px-4 py-3">
      <p className={`text-2xl font-semibold tabular-nums ${color}`}>{value}</p>
      <p className="text-xs text-slate-500">{label}</p>
    </div>
  );
}
