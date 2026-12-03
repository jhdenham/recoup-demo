"""The interface every LLM adapter implements.

The worker never calls a model SDK directly: the assessment (and anything else that wants a
model) takes an `LlmAdapter`, so providers and models can be swapped, compared or faked in
tests without touching the caller. Only modules in `recoup_worker.llm` import a provider
SDK (`tests/test_boundaries.py` checks this).

Every call reports what it cost (`LlmUsage`) on success and, where the provider says, on
failure, so `MeteredAdapter` (`metering.py`) can record one row per call.

Adapters are given no tools: they can only answer, never act.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from pydantic import BaseModel

# How a call ended. `rejected`: the model answered, but the caller's `check` refused it.
Outcome = Literal["ok", "rejected", "timeout", "refusal", "invalid_output", "error"]
FailureKind = Literal["rejected", "timeout", "refusal", "invalid_output", "error"]


@dataclass(frozen=True)
class LlmUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None


@dataclass(frozen=True)
class LlmCallContext:
    """What a call is for, so its record can be reported on. Not sent to the model."""

    purpose: str  # e.g. "case_assessment"
    case_id: str | None = None
    subject_ref: str | None = None  # e.g. the snapshot hash an assessment read


class LlmError(Exception):
    """The model gave no usable answer. Callers fall back to something deterministic."""

    def __init__(
        self,
        message: str,
        kind: FailureKind = "error",
        usage: LlmUsage | None = None,
        provider_request_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.kind: FailureKind = kind
        self.usage = usage or LlmUsage()
        self.provider_request_id = provider_request_id


@dataclass(frozen=True)
class LlmResult[T: BaseModel]:
    output: T
    # What answered, as `<provider>:<model>` (stored with whatever the answer is used for).
    label: str
    usage: LlmUsage = LlmUsage()
    provider_request_id: str | None = None


# A caller's check of an answer: why it can't be used, or None if it can.
Check = Callable[[Any], str | None]


class LlmAdapter(Protocol):
    @property
    def provider(self) -> str: ...

    @property
    def model(self) -> str: ...

    @property
    def label(self) -> str:
        """`<provider>:<model>`, e.g. `openai:gpt-6-luna`."""
        ...

    async def complete[T: BaseModel](
        self,
        *,
        system: str,
        input: dict[str, Any],
        output_model: type[T],
        context: LlmCallContext,
        check: Callable[[T], str | None] | None = None,
    ) -> LlmResult[T]:
        """Answer `input` (sent as JSON) under the `system` instructions with an object
        that validates as `output_model` and passes `check`. Raises `LlmError` for any
        failure, with its `kind`."""
        ...


def apply_check[T: BaseModel](
    result: LlmResult[T], check: Callable[[T], str | None] | None
) -> LlmResult[T]:
    """Raise `LlmError(kind="rejected")`, keeping the usage, if `check` refuses the answer."""
    if check is not None and (problem := check(result.output)) is not None:
        raise LlmError(problem, "rejected", result.usage, result.provider_request_id)
    return result
