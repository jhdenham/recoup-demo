"""`POST /v1/internal/llm-calls`: the worker records each model call for cost and latency
reporting. One row per call in `llm_calls`, queried with SQL; no read API yet.

Not audited: it records telemetry about the worker, not a change to case data.
"""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from recoup_shared import api_models

from .. import idempotency
from ..auth import CurrentUser, authorize
from ..db import TENANT_ID, SessionDep
from ..ids import new_id
from ..models import Case, LlmCall
from ..problems import ProblemError

router = APIRouter(dependencies=[Depends(authorize)])


@router.post("/v1/internal/llm-calls")
def record_llm_call(
    body: api_models.LlmCallInput, request: Request, user: CurrentUser, session: SessionDep
) -> JSONResponse:
    dumped = body.model_dump(mode="json")
    claim = idempotency.begin(
        session,
        client_id=user.id,
        key=idempotency.key_from_header(request),
        method="POST",
        path=request.url.path,
        fingerprint=idempotency.request_fingerprint("POST", request.url.path, dumped),
    )
    if isinstance(claim, JSONResponse):
        return claim

    case_id = body.case_id.root if body.case_id is not None else None
    if case_id is not None:
        case = session.get(Case, case_id)
        if case is None or case.tenant_id != TENANT_ID:
            raise ProblemError(404, title="Case not found")
    row = LlmCall(
        id=new_id("llm", body.started_at),
        tenant_id=TENANT_ID,
        purpose=body.purpose,
        provider=body.provider,
        model=body.model,
        case_id=case_id,
        subject_ref=body.subject_ref,
        outcome=body.outcome.value,
        error=body.error,
        started_at=body.started_at,
        latency_ms=body.latency_ms,
        input_tokens=body.input_tokens,
        output_tokens=body.output_tokens,
        provider_request_id=body.provider_request_id,
        input_price_micros_per_mtok=body.input_price_micros_per_mtok,
        output_price_micros_per_mtok=body.output_price_micros_per_mtok,
        cost_micros=body.cost_micros,
        currency=body.currency,
    )
    session.add(row)
    session.flush()
    session.refresh(row)
    out = api_models.LlmCall.model_validate(
        {**dumped, "case_id": case_id, "id": row.id, "created_at": row.created_at}
    ).model_dump(mode="json")
    idempotency.finish(session, claim, 201, out)
    session.commit()
    return JSONResponse(out, status_code=201)
