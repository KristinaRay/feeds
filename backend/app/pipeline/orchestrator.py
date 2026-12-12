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
from app.clients import mobbin, oriane
from app.config import Settings
from app.fallbacks import data as fixtures
from app.observability import metrics
from app.observability.langfuse import pipeline_trace, span
from app.observability.log import log_event

logger = logging.getLogger(__name__)


def _assemble(req: FlowRequest, reference, items) -> PrototypePayload:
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
    reference: ReferenceLayout
    items: list[ContentItem]

    with pipeline_trace(settings, "reference_to_prototype", metadata={"topic": req.topic}) as trace:
        async with httpx.AsyncClient() as client:
            with span(trace, "mobbin.fetch", screen_id=req.mobbin_screen_id):
                ref_task = mobbin.fetch_reference(
                    settings, client, topic=req.topic, screen_id=req.mobbin_screen_id
                )
            with span(trace, "oriane.fetch", limit=req.limit):
                content_task = oriane.fetch_content(
                    settings, client, topic=req.topic, limit=req.limit
                )

            ref_result, content_result = await asyncio.gather(
                ref_task, content_task, return_exceptions=True
            )

        if isinstance(ref_result, BaseException):
            metrics.FALLBACKS.labels(source="mobbin").inc()
            degraded_sources.append("mobbin")
            reference = fixtures.fixture_reference(req.topic, req.mobbin_screen_id)
        else:
            reference = cast(ReferenceLayout, ref_result)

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