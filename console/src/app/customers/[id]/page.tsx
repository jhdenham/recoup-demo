import Link from "next/link";
import { api, asProblem, type Schemas } from "@/lib/api/client";
import { dateTime, date, humanize, money, relative, sourceLabel } from "@/lib/format";
import { ownerName } from "@/lib/owners";
import { requestTime } from "@/lib/time";
import { Flags, KindBadge, SegmentLabel, StateBadge } from "@/components/case-badges";
import { Badge, Card, Dl, Empty, ProblemCard, td, th } from "@/components/ui";

const FACT_LIMIT = 100;

export default async function CustomerPage({ params }: PageProps<"/customers/[id]">) {
  const { id } = await params;
  const client = await api();
  const [detail, facts] = await Promise.all([
    client.GET("/v1/customers/{customer_id}", { params: { path: { customer_id: id } } }),
    client.GET("/v1/customers/{customer_id}/facts", {
      params: { path: { customer_id: id }, query: { limit: FACT_LIMIT } },
    }),
  ]);

  const c = detail.data;
  if (!c) {
    return (
      <>
        <BackLink />
        <ProblemCard problem={asProblem(detail.error, detail.response)} />
      </>
    );
  }
  const now = await requestTime();
  const latest = new Set(c.latest_facts.map((f) => f.id));

  return (
    <>
      <BackLink />
      <div className="mb-5">
        <div className="flex flex-wrap items-center gap-2">
          <h1 className="text-xl font-semibold tracking-tight">{c.display_name}</h1>
          {c.status !== "active" && (
            <Badge tone={c.status === "provisional" ? "violet" : "gray"}>{humanize(c.status)}</Badge>
          )}
        </div>
        <p className="mt-1 flex flex-wrap items-center gap-2 text-sm text-slate-500">
          <SegmentLabel segment={c.segment} /> · Owner {c.account_owner_id ? ownerName(c.account_owner_id) : "None"} ·{" "}
          <span className="font-mono text-xs">{c.id}</span>
        </p>
      </div>

      <div className="grid gap-4 lg:grid-cols-[1fr_380px]">
        <div className="space-y-4">
          <Card
            title="Fact history"
            actions={<span className="text-xs text-slate-500">Newest first · append-only</span>}
          >
            {facts.data?.data.length ? (
              <>
                <div className="-mx-4 overflow-x-auto">
                  <table className="w-full">
                    <thead>
                      <tr className="border-b border-slate-100">
                        <th className={th}>Type</th>
                        <th className={th}>As of</th>
                        <th className={th}>Value</th>
                        <th className={th}>Source</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {facts.data.data.map((f) => (
                        <tr key={f.id}>
                          <td className={td}>
                            <span className="whitespace-nowrap">{humanize(f.fact_type)}</span>
                            {latest.has(f.id) && (
                              <Badge tone="blue" title="The newest fact of this type: what the snapshot uses">
                                Latest
                              </Badge>
                            )}
                          </td>
                          <td className={`${td} whitespace-nowrap`}>
                            {dateTime(f.as_of)}
                            <span className="block text-xs text-slate-500">{relative(f.as_of, now)}</span>
                          </td>
                          <td className={td}>
                            <FactValue fact={f} />
                          </td>
                          <td className={td}>
                            {sourceLabel(f.source)}
                            <span className="block font-mono text-xs break-all text-slate-500">{f.source_ref}</span>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                {facts.data.has_more && (
                  <p className="mt-3 text-xs text-slate-500">Showing the newest {FACT_LIMIT} facts.</p>
                )}
              </>
            ) : facts.error ? (
              <ProblemCard problem={asProblem(facts.error, facts.response)} />
            ) : (
              <Empty>No facts about this customer yet.</Empty>
            )}
          </Card>
        </div>

        <div className="space-y-4">
          <Card title="Details">
            <Dl
              items={[
                ["Segment", <SegmentLabel key="s" segment={c.segment} />],
                ["Owner", c.account_owner_id ? ownerName(c.account_owner_id) : "None"],
                ["Status", humanize(c.status)],
                ["Open cases", c.open_case_count ?? c.open_cases.length],
                ["Customer since", date(c.created_at)],
              ]}
            />
          </Card>

          <Card title="Open cases">
            {c.open_cases.length ? (
              <ul className="divide-y divide-slate-100 text-sm">
                {c.open_cases.map((k) => (
                  <li key={k.id} className="space-y-1 py-2">
                    <div className="flex items-center justify-between gap-2">
                      <Link href={`/cases/${k.id}`} className="font-medium text-slate-900 hover:underline">
                        {money(k.amount_due, k.currency)} · {k.invoice_id}
                      </Link>
                      <StateBadge state={k.state} resolution={k.resolution} />
                    </div>
                    <div className="flex flex-wrap items-center gap-1">
                      <KindBadge kind={k.kind} />
                      <Flags flags={k.flags} />
                    </div>
                  </li>
                ))}
              </ul>
            ) : (
              <Empty>No open cases.</Empty>
            )}
          </Card>

          <Card title="Identities">
            {c.identities.length ? (
              <ul className="divide-y divide-slate-100 text-sm">
                {c.identities.map((i) => (
                  <li key={i.id} className="py-2">
                    <span className="font-medium">{sourceLabel(i.source)}</span>{" "}
                    <span className="text-slate-500">{humanize(i.id_type).toLowerCase()}</span>
                    <span className="block font-mono text-xs break-all">{i.external_id}</span>
                    <span className="text-xs text-slate-500">Linked by {i.linked_by}</span>
                  </li>
                ))}
              </ul>
            ) : (
              <Empty>No outside IDs.</Empty>
            )}
          </Card>
        </div>
      </div>
    </>
  );
}

/** A one-line reading of a fact's value, by type. Support facts hold a link, never ticket text. */
function FactValue({ fact }: { fact: Schemas["Fact"] }) {
  const v = fact.value as Record<string, unknown>;
  const str = (k: string) => (typeof v[k] === "string" ? (v[k] as string) : undefined);
  const num = (k: string) => (typeof v[k] === "number" ? (v[k] as number) : undefined);
  const currency = str("currency") ?? "usd";

  switch (fact.fact_type) {
    case "payment": {
      const amount = num("amount");
      const late = num("days_late");
      return (
        <span>
          {humanize(str("event") ?? "payment")}
          {amount !== undefined && ` · ${money(amount, currency)}`}
          {late ? ` · ${late} days late` : ""}
          {str("invoice_id") && <span className="block font-mono text-xs text-slate-500">{str("invoice_id")}</span>}
        </span>
      );
    }
    case "usage_daily": {
      const login = str("last_login_at");
      return (
        <span>
          {num("active_users") ?? "?"} active users
          {login && <span className="block text-xs text-slate-500">Last login {dateTime(login)}</span>}
        </span>
      );
    }
    case "account": {
      const value = num("contract_value");
      const renewal = str("renewal_date");
      return (
        <span>
          {str("plan") ?? "Account"}
          {value !== undefined && ` · ${money(value, currency)} a year`}
          {renewal && <span className="block text-xs text-slate-500">Renews {date(renewal)}</span>}
        </span>
      );
    }
    case "support": {
      const url = str("ticket_url");
      const category = str("category");
      return (
        <span>
          {v.open_billing_ticket ? (
            <Badge tone="amber">Open billing ticket</Badge>
          ) : (
            <span className="text-slate-500">No open billing ticket</span>
          )}
          {category && ` ${humanize(category)}`}
          {url && (
            <a href={url} target="_blank" className="ml-1 text-blue-700 hover:underline">
              Ticket ↗
            </a>
          )}
        </span>
      );
    }
    default:
      return <span className="font-mono text-xs">{JSON.stringify(v)}</span>;
  }
}

function BackLink() {
  return (
    <Link href="/cases" className="mb-3 inline-block text-sm text-slate-500 hover:text-slate-800">
      ← All cases
    </Link>
  );
}
