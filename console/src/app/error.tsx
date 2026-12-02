"use client";

import { btn } from "@/components/ui";

export default function Error({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  return (
    <div className="max-w-xl rounded-lg border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800">
      <p className="font-semibold">Something went wrong loading this page.</p>
      <p className="mt-1">
        {error.message.includes("fetch failed")
          ? "The Case API is unreachable. Is the mock running (pnpm mock)?"
          : error.message}
      </p>
      <button onClick={reset} className={`${btn.secondary} mt-3`}>
        Try again
      </button>
    </div>
  );
}
