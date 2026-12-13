import asyncio
import logging
import time
from collections.abc import Coroutine
from typing import Any

import httpx

from app.api.schemas import (
    Category,
    CombinedResultRow,
    ContentItem,
    InputMode,
    PlaceInfo,
    ReviewFlowRequest,
    ReviewSource,
    ReviewSummaryResponse,
    SocialReach,
)
from app.clients import gmaps, nebius, oriane, tavily
from app.config import Settings
from app.fallbacks import data as layout_fixtures
from app.observability import metrics
from app.observability.langfuse import (
    pipeline_trace,
    score_trace,
    span,
    trace_id_of,
    update_trace,
)
from app.observability.log import log_event
from app.pipeline.query_resolver import classification_text, resolve_query
from app.pipeline.summarize import (
    answer_question_extractive,
    apply_ai_summary,
    attach_tiktok_thumbnails,
    build_combined_results,
    build_summary,
    evidence_lines,
    extract_presentation,
    filter_video_sources,
    parse_oriane_video_results,
    parse_social_reach,
    parse_tavily_results,
    rank_sources,
)

logger = logging.getLogger(__name__)


def _dedupe_sources(items: list[ReviewSource]) -> list[ReviewSource]:
    seen: set[str] = set()
    out: list[ReviewSource] = []
    for item in items:
        key = item.url or item.id
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


