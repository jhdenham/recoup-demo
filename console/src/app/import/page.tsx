import Link from "next/link";
import { api, asProblem } from "@/lib/api/client";
import { requestTime } from "@/lib/time";
import { humanize, relative } from "@/lib/format";
import { Badge, Card, Empty, PageHeader, ProblemCard, td, th } from "@/components/ui";
import { UploadForm } from "./upload-form";

export const metadata = { title: "Data import" };

export default async function ImportPage() {
  const client = await api();
  const { data, error, response } = await client.GET("/v1/ingest/batches", { params: { query: { limit: 20 } } });
  const now = await requestTime();
  return (
    <>
      <PageHeader
        title="Data import"
        subtitle="Load a customer roster straight into the Case API. Nothing is saved until you've seen the dry run."
      />
      <div className="grid gap-4 lg:grid-cols-[380px_1fr]">
        <Card title="Upload a roster CSV">
          <UploadForm />
          <p className="mt-4 text-xs text-slate-500">
            Columns: external_id, source, display_name, segment, account_owner_email, stripe_customer_id,
            open_billing_ticket, ticket_url.{" "}
            <a href="/sample-roster.csv" download className="text-blue-700 hover:underline">
              Download the sample
            </a>
          </p>
        </Card>
        <Card title="Recent batches">
          {error || !data ? (
            <ProblemCard problem={asProblem(error, response)} />
          ) : data.data.length === 0 ? (
            <Empty>No imports yet.</Empty>
          ) : (
            <table className="w-full">
              <thead>
                <tr className="border-b border-slate-100">
                  <th className={th}>File</th>
                  <th className={th}>Status</th>
                  <th className={`${th} text-right`}>Rows</th>
                  <th className={`${th} text-right`}>Match rate</th>
                  <th className={th}>When</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {data.data.map((b) => (
                  <tr key={b.id}>
                    <td className={td}>
                      <Link href={`/import/${b.id}`} className="font-medium hover:underline">
                        {b.filename ?? b.id}
                      </Link>
                    </td>
                    <td className={td}>
                      <BatchStatus status={b.status} />
                    </td>
                    <td className={`${td} text-right tabular-nums`}>{b.rows_in}</td>
                    <td className={`${td} text-right tabular-nums`}>
                      {b.match_rate !== undefined ? `${Math.round(b.match_rate * 100)}%` : "—"}
                    </td>
                    <td className={`${td} text-slate-500`}>{relative(b.created_at, now)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Card>
      </div>
    </>
  );
}

export function BatchStatus({ status }: { status: string }) {
  const tone =
    status === "committed" ? "green" : status === "dry_run_ready" ? "blue" : status === "failed" ? "red" : "amber";
  return <Badge tone={tone}>{status === "dry_run_ready" ? "Dry run ready" : humanize(status)}</Badge>;
}
