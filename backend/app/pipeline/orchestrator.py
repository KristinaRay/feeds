import asyncio
import logging
import time
from typing import cast

import httpx

from app.api.schemas import (
    ContentItem,
    FlowRequest,
    FlowResponse,
    PrototypePayload,
    ReferenceLayout,
)
from app.clients import oriane
from app.config import Settings
from app.fallbacks import data as fixtures
from app.observability import metrics
from app.observability.langfuse import (
    pipeline_trace,
    score_trace,
    set_observation_status,
    span,
    update_trace,
)
from app.observability.log import log_event

logger = logging.getLogger(__name__)


def _assemble(
    req: FlowRequest, reference: ReferenceLayout, items: list[ContentItem]
) -> PrototypePayload:
    hero = items[0] if items else None
    return PrototypePayload(
        topic=req.topic,
        layout=reference,
        items=items,
        hero_title=hero.title if hero else f"Discover {req.topic}",
        hero_subtitle=hero.subtitle if hero and hero.subtitle else reference.title,
    )


async def run_flow(settings: Settings, req: FlowRequest) -> FlowResponse:
    started = time.perf_counter()
    degraded_sources: list[str] = []
    reference = fixtures.fixture_reference(req.topic)
    items: list[ContentItem]
    oriane_threw = False

    with pipeline_trace(
        settings,
        "reference_to_prototype",
        metadata={"topic": req.topic},
        session_id=req.session_id,
        user_id=req.user_id,
    ) as trace:
        async with httpx.AsyncClient() as client:
            with span(trace, "oriane.fetch", limit=req.limit) as oriane_span:
                content_task = oriane.fetch_content(
                    settings, client, topic=req.topic, limit=req.limit
                )
                (content_result,) = await asyncio.gather(
                    content_task, return_exceptions=True
                )
                if isinstance(content_result, BaseException):
                    oriane_threw = True
                    metrics.FALLBACKS.labels(source="oriane").inc()
                    degraded_sources.append("oriane")
                    items = fixtures.fixture_items(req.topic, req.limit)
                    set_observation_status(
                        oriane_span,
                        execution="error",
                        degradation="fallback",
                        message="oriane",
                    )
                elif not content_result:
                    metrics.FALLBACKS.labels(source="oriane").inc()
                    degraded_sources.append("oriane")
                    items = fixtures.fixture_items(req.topic, req.limit)
                    set_observation_status(
                        oriane_span, execution="ok", degradation="fallback"
                    )
                else:
                    items = cast(list[ContentItem], content_result)
                    set_observation_status(oriane_span, execution="ok", degradation="live")

        with span(trace, "assemble"):
            prototype = _assemble(req, reference, items)

        update_trace(
            trace,
            output={
                "topic": req.topic,
                "degraded": bool(degraded_sources),
                "degraded_sources": degraded_sources,
                "item_count": len(items),
            },
        )
        score_trace(
            trace,
            name="execution_status",
            value=0.0 if oriane_threw else 1.0,
            comment="oriane.fetch" if oriane_threw else None,
        )
        score_trace(
            trace,
            name="degradation_status",
            value=1.0 if degraded_sources else 0.0,
            comment=",".join(degraded_sources) or None,
        )
        score_trace(
            trace,
            name="pipeline_success",
            value=1.0 if items else 0.0,
        )

    latency_ms = (time.perf_counter() - started) * 1000
    log_event(
        logger,
        "pipeline_complete",
        topic=req.topic,
        degraded=bool(degraded_sources),
        degraded_sources=degraded_sources,
        latency_ms=round(latency_ms, 2),
    )

    return FlowResponse(
        prototype=prototype,
        reference=reference,
        degraded=bool(degraded_sources),
        degraded_sources=degraded_sources,
        latency_ms=round(latency_ms, 2),
    )