async def run_review_flow(settings: Settings, req: ReviewFlowRequest) -> ReviewSummaryResponse:
    started = time.perf_counter()
    degraded_sources: list[str] = []

    tavily_general: dict | None = None
    tavily_video: dict | None = None
    sources: list[ReviewSource] = []
    metadata: dict | None = None
    place: PlaceInfo | None = None
    question_answer: str | None = None
    oriane_items: list[ContentItem] = []
    combined_results: list[CombinedResultRow] = []
    social_reach: SocialReach | None = None
    oriane_video_payload: dict[str, Any] | None = None
    langfuse_trace_id: str | None = None

    supplied_category = req.category
    category_name = supplied_category.value if supplied_category is not None else "unlabeled"
    with pipeline_trace(
        settings,
        "review_summary",
        metadata={
            "category": category_name,
            "input_mode": req.input_mode.value,
        },
        input={
            "category": category_name,
            "input_mode": req.input_mode.value,
            "text": req.text,
            "url": req.url,
            "text_hint": req.text_hint,
            "question": req.question,
        },
        tags=["proofly", category_name, f"mode:{req.input_mode.value}"],
        session_id=req.session_id,
        user_id=req.user_id,
    ) as trace:
        langfuse_trace_id = trace_id_of(trace)
        vision_label: str | None = None
        async with httpx.AsyncClient() as client:
            if req.input_mode == InputMode.image:
                vision_category = (
                    supplied_category.value if supplied_category is not None else "subject"
                )
                with span(trace, "nebius.vision", as_type="chain", category=vision_category):
                    try:
                        vision_label = await nebius.describe_image(
                            settings,
                            client,
                            image_base64=req.image_base64 or "",
                            category=vision_category,
                            hint=req.text_hint,
                        )
                    except (RuntimeError, httpx.HTTPError, KeyError, ValueError):
                        metrics.FALLBACKS.labels(source="nebius").inc()
                        degraded_sources.append("nebius")

            if supplied_category is None:
                query_for_category = classification_text(req, vision_label=vision_label)
                inferred: Category | None = None
                if query_for_category:
                    with span(trace, "nebius.category", as_type="chain"):
                        try:
                            inferred = await nebius.classify_category(
                                settings,
                                client,
                                query=query_for_category,
                            )
                        except (RuntimeError, httpx.HTTPError, KeyError, ValueError):
                            if settings.nebius_api_key:
                                metrics.FALLBACKS.labels(source="nebius").inc()
                                if "nebius" not in degraded_sources:
                                    degraded_sources.append("nebius")
                            inferred = None
                req = req.model_copy(update={"category": inferred})

            if req.category is not None:
                category_name = req.category.value
                update_trace(trace, metadata={"category": category_name})
            else:
                category_name = "subject"
                update_trace(trace, metadata={"category": "unlabeled"})

            with span(
                trace,
                "query.resolve",
                input={"vision_label": vision_label},
            ):
                resolved = resolve_query(req, vision_label=vision_label)
                update_trace(
                    trace,
                    metadata={
                        "query_label": resolved.label,
                        "general_query": resolved.general_query,
                        "video_query": resolved.video_query,
                    },
                )

            with span(trace, "parallel.fetch", as_type="chain", label=resolved.label):
                search_topic = "news" if req.category == Category.news else None
                general_task = tavily.search(
                    settings,
                    client,
                    query=resolved.general_query,
                    max_results=settings.tavily_max_general_results,
                    topic=search_topic,
                )
                video_task = tavily.search(
                    settings,
                    client,
                    query=resolved.video_query,
                    max_results=settings.tavily_max_video_results,
                )
                enrich_task = oriane.fetch_content(
                    settings,
                    client,
                    topic=resolved.label,
                    limit=3,
                )
                oriane_video_task = oriane.search_videos(
                    settings,
                    client,
                    topic=resolved.label,
                    limit=settings.oriane_max_video_results,
                    projection=settings.oriane_video_projection,
                )
                place_task = (
                    gmaps.fetch_place(settings, client, query=resolved.label)
                    if req.category is not None and req.category in gmaps.PLACE_CATEGORIES
                    else None
                )
                tasks: list[Coroutine[Any, Any, Any]] = [
                    general_task,
                    video_task,
                    enrich_task,
                    oriane_video_task,
                ]
                if place_task is not None:
                    tasks.append(place_task)
                results = await asyncio.gather(*tasks, return_exceptions=True)

            g_res, v_res, enrich_res, oriane_vid_res = results[:4]
            place_res = results[4] if place_task is not None else None
            reference = layout_fixtures.fixture_reference(f"{category_name} reviews")

            if not isinstance(g_res, BaseException):
                tavily_general = g_res
                sources.extend(parse_tavily_results(g_res, tag="gen"))
            if not isinstance(v_res, BaseException):
                tavily_video = v_res
                sources.extend(parse_tavily_results(v_res, tag="vid"))

            if isinstance(g_res, BaseException) and isinstance(v_res, BaseException):
                metrics.FALLBACKS.labels(source="tavily").inc()
                degraded_sources.append("tavily")

            metadata_failed = isinstance(enrich_res, BaseException)
            if not isinstance(enrich_res, BaseException) and enrich_res:
                oriane_items = list(enrich_res)
                metadata = {
                    "items": [item.model_dump() for item in oriane_items],
                    "source": "oriane",
                }

            videos_failed = isinstance(oriane_vid_res, BaseException)
            if not isinstance(oriane_vid_res, BaseException) and oriane_vid_res:
                oriane_video_payload = oriane_vid_res
                sources.extend(
                    parse_oriane_video_results(
                        oriane_vid_res,
                        limit=settings.oriane_max_video_results,
                    )
                )

            if videos_failed:
                metrics.FALLBACKS.labels(source="oriane_videos").inc()
                if oriane_items:
                    degraded_sources.append("oriane_videos")
                else:
                    metrics.FALLBACKS.labels(source="oriane").inc()
                    degraded_sources.append("oriane")

            if (
                metadata_failed
                and settings.oriane_api_key
                and settings.oriane_api_base_url
                and "oriane_metadata" not in degraded_sources
            ):
                metrics.FALLBACKS.labels(source="oriane").inc()
                degraded_sources.append("oriane_metadata")

            if place_res is not None:
                if isinstance(place_res, BaseException):
                    if settings.google_maps_api_key:
                        metrics.FALLBACKS.labels(source="gmaps").inc()
                        degraded_sources.append("gmaps")
                    place = gmaps.place_link_fallback(resolved.label)
                else:
                    place = place_res

            sources = rank_sources(_dedupe_sources(sources), label=resolved.label)
            if oriane_video_payload is not None:
                social_reach = parse_social_reach(oriane_video_payload, sources=sources)
            with span(trace, "tiktok.thumbnails", as_type="tool"):
                await attach_tiktok_thumbnails(
                    client,
                    sources,
                    timeout=settings.request_timeout_sec,
                )

            question = (req.question or "").strip() or None
            snippet_texts = evidence_lines(sources)
            tavily_answer = str((tavily_general or {}).get("answer") or "")

            if question:
                with span(trace, "nebius.qa", as_type="chain", question=question):
                    try:
                        question_answer = await nebius.answer_question(
                            settings,
                            client,
                            question=question,
                            label=resolved.label,
                            category=category_name,
                            context_snippets=snippet_texts,
                        )
                    except (RuntimeError, httpx.HTTPError, KeyError, ValueError):
                        with span(trace, "summarize.extractive_qa", as_type="span", fallback=True):
                            question_answer = answer_question_extractive(
                                question,
                                sources,
                                tavily_answer=tavily_answer,
                            )

            with span(
                trace,
                "assemble.summary",
                sources=len(sources),
                degraded_sources=degraded_sources,
            ):
                summary = build_summary(
                    label=resolved.label,
                    category=category_name,
                    tavily_general=tavily_general,
                    tavily_video=tavily_video,
                    sources=sources,
                )
                presentation = extract_presentation(
                    label=resolved.label,
                    sources=sources,
                    oriane_items=oriane_items or None,
                    tavily_general=tavily_general,
                )

            with span(trace, "nebius.summary", as_type="chain", snippets=len(snippet_texts)):
                try:
                    ai_summary = await nebius.summarize_reviews(
                        settings,
                        client,
                        label=resolved.label,
                        category=category_name,
                        context_snippets=snippet_texts,
                        tavily_answer=tavily_answer,
                    )
                    if ai_summary:
                        summary = apply_ai_summary(summary, ai_summary)
                except RuntimeError:
                    pass
                except (httpx.HTTPError, KeyError, ValueError):
                    if settings.nebius_api_key:
                        metrics.FALLBACKS.labels(source="nebius").inc()
                        if "nebius" not in degraded_sources:
                            degraded_sources.append("nebius")

        update_trace(
            trace,
            output={
                "query_label": resolved.label,
                "vision_label": resolved.vision_label,
                "image_query_inferred": resolved.image_query_inferred,
                "sentiment": summary.overall_sentiment,
                "text_source_count": summary.text_source_count,
                "video_source_count": summary.video_source_count,
                "question_answer": question_answer,
                "place": place.name if place else None,
                "degraded_sources": degraded_sources,
            },
        )
        score_trace(
            trace,
            name="pipeline_success",
            value=0.0 if degraded_sources else 1.0,
            comment=",".join(degraded_sources) if degraded_sources else None,
        )

    video_results = filter_video_sources(sources)
    combined_results = build_combined_results(sources, oriane_items or None)
    links = [s for s in sources if s.url]
    latency_ms = (time.perf_counter() - started) * 1000
    log_event(
        logger,
        "review_pipeline_complete",
        category=category_name,
        input_mode=req.input_mode.value,
        degraded=bool(degraded_sources),
        degraded_sources=degraded_sources,
        latency_ms=round(latency_ms, 2),
    )

    return ReviewSummaryResponse(
        category=req.category,
        query_label=resolved.label,
        image_query_inferred=resolved.image_query_inferred,
        vision_label=resolved.vision_label,
        question=question,
        question_answer=question_answer,
        summary=summary,
        sources=sources,
        video_results=video_results,
        combined_results=combined_results,
        links=links,
        presentation=presentation,
        place=place,
        social_reach=social_reach,
        reference=reference,
        metadata=metadata,
        degraded=bool(degraded_sources),
        degraded_sources=degraded_sources,
        latency_ms=round(latency_ms, 2),
        langfuse_trace_id=langfuse_trace_id,
    )
