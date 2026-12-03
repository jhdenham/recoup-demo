"""The case assessment: an advisory recommendation read from the customer snapshot.

Two assessors share one interface (`Assessor.assess(snapshot, terms, case_id)`):

- `RulesAssessor` is deterministic and always available. It reads the snapshot's derived
  flags and cites each flag's reason with the dates of the facts behind it.
- `LlmAssessor` asks a model through an `LlmAdapter` (`recoup_worker.llm`), with the
  snapshot, the segment's policy terms and the rules' answer as structured input. It uses
  rules instead, and says so in the first reason, when the snapshot is stale or missing key
  facts, or when the model errors, times out, refuses, or answers outside the schema or the
  policy's limits. The answer's checks run inside the adapter call, so a refused answer is
  recorded as `rejected` in `llm_calls` (with every other call, when the adapter is metered).

Either way the result is only advice: it is stored for a person to accept or override, and
nothing in the workflow acts on it.
"""

import re
from datetime import datetime
from typing import Any, Literal, Protocol

from pydantic import BaseModel

from recoup_shared.api_models import (
    CustomerSnapshot,
    DerivedFlag,
    DerivedFlagName,
    RecommendationInput,
    SegmentPolicy,
    Suggestion,
)
from recoup_shared.money import format_money

from .llm import LlmAdapter, LlmCallContext, LlmError

RULES = "rules"
Name = DerivedFlagName

_TYPE_LABELS = {
    "usage_daily": "usage",
    "account": "account (CRM)",
    "support": "support",
    "payment": "payment",
}
_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
# Money fields (integer minor units) that get a formatted `<name>_display` beside them.
_MONEY_FIELDS = ("amount", "amount_due", "contract_value", "high_value_threshold")


PURPOSE = "case_assessment"  # `llm_calls.purpose`

# What the first reason says when the model's answer couldn't be used, by failure kind.
_FAILURES = {
    "timeout": "it timed out",
    "refusal": "the model declined",
    "invalid_output": "its answer didn't fit the expected shape",
    "error": "the call failed",
}


class Assessor(Protocol):
    async def assess(
        self, snapshot: CustomerSnapshot, terms: SegmentPolicy, case_id: str | None = None
    ) -> RecommendationInput:
        """Assess the case from its customer's snapshot under the pinned segment terms."""
        ...


def _day(at: datetime) -> str:
    return at.date().isoformat()


def _latest(flag: DerivedFlag) -> str | None:
    return _day(max(f.as_of for f in flag.derived_from)) if flag.derived_from else None


def cite(flag: DerivedFlag) -> str:
    """The flag's reason with the date of the newest fact behind it."""
    latest = _latest(flag)
    match flag.name:
        case Name.repeat_late_payer:
            tail = f"; the most recent on {latest}" if latest else ""
        case Name.usage_declining:
            tail = f"; daily usage through {latest}" if latest else ""
        case Name.open_billing_ticket:
            tail = f" (support data as of {latest})" if latest else ""
        case Name.high_value:
            tail = f" (CRM account as of {latest})" if latest else ""
        case _:
            tail = ""
    return f"{flag.reason}{tail}."


def staleness_reasons(snapshot: CustomerSnapshot) -> list[str]:
    """Why the snapshot is too old or thin for the model, e.g. "Usage data is 6 days old
    (limit 3)"."""
    out = []
    for fact_type, s in sorted((snapshot.staleness or {}).items(), key=lambda kv: str(kv[0])):
        if not s.stale:
            continue
        label = _TYPE_LABELS.get(str(fact_type), str(fact_type))
        if s.as_of is None or s.age_days is None:
            out.append(f"No {label} data")
        else:
            days = round(s.age_days)
            out.append(
                f"{label.capitalize()} data is {days} day{'s' if days != 1 else ''} old "
                f"(limit {s.limit_days}, as of {_day(s.as_of)})"
            )
    return out


def facts_as_of(snapshot: CustomerSnapshot) -> datetime:
    """How current the data is: the newest fact in the snapshot."""
    return max((f.as_of for f in snapshot.facts), default=snapshot.as_of)


