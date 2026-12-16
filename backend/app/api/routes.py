import asyncio
import time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import SQLAlchemyError

from app import store
from app.api.history import router as history_router
from app.api.review_views import DERIVED_FIELDS
from app.api.schemas import (
    CompactReviewResponse,
    FlowRequest,
    FlowResponse,
    ReviewFlowRequest,
    ReviewSummaryResponse,
)
from app.config import Settings, get_settings
from app.observability import metrics
from app.observability.langfuse import record_feedback
from app.pipeline.orchestrator import run_flow
from app.pipeline.review_orchestrator import run_review_flow

router = APIRouter(prefix="/api/v1")
router.include_router(history_router)

SettingsDep = Annotated[Settings, Depends(get_settings)]


@router.post("/flows/reference-to-prototype", response_model=FlowResponse)
async def reference_to_prototype(
    body: FlowRequest,
    settings: SettingsDep,
) -> FlowResponse:
    t0 = time.perf_counter()
    try:
        result = await run_flow(settings, body)
        metrics.REQUESTS.labels(
            endpoint="reference_to_prototype", status="ok"
        ).inc()
        metrics.PIPELINE_LATENCY.observe(time.perf_counter() - t0)
        return result
    except Exception:
        metrics.REQUESTS.labels(
            endpoint="reference_to_prototype", status="error"
        ).inc()
        raise


@router.post(
    "/flows/review-summary",
    response_model=ReviewSummaryResponse | CompactReviewResponse,
    responses={504: {"description": "Review deadline exceeded"}},
)
async def review_summary(
    body: ReviewFlowRequest,
    settings: SettingsDep,
    compact: bool = False,
) -> CompactReviewResponse:
    t0 = time.perf_counter()
    deadline = asyncio.get_running_loop().time() + settings.review_timeout_sec
    try:
        async with asyncio.timeout_at(deadline):
            result = await run_review_flow(settings, body)
        try:
            # A completed review takes precedence over history. A late commit uses
            # the same run_id as the local copy, so recovery cannot duplicate it.
            async with asyncio.timeout_at(min(deadline, asyncio.get_running_loop().time() + 2)):
                saved = await asyncio.to_thread(store.save_run, body, result)
            result.history_saved = saved == result.run_id
        except (SQLAlchemyError, RuntimeError, OSError, ValueError, TypeError):
            metrics.DB_ERRORS.labels(op="insert").inc()
        metrics.REQUESTS.labels(endpoint="review_summary", status="ok").inc()
        if compact:
            return CompactReviewResponse.model_validate(result.model_dump(exclude=DERIVED_FIELDS))
        return result
    except TimeoutError as exc:
        metrics.REQUESTS.labels(endpoint="review_summary", status="timeout").inc()
        raise HTTPException(status_code=504, detail="review_timeout") from exc
    except ValueError:
        metrics.REQUESTS.labels(endpoint="review_summary", status="client_error").inc()
        raise
    except Exception:
        metrics.REQUESTS.labels(endpoint="review_summary", status="error").inc()
        raise
    finally:
        metrics.PIPELINE_LATENCY.observe(time.perf_counter() - t0)


@router.post("/feedback")
def feedback(body: dict[str, Any], settings: SettingsDep) -> dict[str, bool]:
    trace_id = body.get("trace_id")
    useful = body.get("useful")
    if not isinstance(trace_id, str) or not trace_id.strip() or len(trace_id) > 128:
        raise HTTPException(status_code=400, detail="trace_id is required")
    if not isinstance(useful, bool):
        raise HTTPException(status_code=400, detail="useful is required")
    return {"recorded": record_feedback(settings, trace_id.strip(), useful)}
