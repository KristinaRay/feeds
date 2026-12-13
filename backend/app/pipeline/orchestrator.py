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
from app.observability.langfuse import pipeline_trace, span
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

    with pipeline_trace(
        settings,
        "reference_to_prototype",
        metadata={"topic": req.topic},
        session_id=req.session_id,
        user_id=req.user_id,
    ) as trace:
        async with httpx.AsyncClient() as client:
            with span(trace, "oriane.fetch", limit=req.limit):
                content_task = oriane.fetch_content(
                    settings, client, topic=req.topic, limit=req.limit
                )
                (content_result,) = await asyncio.gather(
                    content_task, return_exceptions=True
                )

        if isinstance(content_result, BaseException):
            metrics.FALLBACKS.labels(source="oriane").inc()
            degraded_sources.append("oriane")
            items = fixtures.fixture_items(req.topic, req.limit)
        else:
            items = cast(list[ContentItem], content_result)
            if not items:
                metrics.FALLBACKS.labels(source="oriane").inc()
                degraded_sources.append("oriane")
                items = fixtures.fixture_items(req.topic, req.limit)

        with span(trace, "assemble"):
            prototype = _assemble(req, reference, items)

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