def _policy_reason(snapshot: CustomerSnapshot, terms: SegmentPolicy) -> str:
    segment = str(snapshot.customer.segment).replace("_", "-")
    return (
        f"Policy {snapshot.policy_version}: the {segment} segment starts "
        f"{terms.start_mode.value} with {terms.grace_days} days' grace."
    )


def rules_suggestion(
    snapshot: CustomerSnapshot, terms: SegmentPolicy
) -> tuple[Suggestion, list[str]]:
    """The deterministic suggestion and its reasons. First match wins; never beyond the
    segment's grace."""
    flags = {f.name: f for f in snapshot.flags or []}
    owner = "account_owner" if terms.owner_outreach else "automation"
    mode, grace = terms.start_mode.value, terms.grace_days
    late, declining = flags.get(Name.repeat_late_payer), flags.get(Name.usage_declining)

    def suggest(**fields: object) -> Suggestion:
        values = {"mode": mode, "grace_days": grace, "offer_extension": False, "route_to": owner}
        return Suggestion.model_validate({**values, **fields})

    if (flag := flags.get(Name.provisional_customer)) is not None:
        return suggest(route_to="support"), [
            cite(flag),
            "Support should link the customer before recovery goes further.",
        ]
    if (flag := flags.get(Name.open_billing_ticket)) is not None:
        return suggest(mode="suspended", route_to="support"), [
            cite(flag),
            "Resolve the billing ticket before any collection or access change.",
        ]
    if late is not None and declining is not None:
        return suggest(grace_days=0), [
            cite(late),
            cite(declining),
            "A repeat late payer whose usage is falling: no extra grace and no offer of more time.",
        ]
    if late is not None:
        return suggest(grace_days=0), [
            cite(late),
            "A repeat late payer: no extra grace beyond what the policy requires.",
        ]
    if declining is not None:
        return suggest(route_to="account_owner"), [
            cite(declining),
            "Usage is falling, so the account owner should check in before access changes.",
        ]
    if (flag := flags.get(Name.high_value)) is not None:
        return suggest(route_to="account_owner", offer_extension=True), [
            cite(flag),
            "A healthy high-value account: the owner should reach out and can offer more time.",
        ]
    return suggest(), ["No risk flags in the snapshot, so follow the policy."]


def _recommendation(
    snapshot: CustomerSnapshot,
    suggestion: Suggestion,
    reasons: list[str],
    model: str,
) -> RecommendationInput:
    return RecommendationInput(
        suggestion=suggestion,
        reasons=reasons,
        facts_as_of=facts_as_of(snapshot),
        snapshot_hash=snapshot.snapshot_hash,
        policy_version=snapshot.policy_version or "",
        model=model,
    )


class RulesAssessor:
    """Rules only. `why` is the first reason, saying why no model was used."""

    def __init__(self, why: str = "No model is configured, so this uses rules only.") -> None:
        self._why = why

    async def assess(
        self, snapshot: CustomerSnapshot, terms: SegmentPolicy, case_id: str | None = None
    ) -> RecommendationInput:
        return rules_assessment(snapshot, terms, self._why)


def rules_assessment(
    snapshot: CustomerSnapshot, terms: SegmentPolicy, why: str | None
) -> RecommendationInput:
    suggestion, reasons = rules_suggestion(snapshot, terms)
    stale = staleness_reasons(snapshot) if snapshot.stale else []
    if stale:
        why = f"{'; '.join(stale)}, so this uses rules only."
    lead = [why] if why else []
    return _recommendation(
        snapshot, suggestion, [*lead, *reasons, _policy_reason(snapshot, terms)], RULES
    )


# ── The model's answer ──


class LlmSuggestion(BaseModel):
    mode: Literal["delegated", "managed", "suspended"]
    grace_days: int
    offer_extension: bool
    route_to: Literal["automation", "account_owner", "support"]


class LlmAnswer(BaseModel):
    suggestion: LlmSuggestion
    reasons: list[str]


