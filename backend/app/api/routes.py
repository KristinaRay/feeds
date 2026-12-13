import time
from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.schemas import (
    FlowRequest,
    FlowResponse,
    ReviewFlowRequest,
    ReviewSummaryResponse,
)
from app.config import Settings, get_settings
from app.observability import metrics
from app.pipeline.orchestrator import run_flow
from app.pipeline.review_orchestrator import run_review_flow

router = APIRouter(prefix="/api/v1")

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


@router.post("/flows/review-summary", response_model=ReviewSummaryResponse)
async def review_summary(
    body: ReviewFlowRequest,
    settings: SettingsDep,
) -> ReviewSummaryResponse:
    t0 = time.perf_counter()
    try:
        result = await run_review_flow(settings, body)
        metrics.REQUESTS.labels(endpoint="review_summary", status="ok").inc()
        metrics.PIPELINE_LATENCY.observe(time.perf_counter() - t0)
        return result
    except ValueError:
        metrics.REQUESTS.labels(endpoint="review_summary", status="client_error").inc()
        raise
    except Exception:
        metrics.REQUESTS.labels(endpoint="review_summary", status="error").inc()
        raise
