"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useTransition } from "react";
import { inputBase } from "@/components/ui";

const selects = [
  {
    name: "mode",
    label: "Any mode",
    options: [
      ["delegated", "Delegated"],
      ["managed", "Managed"],
      ["suspended", "Suspended"],
    ],
  },
  {
    name: "kind",
    label: "Any kind",
    options: [
      ["failed_payment", "Failed payment"],
      ["overdue_invoice", "Overdue invoice"],
      ["dispute", "Dispute"],
    ],
  },
  {
    name: "segment",
    label: "Any segment",
    options: [
      ["self_serve", "Self-serve"],
      ["managed", "Managed"],
      ["enterprise", "Enterprise"],
    ],
  },
] as const;

export function CaseFilters() {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const [pending, startTransition] = useTransition();

  const set = (key: string, value: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    next.delete("cursor");
    startTransition(() => router.replace(`${pathname}?${next}`));
  };

  return (
    <div className={`mb-3 flex flex-wrap items-center gap-2 ${pending ? "opacity-60" : ""}`}>
      <input
        type="search"
        placeholder="Search customer, invoice or case ID"
        defaultValue={params.get("q") ?? ""}
        onKeyDown={(e) => e.key === "Enter" && set("q", e.currentTarget.value)}
        onBlur={(e) => e.currentTarget.value !== (params.get("q") ?? "") && set("q", e.currentTarget.value)}
        className={`${inputBase} w-72`}
      />
      {selects.map((s) => (
        <select
          key={s.name}
          value={params.get(s.name) ?? ""}
          onChange={(e) => set(s.name, e.target.value)}
          className={inputBase}
        >
          <option value="">{s.label}</option>
          {s.options.map(([v, l]) => (
            <option key={v} value={v}>
              {l}
            </option>
          ))}
        </select>
      ))}
    </div>
  );
}
