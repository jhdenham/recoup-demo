"use client";

import { useActionState, useState } from "react";
import { btn, ProblemCard } from "@/components/ui";
import { decideRecommendation, type DecisionState } from "./actions";

export function RecommendationButtons({ caseId, recommendationId }: { caseId: string; recommendationId: string }) {
  const [key] = useState(() => crypto.randomUUID());
  const [state, formAction, pending] = useActionState<DecisionState, FormData>(
    decideRecommendation.bind(null, caseId, recommendationId),
    {},
  );
  return (
    <div className="space-y-2">
      <form action={formAction} className="flex gap-2">
        <input type="hidden" name="idempotency_key" value={key} />
        <button name="decision" value="accepted" disabled={pending} className={btn.secondary}>
          Accept
        </button>
        <button name="decision" value="overridden" disabled={pending} className={btn.secondary}>
          Override
        </button>
      </form>
      {state.problem && <ProblemCard problem={state.problem} />}
    </div>
  );
}
