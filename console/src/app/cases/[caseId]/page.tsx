import Link from "next/link";
import { api, asProblem } from "@/lib/api/client";
import { ownerName } from "@/lib/owners";
import { requestTime } from "@/lib/time";
import { dateTime, humanize, money, relative } from "@/lib/format";
import { AccessBadge, Flags, KindBadge, ModeBadge, SegmentLabel, StateBadge } from "@/components/case-badges";
import { Badge, Card, Dl, Empty, ProblemCard } from "@/components/ui";
import { AutoRefresh } from "@/components/auto-refresh";
import { ActionPanel } from "./action-panel";
import { RecommendationButtons } from "./recommendation-buttons";

export default async function CasePage({ params }: PageProps<"/cases/[caseId]">) {
  const { caseId } = await params;
  const client = await api();
  const path = { params: { path: { case_id: caseId } } };
  const [detail, timeline, actions, recs, me] = await Promise.all([
    client.GET("/v1/cases/{case_id}", path),
    client.GET("/v1/cases/{case_id}/timeline", {
      params: { path: { case_id: caseId }, query: { order: "desc", limit: 100 } },
    }),
    client.GET("/v1/cases/{case_id}/actions", path),
    client.GET("/v1/cases/{case_id}/recommendations", path),
    client.GET("/v1/me"),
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
  const owner = c.owner_id ? ownerName(c.owner_id) : "Unassigned";
  // Actions are Updates to the case's workflow, so they need one running. Seeded sample cases
  // (and finished cases) have none; say so instead of offering actions that would fail.
  const running = c.live && c.state !== "resolved";
  const canDecide = running && c.allowed_actions.length > 0 && !!me.data?.scopes.includes("cases:act");

  return (
    <>
      <BackLink />
      {running && <AutoRefresh everyMs={4000} label="Following the workflow: this page updates as it changes." />}
      <div className="mb-5 flex flex-wrap items-start justify-between gap-4">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-xl font-semibold tracking-tight">
              <Link href={`/customers/${c.customer.id}`} className="hover:underline" title="Customer details and facts">
                {c.customer.display_name}
              </Link>
            </h1>
            <KindBadge kind={c.kind} />
            <StateBadge state={c.state} resolution={c.resolution} />
          </div>
          <p className="mt-1 flex flex-wrap items-center gap-2 text-sm text-slate-500">
            <SegmentLabel segment={c.customer.segment} /> · Owner {owner} ·{" "}
            <span className="font-mono text-xs">{c.id}</span>
          </p>
        </div>
        <div className="text-right">
          <p className="text-2xl font-semibold tabular-nums">{money(c.amount_due, c.currency)}</p>
          <p className="text-xs text-slate-500">Stripe invoice {c.invoice_id}</p>
        </div>
      </div>

      <div className="grid gap-4 lg:grid-cols-[1fr_380px]">
        <div className="space-y-4">
          <Card title="Status">
            <div className="grid gap-4 sm:grid-cols-2">
              <Dl
                items={[
                  ["Mode", <ModeBadge key="m" mode={c.mode} reason={c.suspension_reason} />],
                  ["Access", <AccessBadge key="a" stage={c.access_stage} />],
                  ["Attempts", c.attempt_count ?? 0],
                  ["Flags", c.flags?.length ? <Flags key="f" flags={c.flags} /> : "None"],
                ]}
              />
              <Dl
                items={[
                  [
                    "Next step",
                    c.next_step ? (
                      <span key="n">
                        {c.next_step.description}
                        {c.next_step.at && (
                          <span className="block text-xs text-slate-500">
                            {dateTime(c.next_step.at)} ({relative(c.next_step.at, now)})
                          </span>
                        )}
                      </span>
                    ) : (
                      "None"
                    ),
                  ],
                  [
                    "Policy",
                    <span key="p" className="font-mono text-xs">
                      {c.policy_version}
                      {c.holdout && " · holdout"}
                    </span>,
                  ],
                  [
                    "Workflow",
                    <span key="w" className="font-mono text-xs break-all">
                      {c.workflow_id}
                    </span>,
                  ],
                  [
                    "Live status",
                    c.live
                      ? "From workflow query"
                      : c.state === "resolved"
                        ? "From case store (workflow finished)"
                        : "From case store (no running workflow, or Temporal unreachable)",
                  ],
                ]}
              />
            </div>
            {c.open_billing_ticket_url && (
              <p className="mt-4 rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-900">
                Open billing ticket, so automated outreach is held.{" "}
                <a href={c.open_billing_ticket_url} target="_blank" className="font-medium underline">
                  Open in support desk ↗
                </a>
              </p>
            )}
          </Card>

          <Card title="Timeline">
            {timeline.data?.data.length ? (
              <ol className="relative space-y-4 border-l border-slate-200 pl-5">
                {timeline.data.data.map((t) => (
                  <li key={t.id} className="relative">
                    <span
                      className={`absolute top-1.5 -left-[26px] h-2.5 w-2.5 rounded-full ring-4 ring-white ${dotColor(t.type)}`}
                    />
                    <p className="text-sm text-slate-900">{t.summary}</p>
                    <p className="text-xs text-slate-500">
                      {dateTime(t.at)} · {t.actor.display_name ?? t.actor.id} · {humanize(t.type)}
                    </p>
                  </li>
                ))}
              </ol>
            ) : (
              <Empty>No timeline yet.</Empty>
            )}
          </Card>
        </div>

        <div className="space-y-4">
          <Card title="Take an action">
            {running || c.state === "resolved" ? (
              <ActionPanel caseId={c.id} allowed={running ? c.allowed_actions : []} />
            ) : (
              <p className="text-sm text-slate-500">
                No running workflow for this case, so actions can&apos;t be applied. Seeded sample cases have no
                workflow; cases opened by a webhook do.
              </p>
            )}
          </Card>

          <Card title="AI suggestion">
            {recs.data?.data.length ? (
              <div className="space-y-4">
                {recs.data.data.map((r, i) => {
                  const latest = i === 0;
                  return (
                    <div
                      key={r.id}
                      className={latest ? "space-y-2 text-sm" : "space-y-1 border-t border-slate-100 pt-3 text-xs"}
                    >
                      <p className={latest ? "font-medium" : "font-medium text-slate-600"}>
                        {r.suggestion.route_to === "account_owner"
                          ? "Route to the account owner"
                          : `Route to ${humanize(r.suggestion.route_to ?? "automation").toLowerCase()}`}
                        {r.suggestion.grace_days === 0 && ", no extra grace"}
                        {r.suggestion.offer_extension && ", offer more time"}
                        {r.suggestion.mode && `, keep ${r.suggestion.mode}`}
                      </p>
                      {latest && (
                        <ul className="list-disc space-y-1 pl-5 text-slate-700">
                          {r.reasons.map((x) => (
                            <li key={x}>{x}</li>
                          ))}
                        </ul>
                      )}
                      <p className="text-xs text-slate-500">
                        {r.model === "rules" || !r.model ? "Rules" : r.model} · facts as of {dateTime(r.facts_as_of)} ·{" "}
                        <span className="font-mono">{r.snapshot_hash.replace(/^sha256:/, "").slice(0, 8)}</span> ·{" "}
                        {r.within_policy_limits ? "within policy limits" : "outside policy limits"} · advisory only
                      </p>
                      {r.decision ? (
                        <Badge tone={r.decision === "accepted" ? "green" : "gray"}>{humanize(r.decision)}</Badge>
                      ) : !latest ? (
                        <Badge tone="gray">Superseded</Badge>
                      ) : canDecide ? (
                        <RecommendationButtons caseId={c.id} recommendationId={r.id} />
                      ) : null}
                    </div>
                  );
                })}
              </div>
            ) : (
              <Empty>No suggestion for this case.</Empty>
            )}
          </Card>

          <Card title="Action history">
            {actions.data?.data.length ? (
              <ul className="divide-y divide-slate-100 text-sm">
                {actions.data.data.map((a) => (
                  <li key={a.id} className="py-2">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-medium">{humanize(a.type)}</span>
                      <Badge tone={a.status === "applied" ? "green" : a.status === "accepted" ? "blue" : "red"}>
                        {a.status}
                      </Badge>
                    </div>
                    <p className="text-slate-600">“{a.reason}”</p>
                    <p className="text-xs text-slate-500">
                      {a.actor.display_name} · {relative(a.created_at, now)} ·{" "}
                      <span className="font-mono">{a.temporal_ref}</span>
                    </p>
                  </li>
                ))}
              </ul>
            ) : (
              <Empty>No actions yet.</Empty>
            )}
          </Card>
        </div>
      </div>
    </>
  );
}

function BackLink() {
  return (
    <Link href="/cases" className="mb-3 inline-block text-sm text-slate-500 hover:text-slate-800">
      ← All cases
    </Link>
  );
}

function dotColor(type: string) {
  if (type.startsWith("payment_failed") || type.startsWith("dispute") || type === "invoice_overdue")
    return "bg-rose-500";
  if (type === "payment_succeeded" || type === "case_resolved") return "bg-emerald-500";
  if (type === "action_recorded" || type === "customer_linked") return "bg-blue-500";
  if (type === "facts_changed") return "bg-violet-500";
  if (type === "mode_changed" || type === "access_changed") return "bg-amber-500";
  return "bg-slate-400";
}
