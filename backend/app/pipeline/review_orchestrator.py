"""Coordinate query resolution, evidence retrieval and independent model calls."""

import asyncio
import logging
import time
from typing import Any

import httpx

from app.api.schemas import (
    Category,
    InputMode,
    ResolvedQuery,
    ReviewFlowRequest,
    ReviewSummaryResponse,
)
from app.clients import nebius
from app.clients import oriane as oriane
from app.clients import tavily as tavily
from app.config import Settings
from app.fallbacks import data as layout_fixtures
from app.observability.judge import evaluate_review, trace_scores
from app.observability.langfuse import (
    pipeline_trace,
    score_trace,
    span,
    trace_id_of,
    trace_url,
    update_trace,
)
from app.observability.log import log_event
from app.pipeline.evidence import answer_question_extractive
from app.pipeline.query_resolver import classification_text, resolve_query
from app.pipeline.review_fetch import Evidence, fetch_evidence
from app.pipeline.review_steps import ReviewStatus
from app.pipeline.summarize import build_summary, evidence_lines, extract_presentation

logger = logging.getLogger(__name__)


async def _resolve(
    settings: Settings,
    client: httpx.AsyncClient,
    req: ReviewFlowRequest,
    trace: Any,
    status: ReviewStatus,
) -> tuple[ResolvedQuery, Category | None]:
    category = req.category
    vision_label: str | None = None
    if req.input_mode == InputMode.image:
        subject = category.value if category else "subject"
        vision_label = await status.model_step(
            trace,
            "nebius.vision",
            nebius.describe_image(
                settings,
                client,
                image_base64=req.image_base64 or "",
                category=subject,
                hint=req.text_hint,
            ),
            category=subject,
        )
    if category is None:
        query = classification_text(req, vision_label=vision_label)
        if query:
            category = await status.model_step(
                trace,
                "nebius.category",
                nebius.classify_category(settings, client, query=query),
                allow_empty=True,
            )
            req = req.model_copy(update={"category": category})
    with span(trace, "query.resolve", input={"vision_label": vision_label}):
        resolved = resolve_query(req, vision_label=vision_label)
        update_trace(
            trace,
            metadata={
                "category": category.value if category else "unlabeled",
                "query_label": resolved.label,
                "general_query": resolved.general_query,
                "video_query": resolved.video_query,
            },
        )
    return resolved, category


async def _synthesize(
    settings: Settings,
    client: httpx.AsyncClient,
    trace: Any,
    status: ReviewStatus,
    *,
    label: str,
    category: str,
    evidence: Evidence,
    snippets: list[str],
    question: str | None,
) -> tuple[dict | None, str | None]:
    if not snippets and not evidence.overview:
        return None, None
    async with asyncio.TaskGroup() as group:
        summary = group.create_task(
            status.model_step(
                trace,
                "nebius.summary",
                nebius.summarize_reviews(
                    settings,
                    client,
                    label=label,
                    category=category,
                    context_snippets=snippets,
                    tavily_answer=evidence.overview,
                ),
                snippets=len(snippets),
            )
        )
        qa = None
        if question:
            qa = group.create_task(
                status.model_step(
                    trace,
                    "nebius.qa",
                    nebius.answer_question(
                        settings,
                        client,
                        question=question,
                        label=label,
                        category=category,
                        context_snippets=snippets or [evidence.overview],
                    ),
                    question=question,
                )
            )
    answer = qa.result() if qa else None
    if question and not answer:
        with span(trace, "summarize.extractive_qa", fallback=True):
            answer = answer_question_extractive(question, evidence.sources, evidence.overview)
    return summary.result(), answer


