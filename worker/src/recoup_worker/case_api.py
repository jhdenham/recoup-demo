"""The worker's client for the Case API: its only way to read or write case data.

The worker has no database access. It calls the Case API with its service token
(`Bearer dev-worker` in the prototype). Errors map onto Temporal's retry rules: a client
error (4xx other than 408 and 429) won't succeed on retry, so it's non-retryable and
carries the problem `code` as its type. Anything else raises a normal exception, and the
activity is retried.
"""

from typing import Any

import httpx
from temporalio.exceptions import ApplicationError

from recoup_shared.settings import Settings

_RETRYABLE_CLIENT_ERRORS = {408, 429}


class CaseApi:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    @classmethod
    def from_settings(cls, settings: Settings) -> "CaseApi":
        return cls(
            httpx.AsyncClient(
                base_url=settings.case_api_base_url,
                headers={"Authorization": f"Bearer {settings.worker_api_token}"},
                timeout=httpx.Timeout(10.0),
            )
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        response = await self._client.request(
            method, path, json=json, params=params, headers=headers
        )
        if response.is_success:
            return response.json()
        problem = _problem(response)
        code = problem.get("code") or f"http_{response.status_code}"
        message = (
            f"{method} {path} answered {response.status_code}: "
            f"{problem.get('detail') or problem.get('title') or response.reason_phrase}"
        )
        if 400 <= response.status_code < 500 and (
            response.status_code not in _RETRYABLE_CLIENT_ERRORS
        ):
            raise ApplicationError(message, problem, type=code, non_retryable=True)
        raise RuntimeError(message)


def _problem(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}
