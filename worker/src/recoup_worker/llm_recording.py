"""Records LLM calls in the Case API's `llm_calls` table (`POST /v1/internal/llm-calls`).

The worker has no database access, so the metering wrapper (`recoup_worker.llm.metering`)
hands each record to this recorder. Each record gets its own Idempotency-Key; nothing
retries a record, so a lost response can't store it twice.
"""

import uuid

from recoup_shared.api_models import LlmCallInput

from .case_api import CaseApi


class CaseApiLlmRecorder:
    def __init__(self, api: CaseApi) -> None:
        self._api = api

    async def record(self, call: LlmCallInput) -> None:
        await self._api.request(
            "POST",
            "/v1/internal/llm-calls",
            json=call.model_dump(mode="json", exclude_none=True),
            headers={"Idempotency-Key": f"llm-{uuid.uuid4()}"},
        )