def _record_review(
    trace: Any, result: ReviewSummaryResponse, status: ReviewStatus, context: str
) -> None:
    summary = result.summary
    update_trace(
        trace,
        output={
            "query_label": result.query_label,
            "vision_label": result.vision_label,
            "image_query_inferred": result.image_query_inferred,
            "sentiment": summary.overall_sentiment,
            "text_source_count": summary.text_source_count,
            "video_source_count": summary.video_source_count,
            "question_answer": result.question_answer,
            "place": result.place.name if result.place else None,
            "degraded_sources": result.degraded_sources,
        },
    )
    rubric = evaluate_review(
        text_count=summary.text_source_count,
        video_count=summary.video_source_count,
        sentiment=summary.overall_sentiment,
        overall_review=summary.overall_review,
        themes=summary.themes,
        pros=summary.pros,
        cons=summary.cons,
        question=result.question,
        answer=result.question_answer,
        context=context,
    )
    for name, value, comment in trace_scores(
        rubric=rubric,
        degraded_sources=result.degraded_sources,
        thrown_steps=status.thrown_steps,
        latency_seconds=result.latency_ms / 1000,
    ):
        score_trace(trace, name=name, value=value, comment=comment)


async def run_review_flow(settings: Settings, req: ReviewFlowRequest) -> ReviewSummaryResponse:
    started = time.perf_counter()
    status = ReviewStatus()
    initial = req.category.value if req.category else "unlabeled"
    mode = req.input_mode.value
    question = (req.question or "").strip() or None
    with pipeline_trace(
        settings,
        "review_summary",
        metadata={"category": initial, "input_mode": mode},
        input={
            "category": initial,
            "input_mode": mode,
            "text": req.text,
            "url": req.url,
            "text_hint": req.text_hint,
            "question": req.question,
        },
        tags=["proofly", initial, f"mode:{mode}"],
        session_id=req.session_id,
        user_id=req.user_id,
    ) as trace:
        async with httpx.AsyncClient() as client:
            resolved, category = await _resolve(settings, client, req, trace, status)
            subject = category.value if category else "subject"
            evidence = await fetch_evidence(settings, client, resolved, category, trace, status)
            snippets = evidence_lines(evidence.sources)
            ai_summary, answer = await _synthesize(
                settings,
                client,
                trace,
                status,
                label=resolved.label,
                category=subject,
                evidence=evidence,
                snippets=snippets,
                question=question,
            )

        degraded = status.degraded_sources
        with span(
            trace, "assemble.summary", sources=len(evidence.sources), degraded_sources=degraded
        ):
            summary = await asyncio.to_thread(
                build_summary,
                label=resolved.label,
                category=subject,
                tavily_general=evidence.general,
                tavily_video=evidence.video,
                sources=evidence.sources,
                ai_summary=ai_summary,
            )
            presentation = extract_presentation(
                label=resolved.label,
                sources=evidence.sources,
                oriane_items=evidence.items,
                tavily_general=evidence.general,
            )
            metadata = None
            if evidence.items:
                metadata = {"source": "oriane", "items": [i.model_dump() for i in evidence.items]}
            trace_id = trace_id_of(trace)
            result = ReviewSummaryResponse(
                category=category,
                query_label=resolved.label,
                image_query_inferred=resolved.image_query_inferred,
                vision_label=resolved.vision_label,
                question=question,
                question_answer=answer,
                summary=summary,
                sources=evidence.sources,
                presentation=presentation,
                place=evidence.place,
                social_reach=evidence.reach,
                reference=layout_fixtures.fixture_reference(f"{subject} reviews"),
                metadata=metadata,
                degraded=bool(degraded),
                degraded_sources=degraded,
                latency_ms=0,
                langfuse_trace_id=trace_id,
                langfuse_trace_url=trace_url(settings, trace_id),
            )
        result.latency_ms = round((time.perf_counter() - started) * 1000, 2)
        context = "\n".join(part for part in (evidence.overview, *snippets) if part)
        _record_review(trace, result, status, context)

    log_event(
        logger,
        "review_pipeline_complete",
        category=subject,
        input_mode=mode,
        degraded=result.degraded,
        degraded_sources=degraded,
        latency_ms=result.latency_ms,
    )
    return result
