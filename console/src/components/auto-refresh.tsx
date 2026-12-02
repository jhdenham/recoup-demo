"use client";

import { useRouter } from "next/navigation";
import { useEffect } from "react";

/** Polls the current route while a background workflow runs. */
export function AutoRefresh({ everyMs, label }: { everyMs: number; label: string }) {
  const router = useRouter();
  useEffect(() => {
    const t = setInterval(() => router.refresh(), everyMs);
    return () => clearInterval(t);
  }, [router, everyMs]);
  return (
    <p className="mb-4 flex items-center gap-2 rounded-md bg-blue-50 px-3 py-2 text-sm text-blue-800">
      <span className="h-2 w-2 animate-pulse rounded-full bg-blue-500" /> {label}
    </p>
  );
}
