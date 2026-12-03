"""A scripted adapter for tests: answers with what it's given, or raises."""

from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ValidationError

from .base import LlmCallContext, LlmError, LlmResult, LlmUsage, apply_check


class FakeAdapter:
    provider = "fake"

    def __init__(
        self,
        answer: dict[str, Any] | Exception | None = None,
        model: str = "fake-model",
        usage: LlmUsage | None = None,
    ) -> None:
        self.answer = answer
        self.model = model
        self.usage = usage or LlmUsage(input_tokens=1000, output_tokens=200)
        self.calls: list[dict[str, Any]] = []

    @property
    def label(self) -> str:
        return f"{self.provider}:{self.model}"

    async def complete[T: BaseModel](
        self,
        *,
        system: str,
        input: dict[str, Any],
        output_model: type[T],
        context: LlmCallContext,
        check: Callable[[T], str | None] | None = None,
    ) -> LlmResult[T]:
        self.calls.append({"system": system, "input": input, "context": context})
        if isinstance(self.answer, Exception):
            raise self.answer
        if self.answer is None:
            raise LlmError("The model gave no answer (refusal)", "refusal", self.usage)
        try:
            output = output_model.model_validate(self.answer)
        except ValidationError as exc:
            raise LlmError(str(exc), "invalid_output", self.usage) from exc
        return apply_check(LlmResult(output, self.label, self.usage, "fake_req_1"), check)