SYSTEM_PROMPT = """\
You assess one failed-payment recovery case for a B2B software company. You are advisory:
a person (or a policy rule) decides what to do. You cannot act.

The input is JSON with:
- "snapshot": the customer, the newest fact of each type, derived flags (each with a reason
  and the dated facts it came from) and how fresh each fact type is.
- "policy": the customer's segment terms under the case's pinned policy.
- "rules_baseline": what the deterministic rules suggest, for reference.

Suggest a treatment: the recovery mode, the grace period in days, whether to offer the
customer more time, and who should handle the case (automation, the account owner, or
support). Never suggest more grace than policy.grace_days. Use only the input; do not
assume facts it does not contain.

Money values are integers in minor units (cents for USD). Each has a formatted
"<field>_display" beside it: quote that, never the raw integer.

Give 2 to 5 short reasons in plain English. Every reason must cite a specific fact or flag
from the snapshot together with its date in YYYY-MM-DD form.
"""


def with_money_display(data: Any, currency: str = "usd") -> Any:
    """A copy of JSON data with `<field>_display` ("$144,000.00") beside each money field.

    Money is stored in minor units (cents); given the raw number alone, a model can read
    14400000 as $14.4M. A dict's own `currency` is used, else the nearest enclosing one.
    """
    if isinstance(data, list):
        return [with_money_display(item, currency) for item in data]
    if not isinstance(data, dict):
        return data
    currency = str(data.get("currency") or currency)
    out: dict[str, Any] = {}
    for key, value in data.items():
        out[key] = with_money_display(value, currency)
        if key in _MONEY_FIELDS and isinstance(value, int) and not isinstance(value, bool):
            out[f"{key}_display"] = format_money(value, currency)
    return out


def check_answer(answer: LlmAnswer, terms: SegmentPolicy) -> str | None:
    """Why the model's answer can't be used, or None if it can."""
    if answer.suggestion.grace_days < 0 or answer.suggestion.grace_days > terms.grace_days:
        return f"it suggested {answer.suggestion.grace_days} days' grace, beyond the policy's"
    reasons = [r.strip() for r in answer.reasons]
    if not reasons or any(not r for r in reasons):
        return "it gave no reasons"
    if any(not _DATE.search(r) for r in reasons):
        return "a reason cited no dated fact"
    return None


class LlmAssessor:
    """Asks the model when the data is fresh; otherwise, or on any failure, uses rules."""

    def __init__(self, adapter: LlmAdapter) -> None:
        self._adapter = adapter

    async def assess(
        self, snapshot: CustomerSnapshot, terms: SegmentPolicy, case_id: str | None = None
    ) -> RecommendationInput:
        if snapshot.stale:
            return rules_assessment(snapshot, terms, None)  # says which facts are stale
        baseline_suggestion, baseline_reasons = rules_suggestion(snapshot, terms)
        snapshot_json = snapshot.model_dump(mode="json", exclude_none=True)
        currency = _currency(snapshot_json)
        try:
            result = await self._adapter.complete(
                system=SYSTEM_PROMPT,
                input={
                    "snapshot": with_money_display(snapshot_json, currency),
                    "policy": with_money_display(
                        terms.model_dump(mode="json", exclude_none=True), currency
                    ),
                    "rules_baseline": {
                        "suggestion": baseline_suggestion.model_dump(
                            mode="json", exclude_none=True
                        ),
                        "reasons": baseline_reasons,
                    },
                },
                output_model=LlmAnswer,
                context=LlmCallContext(PURPOSE, case_id, snapshot.snapshot_hash),
                check=lambda answer: check_answer(answer, terms),
            )
        except LlmError as exc:
            problem = str(exc) if exc.kind == "rejected" else _FAILURES[exc.kind]
            return self._fallback(snapshot, terms, problem)
        suggestion = Suggestion.model_validate(result.output.suggestion.model_dump())
        reasons = [r.strip() for r in result.output.reasons]
        return _recommendation(snapshot, suggestion, reasons, result.label)

    def _fallback(
        self, snapshot: CustomerSnapshot, terms: SegmentPolicy, problem: str
    ) -> RecommendationInput:
        why = f"The model's answer couldn't be used ({problem}), so this uses rules only."
        return rules_assessment(snapshot, terms, why)


def _currency(snapshot: dict[str, Any]) -> str:
    """The snapshot's currency (from its facts), for money with no currency of its own."""
    for fact in snapshot.get("facts", []):
        value = fact.get("value")
        if isinstance(value, dict) and value.get("currency"):
            return str(value["currency"])
    return "usd"


def assessor_for(adapter: LlmAdapter | None) -> Assessor:
    return LlmAssessor(adapter) if adapter is not None else RulesAssessor()
