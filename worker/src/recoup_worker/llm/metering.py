"""`MeteredAdapter`: wraps any adapter and records one row per call, failures included.

Each record (`LlmCallInput`) has the call's purpose and subject, provider and model, outcome,
latency, tokens, and the cost at call time from the configured prices (`LlmPricing`). Prices
change, so the prices used are stored with the cost, and tokens are kept so it can be
recomputed. Never the prompt or the answer.

Recording is best effort: a failed record is logged and never changes the call's result.
"""

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from pydantic import BaseModel

from recoup_shared.api_models import LlmCallInput

from .base import LlmAdapter, LlmCallContext, LlmError, LlmResult, LlmUsage, Outcome

log = logging.getLogger(__name__)

_MICROS = 1_000_000


class LlmCallRecorder(Protocol):
    async def record(self, call: LlmCallInput) -> None: ...


@dataclass(frozen=True)
class LlmPricing:
    """Prices per million tokens, in millionths of the currency (micros)."""

    input_micros_per_mtok: int
    output_micros_per_mtok: int
    currency: str = "usd"

    @classmethod
    def per_mtok(
        cls, input_price: float, output_price: float, currency: str = "usd"
    ) -> "LlmPricing":
        """From prices per million tokens in currency units."""
        return cls(round(input_price * _MICROS), round(output_price * _MICROS), currency)

    def cost_micros(self, usage: LlmUsage) -> int | None:
        if usage.input_tokens is None or usage.output_tokens is None:
            return None
        total = (
            usage.input_tokens * self.input_micros_per_mtok
            + usage.output_tokens * self.output_micros_per_mtok
        )
        return round(total / _MICROS)


class MeteredAdapter:
    """`prices` is keyed by `provider:model` (the adapter's label). A model with no price gets
    no cost on its records, never a guessed one; its tokens are still recorded."""

    def __init__(
        self,
        inner: LlmAdapter,
        recorder: LlmCallRecorder,
        prices: Mapping[str, LlmPricing] | None = None,
    ) -> None:
        self._inner = inner
        self._recorder = recorder
        self._pricing = (prices or {}).get(inner.label)
        if self._pricing is None:
            log.warning(
                "No price for %s in LLM_PRICES_PER_MTOK: its calls are recorded without a cost",
                inner.label,
            )

    @property
    def provider(self) -> str:
        return self._inner.provider

    @property
    def model(self) -> str:
        return self._inner.model

    @property
    def label(self) -> str:
        return self._inner.label

    async def complete[T: BaseModel](
        self,
        *,
        system: str,
        input: dict[str, Any],
        output_model: type[T],
        context: LlmCallContext,
        check: Callable[[T], str | None] | None = None,
    ) -> LlmResult[T]:
        started_at = datetime.now(UTC)
        start = time.monotonic()
        try:
            result = await self._inner.complete(
                system=system, input=input, output_model=output_model, context=context, check=check
            )
        except LlmError as exc:
            await self._record(
                context, started_at, start, exc.kind, exc.usage, exc.provider_request_id, str(exc)
            )
            raise
        except Exception as exc:  # an adapter bug: still a failed call worth recording
            await self._record(
                context,
                started_at,
                start,
                "error",
                LlmUsage(),
                None,
                f"{type(exc).__name__}: {exc}",
            )
            raise LlmError(f"{type(exc).__name__}: {exc}") from exc
        await self._record(
            context, started_at, start, "ok", result.usage, result.provider_request_id, None
        )
        return result

    async def _record(
        self,
        context: LlmCallContext,
        started_at: datetime,
        start: float,
        outcome: Outcome,
        usage: LlmUsage,
        provider_request_id: str | None,
        error: str | None,
    ) -> None:
        latency_ms = max(0, round((time.monotonic() - start) * 1000))
        pricing = self._pricing
        try:
            call = LlmCallInput.model_validate(
                {
                    "purpose": context.purpose,
                    "provider": self.provider,
                    "model": self.model,
                    "case_id": context.case_id,
                    "subject_ref": context.subject_ref,
                    "outcome": outcome,
                    "error": error[:500] if error else None,
                    "started_at": started_at,
                    "latency_ms": latency_ms,
                    "input_tokens": usage.input_tokens,
                    "output_tokens": usage.output_tokens,
                    "provider_request_id": provider_request_id,
                    "input_price_micros_per_mtok": pricing.input_micros_per_mtok
                    if pricing
                    else None,
                    "output_price_micros_per_mtok": pricing.output_micros_per_mtok
                    if pricing
                    else None,
                    "cost_micros": pricing.cost_micros(usage) if pricing else None,
                    "currency": pricing.currency if pricing else None,
                }
            )
            await self._recorder.record(call)
        except Exception as exc:  # best effort: never change the call's result
            log.warning("LLM call record for %s not stored: %s", context.purpose, exc)
