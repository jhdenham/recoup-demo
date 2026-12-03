"""OpenAI adapter: structured output through the Responses API, with no tools."""

import json
from collections.abc import Callable
from typing import Any

import openai
from pydantic import BaseModel, ValidationError

from .base import LlmCallContext, LlmError, LlmResult, LlmUsage, apply_check


class OpenAiAdapter:
    provider = "openai"

    def __init__(
        self, *, api_key: str, model: str, timeout_seconds: float, client: Any = None
    ) -> None:
        self.model = model
        self._timeout = timeout_seconds
        # The key is passed explicitly, so an ambient OPENAI_API_KEY alone never turns the
        # model on; one retry, so a slow model can't hold the workflow for long.
        self._client = client or openai.AsyncOpenAI(
            api_key=api_key, timeout=timeout_seconds, max_retries=1
        )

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
        try:
            response = await self._client.responses.parse(
                model=self.model,
                instructions=system,
                input=json.dumps(input, sort_keys=True, default=str),
                text_format=output_model,
                store=False,
                timeout=self._timeout,
            )
        except openai.APITimeoutError as exc:
            raise LlmError(f"{type(exc).__name__}: {exc}", "timeout") from exc
        except ValidationError as exc:
            raise LlmError(f"ValidationError: {exc}", "invalid_output") from exc
        except openai.OpenAIError as exc:
            raise LlmError(f"{type(exc).__name__}: {exc}", "error") from exc

        usage = _usage(response)
        request_id = getattr(response, "id", None)
        parsed = response.output_parsed
        if parsed is None:
            reason = getattr(response.incomplete_details, "reason", None)
            kind = (
                "refusal" if reason == "content_filter" or _refused(response) else "invalid_output"
            )
            detail = reason or ("refusal" if kind == "refusal" else "no parsed output")
            raise LlmError(
                f"The model gave no answer ({detail}; status {response.status})",
                kind,
                usage,
                request_id,
            )
        return apply_check(LlmResult(parsed, self.label, usage, request_id), check)


def _usage(response: Any) -> LlmUsage:
    usage = getattr(response, "usage", None)
    if usage is None:
        return LlmUsage()
    return LlmUsage(
        input_tokens=getattr(usage, "input_tokens", None),
        output_tokens=getattr(usage, "output_tokens", None),
    )


def _refused(response: Any) -> bool:
    """Did any output item carry a refusal instead of an answer?"""
    for item in getattr(response, "output", None) or []:
        for part in getattr(item, "content", None) or []:
            if getattr(part, "type", None) == "refusal":
                return True
    return False
