"""The adapter layer: the OpenAI adapter against a stand-in client (no network), and the
metering wrapper that records one row per call."""

from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest
from pydantic import BaseModel

from recoup_shared.api_models import LlmCallInput
from recoup_worker.llm import (
    LlmCallContext,
    LlmError,
    LlmPricing,
    LlmUsage,
    MeteredAdapter,
)
from recoup_worker.llm.fake import FakeAdapter
from recoup_worker.llm.openai_adapter import OpenAiAdapter

CONTEXT = LlmCallContext("case_assessment", "cas_01JDEMO0000000000000000000", "sha256:abc")


class Answer(BaseModel):
    text: str


# ── OpenAI adapter ──


class FakeResponses:
    def __init__(self, result: Any) -> None:
        self.result = result
        self.kwargs: dict[str, Any] = {}

    async def parse(self, **kwargs: Any) -> Any:
        self.kwargs = kwargs
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _adapter(result: Any) -> tuple[OpenAiAdapter, FakeResponses]:
    responses = FakeResponses(result)
    client = SimpleNamespace(responses=responses)
    adapter = OpenAiAdapter(api_key="sk-test", model="gpt-6-luna", timeout_seconds=5, client=client)
    return adapter, responses


def _response(
    output: Any, status: str = "completed", incomplete: Any = None, parts: list[Any] | None = None
) -> Any:
    return SimpleNamespace(
        id="resp_123",
        output_parsed=output,
        status=status,
        incomplete_details=incomplete,
        output=[SimpleNamespace(content=parts or [])],
        usage=SimpleNamespace(input_tokens=2100, output_tokens=310),
    )


async def _complete(adapter: OpenAiAdapter, check: Any = None) -> Any:
    return await adapter.complete(
        system="Be brief.",
        input={"b": 1, "a": 2},
        output_model=Answer,
        context=CONTEXT,
        check=check,
    )


async def test_sends_instructions_json_input_and_the_schema_with_no_tools() -> None:
    adapter, responses = _adapter(_response(Answer(text="ok")))
    result = await _complete(adapter)
    assert result.output == Answer(text="ok")
    assert result.label == "openai:gpt-6-luna"
    assert result.usage == LlmUsage(input_tokens=2100, output_tokens=310)
    assert result.provider_request_id == "resp_123"
    assert responses.kwargs["model"] == "gpt-6-luna"
    assert responses.kwargs["instructions"] == "Be brief."
    assert responses.kwargs["input"] == '{"a": 2, "b": 1}'
    assert responses.kwargs["text_format"] is Answer
    assert responses.kwargs["timeout"] == 5
    assert "tools" not in responses.kwargs


@pytest.mark.parametrize(
    ("response", "kind"),
    [
        (_response(None, "incomplete", SimpleNamespace(reason="content_filter")), "refusal"),
        (_response(None, parts=[SimpleNamespace(type="refusal")]), "refusal"),
        (
            _response(None, "incomplete", SimpleNamespace(reason="max_output_tokens")),
            "invalid_output",
        ),
    ],
)
async def test_no_parsed_output_is_typed_and_keeps_usage(response: Any, kind: str) -> None:
    adapter, _ = _adapter(response)
    with pytest.raises(LlmError) as failed:
        await _complete(adapter)
    assert failed.value.kind == kind
    assert failed.value.usage.input_tokens == 2100
    assert failed.value.provider_request_id == "resp_123"


async def test_sdk_errors_are_typed() -> None:
    request = httpx.Request("POST", "https://api.openai.test/v1/responses")
    adapter, _ = _adapter(openai.APITimeoutError(request=request))
    with pytest.raises(LlmError, match="APITimeoutError") as failed:
        await _complete(adapter)
    assert failed.value.kind == "timeout"

    adapter, _ = _adapter(openai.APIConnectionError(request=request))
    with pytest.raises(LlmError) as failed:
        await _complete(adapter)
    assert failed.value.kind == "error"


async def test_a_failed_check_is_rejected_with_usage() -> None:
    adapter, _ = _adapter(_response(Answer(text="ok")))
    with pytest.raises(LlmError, match="too short") as failed:
        await _complete(adapter, check=lambda answer: "too short")
    assert failed.value.kind == "rejected"
    assert failed.value.usage.output_tokens == 310


# ── Metering ──


class Recorder:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[LlmCallInput] = []
        self.fail = fail

    async def record(self, call: LlmCallInput) -> None:
        if self.fail:
            raise RuntimeError("Case API down")
        self.calls.append(call)


