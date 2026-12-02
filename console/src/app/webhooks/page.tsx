import Link from "next/link";
import { api, asProblem } from "@/lib/api/client";
import { requestTime } from "@/lib/time";
import { dateTime, relative } from "@/lib/format";
import { Badge, btn, Card, Empty, PageHeader, ProblemCard, StatusTag, td, th } from "@/components/ui";
import { deleteSubscription, redeliver, sendTest } from "./actions";
import { CreateForm } from "./create-form";

export const metadata = { title: "Webhooks" };

export default async function WebhooksPage({ searchParams }: PageProps<"/webhooks">) {
  const sp = await searchParams;
  const client = await api();
  const subs = await client.GET("/v1/webhook-subscriptions");
  if (!subs.data) return <ProblemCard problem={asProblem(subs.error, subs.response)} />;
  const selected = subs.data.data.find((s) => s.id === sp.sub) ?? subs.data.data[0];
  const deliveries = selected
    ? await client.GET("/v1/webhook-subscriptions/{subscription_id}/deliveries", {
        params: { path: { subscription_id: selected.id }, query: { limit: 50 } },
      })
    : undefined;
  const now = await requestTime();

  return (
    <>
      <PageHeader
        title="Webhooks"
        subtitle="Signed case events for other systems, such as a CRM. Each POST carries a Webhook-Signature (HMAC-SHA256) and an event ID to deduplicate on."
      />
      <div className="grid gap-4 xl:grid-cols-[1fr_380px]">
        <div className="space-y-4">
          <Card title="Subscriptions">
            {subs.data.data.length === 0 ? (
              <Empty>No subscriptions yet.</Empty>
            ) : (
              <ul className="divide-y divide-slate-100">
                {subs.data.data.map((s) => (
                  <li
                    key={s.id}
                    className={`flex flex-wrap items-start justify-between gap-3 py-3 ${s.id === selected?.id ? "" : "opacity-80"}`}
                  >
                    <div className="min-w-0">
                      <Link href={`?sub=${s.id}`} className="font-mono text-sm font-medium break-all hover:underline">
                        {s.url}
                      </Link>
                      {s.description && <p className="text-sm text-slate-600">{s.description}</p>}
                      <div className="mt-1 flex flex-wrap gap-1">
                        {s.events.map((e) => (
                          <Badge key={e}>{e}</Badge>
                        ))}
                      </div>
                    </div>
                    <div className="flex gap-2">
                      <form action={sendTest.bind(null, s.id)}>
                        <button className={btn.secondary}>Send test</button>
                      </form>
                      <form action={deleteSubscription.bind(null, s.id)}>
                        <button className={btn.danger}>Remove</button>
                      </form>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </Card>

          {selected && (
            <Card
              title={
                <>
                  Deliveries to <span className="font-mono font-normal">{new URL(selected.url).host}</span>
                </>
              }
            >
              {!deliveries?.data ? (
                <ProblemCard problem={asProblem(deliveries?.error, deliveries?.response)} />
              ) : deliveries.data.data.length === 0 ? (
                <Empty>No deliveries yet. Take an action on a case, or send a test.</Empty>
              ) : (
                <table className="w-full">
                  <thead>
                    <tr className="border-b border-slate-100">
                      <th className={th}>Event</th>
                      <th className={th}>Status</th>
                      <th className={th}>Response</th>
                      <th className={th}>Attempts</th>
                      <th className={th}>When</th>
                      <th className={th} />
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {deliveries.data.data.map((d) => (
                      <tr key={d.id}>
                        <td className={td}>
                          <span className="font-medium">{d.event_type}</span>
                          <span className="block font-mono text-[11px] text-slate-500">{d.event_id}</span>
                        </td>
                        <td className={td}>
                          <Badge tone={d.status === "succeeded" ? "green" : d.status === "failed" ? "red" : "amber"}>
                            {d.status}
                          </Badge>
                        </td>
                        <td className={`${td} text-xs`}>
                          {d.last_response_status ?? "—"}
                          {d.last_error && <span className="block text-rose-700">{d.last_error}</span>}
                        </td>
                        <td className={`${td} tabular-nums`}>{d.attempts}</td>
                        <td className={`${td} text-slate-500`} title={dateTime(d.created_at)}>
                          {relative(d.created_at, now)}
                        </td>
                        <td className={td}>
                          {d.status === "failed" && (
                            <form action={redeliver.bind(null, d.id)}>
                              <button className={`${btn.link} inline-flex items-center gap-1`}>
                                Redeliver <StatusTag status="stubbed" />
                              </button>
                            </form>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </Card>
          )}
        </div>

        <Card title="Add an endpoint">
          <CreateForm />
        </Card>
      </div>
    </>
  );
}
