"""LLM adapters: the only way the worker talks to a model. See `base.py`.

To try another provider or model, add an adapter beside `openai_adapter.py` and a branch in
`adapter_from_settings`; callers don't change. Wrap the adapter in `MeteredAdapter`
(`metering.py`) to record each call's outcome, latency, tokens and cost.
"""

from recoup_shared.settings import Settings

from .base import LlmAdapter, LlmCallContext, LlmError, LlmResult, LlmUsage
from .metering import LlmCallRecorder, LlmPricing, MeteredAdapter

__all__ = [
    "LlmAdapter",
    "LlmCallContext",
    "LlmCallRecorder",
    "LlmError",
    "LlmPricing",
    "LlmResult",
    "LlmUsage",
    "MeteredAdapter",
    "adapter_from_settings",
    "prices_from_settings",
]


def adapter_from_settings(settings: Settings) -> LlmAdapter | None:
    """The configured adapter, or `None` (rules only) if no provider or key is set."""
    provider = settings.llm_provider.strip().lower()
    if provider == "openai" and settings.openai_api_key:
        from .openai_adapter import OpenAiAdapter

        return OpenAiAdapter(
            api_key=settings.openai_api_key,
            model=settings.llm_model,
            timeout_seconds=settings.llm_timeout_seconds,
        )
    if provider and provider != "openai":
        raise ValueError(f"Unknown LLM_PROVIDER {settings.llm_provider!r} (known: openai)")
    return None


def prices_from_settings(settings: Settings) -> dict[str, LlmPricing]:
    """Prices by `provider:model` from `LLM_PRICES_PER_MTOK`."""
    return {
        label: LlmPricing.per_mtok(price.input, price.output)
        for label, price in settings.llm_prices_per_mtok.items()
    }
