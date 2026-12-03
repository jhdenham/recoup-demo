import type { components } from "@/lib/api/schema";
import { humanize } from "@/lib/format";
import { Badge } from "./ui";

type S = components["schemas"];

export function ModeBadge({
  mode,
  reason,
}: {
  mode?: S["RecoveryMode"] | null;
  reason?: S["SuspensionReason"] | null;
}) {
  if (!mode) return <span className="text-slate-400">—</span>;
  const tone = mode === "delegated" ? "blue" : mode === "managed" ? "violet" : "amber";
  return (
    <Badge tone={tone} title={reason ? humanize(reason) : undefined}>
      {humanize(mode)}
      {reason && <span className="font-normal opacity-75">· {humanize(reason).toLowerCase()}</span>}
    </Badge>
  );
}

export function AccessBadge({ stage }: { stage: S["AccessStage"] }) {
  const tone = stage === "full" ? "green" : stage === "read_only" ? "amber" : "red";
  return <Badge tone={tone}>{stage === "read_only" ? "Read-only" : humanize(stage)}</Badge>;
}

export function StateBadge({ state, resolution }: { state: S["CaseState"]; resolution?: S["Resolution"] | null }) {
  if (state === "resolved")
    return <Badge tone={resolution === "recovered" ? "green" : "gray"}>{humanize(resolution ?? "resolved")}</Badge>;
  if (state === "pending_start") return <Badge>Pending start</Badge>;
  return <Badge tone="teal">Active</Badge>;
}

const kindLabel: Record<S["CaseKind"], string> = {
  failed_payment: "Failed payment",
  overdue_invoice: "Overdue invoice",
  dispute: "Dispute",
};
export function KindBadge({ kind }: { kind: S["CaseKind"] }) {
  return <Badge tone={kind === "dispute" ? "red" : "gray"}>{kindLabel[kind]}</Badge>;
}

const flagLabel: Record<string, [string, "amber" | "red" | "violet" | "gray"]> = {
  open_billing_ticket: ["Billing ticket", "amber"],
  provisional_customer: ["Provisional", "violet"],
  hard_decline: ["Hard decline", "red"],
  high_value: ["High value", "gray"],
  repeat_late_payer: ["Repeat late payer", "red"],
  usage_declining: ["Usage declining", "amber"],
};
export function Flags({ flags }: { flags?: S["Case"]["flags"] }) {
  if (!flags?.length) return null;
  return (
    <span className="inline-flex flex-wrap gap-1">
      {flags.map((f) => (
        <Badge key={f} tone={flagLabel[f]?.[1] ?? "gray"}>
          {flagLabel[f]?.[0] ?? f}
        </Badge>
      ))}
    </span>
  );
}

export function SegmentLabel({ segment }: { segment: S["Segment"] }) {
  return <span className="text-slate-500">{segment === "self_serve" ? "Self-serve" : humanize(segment)}</span>;
}
