"""Parallel provider reads and normalization into one ranked source collection."""

import asyncio
from collections.abc import Awaitable
from dataclasses import dataclass
from typing import Any, TypeVar

import httpx

from app.api.schemas import (
    Category,
    ContentItem,
    PlaceInfo,
    ResolvedQuery,
    ReviewSource,
    SocialReach,
)
from app.clients import gmaps, oriane, tavily
from app.config import Settings
from app.observability.langfuse import span
from app.pipeline.evidence import rank_sources
from app.pipeline.review_steps import ReviewStatus, StepOutcome
from app.pipeline.summarize import (
    attach_tiktok_thumbnails,
    parse_oriane_video_results,
    parse_social_reach,
    parse_tavily_results,
)

T = TypeVar("T")


@dataclass
class Evidence:
    general: dict | None
    video: dict | None
    sources: list[ReviewSource]
    items: list[ContentItem]
    place: PlaceInfo | None
    reach: SocialReach | None

    @property
    def overview(self) -> str:
        return str((self.general or {}).get("answer") or "").strip()


async def _attempt(call: Awaitable[T]) -> T | None:
    """A failed branch is distinct from a successful search with zero hits."""
    try:
        return await call
    except (RuntimeError, httpx.HTTPError, LookupError, ValueError, TypeError, OSError):
        return None


def _rank(
    label: str, general: dict | None, video: dict | None, social: dict | None, limit: int
) -> list[ReviewSource]:
    hits = [
        *parse_tavily_results(general or {}, tag="gen"),
        *parse_tavily_results(video or {}, tag="vid"),
        *parse_oriane_video_results(social or {}, limit=limit),
    ]
    unique: dict[str, ReviewSource] = {}
    for hit in hits:
        unique.setdefault(hit.url or hit.id, hit)
    return rank_sources(list(unique.values()), label=label)


async def fetch_evidence(
    settings: Settings,
    client: httpx.AsyncClient,
    resolved: ResolvedQuery,
    category: Category | None,
    trace: Any,
    status: ReviewStatus,
) -> Evidence:
    label = resolved.label
    is_place = category in gmaps.PLACE_CATEGORIES
    with span(trace, "parallel.fetch", as_type="chain", label=label) as observation:
        async with asyncio.TaskGroup() as group:
            web_task = group.create_task(
                _attempt(
                    tavily.search(
                        settings,
                        client,
                        query=resolved.general_query,
                        max_results=settings.tavily_max_general_results,
                        topic="news" if category == Category.news else None,
                    )
                )
            )
            video_task = group.create_task(
                _attempt(
                    tavily.search(
                        settings,
                        client,
                        query=resolved.video_query,
                        max_results=settings.tavily_max_video_results,
                    )
                )
            )
            items_task = group.create_task(
                _attempt(
                    oriane.fetch_content(
                        settings,
                        client,
                        topic=label,
                        limit=3,
                    )
                )
            )
            social_task = group.create_task(
                _attempt(
                    oriane.search_videos(
                        settings,
                        client,
                        topic=label,
                        limit=settings.oriane_max_video_results,
                        projection=settings.oriane_video_projection,
                    )
                )
            )
            place_task = (
                group.create_task(_attempt(gmaps.fetch_place(settings, client, query=label)))
                if is_place and settings.google_maps_api_key
                else None
            )

        general, video = web_task.result(), video_task.result()
        items, social = items_task.result(), social_task.result()
        place = place_task.result() if place_task else None
        errors: list[str] = []
        fallback: list[str] = []
        if general is None or video is None:
            errors.append("tavily")
            if general is None and video is None:
                fallback.append("tavily")
            else:
                fallback.append("tavily_general" if general is None else "tavily_video")
        projection_fallback = social is not None and social.get("_projection_fallback") is True
        if social is None or (items is None and settings.oriane_api_key) or projection_fallback:
            errors.append("oriane")
            if social is None:
                fallback.append("oriane_videos" if items else "oriane")
            elif items is None:
                fallback.append("oriane_metadata")
            if projection_fallback:
                fallback.append("oriane_projection")
        if is_place and place is None:
            if place_task:
                errors.append("gmaps")
                fallback.append("gmaps")
            place = gmaps.place_link_fallback(label)
        status.record(observation, StepOutcome("parallel.fetch", tuple(errors), tuple(fallback)))

    sources = await asyncio.to_thread(
        _rank, label, general, video, social, settings.oriane_max_video_results
    )
    reach = parse_social_reach(social, sources=sources) if social else None
    with span(trace, "tiktok.thumbnails", as_type="tool"):
        await attach_tiktok_thumbnails(client, sources, timeout=settings.request_timeout_sec)
    return Evidence(general, video, sources, items or [], place, reach)