PRICES = {"fake:fake-model": LlmPricing.per_mtok(2.0, 8.0)}


async def test_records_a_successful_call_with_cost_at_call_time() -> None:
    recorder = Recorder()
    metered = MeteredAdapter(FakeAdapter({"text": "ok"}), recorder, PRICES)
    result = await metered.complete(system="", input={}, output_model=Answer, context=CONTEXT)
    assert result.output.text == "ok"
    [call] = recorder.calls
    assert (call.purpose, call.provider, call.model, call.outcome.value) == (
        "case_assessment",
        "fake",
        "fake-model",
        "ok",
    )
    assert (call.case_id.root, call.subject_ref) == (CONTEXT.case_id, "sha256:abc")
    assert (call.input_tokens, call.output_tokens) == (1000, 200)
    # 1000 × $2/M + 200 × $8/M = $0.0036 = 3600 micros.
    assert (call.input_price_micros_per_mtok, call.output_price_micros_per_mtok) == (
        2_000_000,
        8_000_000,
    )
    assert (call.cost_micros, call.currency) == (3600, "usd")
    assert call.latency_ms >= 0
    assert call.error is None


async def test_records_failures_with_their_kind() -> None:
    recorder = Recorder()
    metered = MeteredAdapter(FakeAdapter(None), recorder, PRICES)  # a refusal
    with pytest.raises(LlmError):
        await metered.complete(system="", input={}, output_model=Answer, context=CONTEXT)
    rejected = MeteredAdapter(FakeAdapter({"text": "ok"}), recorder, PRICES)
    with pytest.raises(LlmError):
        await rejected.complete(
            system="", input={}, output_model=Answer, context=CONTEXT, check=lambda a: "no"
        )
    assert [c.outcome.value for c in recorder.calls] == ["refusal", "rejected"]
    assert recorder.calls[1].error == "no"
    assert recorder.calls[1].cost_micros == 3600  # an answer we refused still cost money


async def test_unexpected_adapter_errors_are_recorded_and_become_llm_errors() -> None:
    recorder = Recorder()
    metered = MeteredAdapter(FakeAdapter(KeyError("boom")), recorder)
    with pytest.raises(LlmError, match="KeyError"):
        await metered.complete(system="", input={}, output_model=Answer, context=CONTEXT)
    [call] = recorder.calls
    assert (call.outcome.value, call.cost_micros, call.input_price_micros_per_mtok) == (
        "error",
        None,
        None,
    )


async def test_a_failed_record_never_changes_the_result() -> None:
    metered = MeteredAdapter(FakeAdapter({"text": "ok"}), Recorder(fail=True), PRICES)
    result = await metered.complete(system="", input={}, output_model=Answer, context=CONTEXT)
    assert result.output.text == "ok"


async def test_a_model_without_a_price_gets_no_cost_never_another_models() -> None:
    recorder = Recorder()
    other = MeteredAdapter(FakeAdapter({"text": "ok"}, model="other-model"), recorder, PRICES)
    await other.complete(system="", input={}, output_model=Answer, context=CONTEXT)
    [call] = recorder.calls
    assert (call.model, call.input_tokens) == ("other-model", 1000)
    assert (call.cost_micros, call.input_price_micros_per_mtok, call.currency) == (None, None, None)


def test_no_cost_without_token_counts() -> None:
    assert LlmPricing.per_mtok(2.0, 8.0).cost_micros(LlmUsage(None, 10)) is None


def test_prices_come_from_settings_by_provider_and_model() -> None:
    from recoup_shared.settings import Settings
    from recoup_worker.llm import prices_from_settings

    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        llm_prices_per_mtok={"openai:gpt-6-luna": {"input": 0.10, "output": 0.50}},
    )
    assert prices_from_settings(settings) == {
        "openai:gpt-6-luna": LlmPricing(100_000, 500_000, "usd")
    }


def test_prices_parse_from_the_environment_as_json(monkeypatch: pytest.MonkeyPatch) -> None:
    from recoup_shared.settings import Settings

    monkeypatch.setenv(
        "LLM_PRICES_PER_MTOK", '{"openai:gpt-6-luna": {"input": 0.10, "output": 0.50}}'
    )
    price = Settings(_env_file=None).llm_prices_per_mtok["openai:gpt-6-luna"]  # type: ignore[call-arg]
    assert (price.input, price.output) == (0.10, 0.50)
