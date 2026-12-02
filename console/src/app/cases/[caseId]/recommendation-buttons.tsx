"use client";

import { useState } from "react";
import { btn } from "@/components/ui";
import { decideRecommendation } from "./actions";

export function RecommendationButtons({ caseId, recommendationId }: { caseId: string; recommendationId: string }) {
  const [key] = useState(() => crypto.randomUUID());
  return (
    <div className="flex gap-2">
      <form action={decideRecommendation.bind(null, caseId, recommendationId, "accepted")}>
        <input type="hidden" name="idempotency_key" value={`${key}-a`} />
        <button className={btn.secondary}>Accept</button>
      </form>
      <form action={decideRecommendation.bind(null, caseId, recommendationId, "overridden")}>
        <input type="hidden" name="idempotency_key" value={`${key}-o`} />
        <button className={btn.secondary}>Override</button>
      </form>
    </div>
  );
}
