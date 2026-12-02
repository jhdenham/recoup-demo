import { api, API_BASE_URL } from "@/lib/api/client";
import { getPersona } from "@/lib/session";
import { NavLinks, type NavItem } from "./nav-links";
import { PersonaSwitcher } from "./persona-switcher";

const NAV: (NavItem & { scope: string })[] = [
  { href: "/cases", label: "Cases", scope: "cases:read" },
  { href: "/import", label: "Data import", scope: "ingest:read" },
  { href: "/unmatched", label: "Unmatched queue", scope: "ingest:read" },
  { href: "/policies", label: "Policies", scope: "policies:read" },
  { href: "/webhooks", label: "Webhooks", scope: "webhooks:manage" },
];

function Shell({ children }: { children: React.ReactNode }) {
  return (
    <aside className="sticky top-0 flex h-screen w-60 shrink-0 flex-col border-r border-slate-200 bg-white">
      <div className="border-b border-slate-100 px-4 py-4">
        <p className="text-sm font-semibold tracking-tight">Recovery Ops</p>
        <p className="text-xs text-slate-500">Failed payments, owned and audited</p>
      </div>
      {children}
    </aside>
  );
}

export function SidebarSkeleton() {
  return (
    <Shell>
      <div className="space-y-2 p-4">
        {NAV.map((n) => (
          <div key={n.href} className="h-6 animate-pulse rounded bg-slate-100" />
        ))}
      </div>
    </Shell>
  );
}

export async function Sidebar() {
  const persona = await getPersona();
  const client = await api();
  const { data: me } = await client.GET("/v1/me").catch(() => ({ data: undefined }));
  const items = NAV.filter((n) => !me || me.scopes.includes(n.scope));
  return (
    <Shell>
      <NavLinks items={items} />
      <div className="mt-auto space-y-3 border-t border-slate-100 p-4">
        <PersonaSwitcher key={persona} current={persona} />
        {me ? (
          <p className="text-xs text-slate-500">
            {me.owner_scoped ? "Sees only their own accounts" : "Sees all accounts"} · {me.scopes.length} scopes
          </p>
        ) : (
          <p className="text-xs text-rose-600">API unreachable at {API_BASE_URL}</p>
        )}
        <a href={`${API_BASE_URL}/docs`} target="_blank" className="block text-xs text-blue-700 hover:underline">
          API docs ↗
        </a>
      </div>
    </Shell>
  );
}
