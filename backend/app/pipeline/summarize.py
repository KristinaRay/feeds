import asyncio
import json
import logging
import math
import re
from typing import Any

import httpx

from app.api.review_views import build_combined_results as build_combined_results
from app.api.schemas import (
    ContentItem,
    EntityPresentation,
    ReviewSource,
    ReviewSummary,
    SocialReach,
)
from app.clients.oriane import content_permalink
from app.clients.tavily import classify_url
from app.pipeline.evidence import answer_question_extractive as answer_question_extractive
from app.pipeline.evidence import rank_sources as rank_sources
from app.pipeline.review_signals import (
    overall_sentiment,
    review_keywords,
    review_quotes,
    score_text,
    video_score,
)

_PRICE_RE = re.compile(r"(?:from\s+)?\$[\d,]+(?:\.\d{2})?(?:\s*/\s*\w+)?", re.I)
_CONDITION_HINTS = ("cancellation", "refund", "terms", "fee", "deposit", "policy", "minimum")
logger = logging.getLogger(__name__)
_TIKTOK_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


def extract_presentation(
    *,
    label: str,
    sources: list[ReviewSource],
    oriane_items: list[ContentItem] | None,
    tavily_general: dict | None,
) -> EntityPresentation:
    image_url: str | None = None
    video_urls: list[str] = []
    pricing: str | None = None
    conditions: str | None = None

    if oriane_items:
        first = oriane_items[0]
        image_url = first.image_url
        subtitle = first.subtitle
        if subtitle:
            price_match = _PRICE_RE.search(str(subtitle))
            if price_match:
                pricing = price_match.group(0)

    if not image_url:
        for src in sources:
            if src.image_url:
                image_url = src.image_url
                break
            if src.thumbnail_url:
                image_url = src.thumbnail_url
                break
    if not image_url and tavily_general:
        image_url = best_content_image(tavily_general.get("images"))

    seen_videos: set[str] = set()
    for src in sources:
        if src.kind == "video" and src.url and src.url not in seen_videos:
            seen_videos.add(src.url)
            video_urls.append(src.url)
        blob = f"{src.title} {src.snippet or ''}"
        if not pricing:
            match = _PRICE_RE.search(blob)
            if match:
                pricing = match.group(0)
        if not conditions:
            low = blob.lower()
            if any(h in low for h in _CONDITION_HINTS):
                conditions = (src.snippet or src.title)[:220]

    if tavily_general:
        answer = str(tavily_general.get("answer") or "")
        if not pricing:
            match = _PRICE_RE.search(answer)
            if match:
                pricing = match.group(0)
        if not conditions and any(h in answer.lower() for h in _CONDITION_HINTS):
            conditions = answer[:220]

    return EntityPresentation(
        image_url=image_url,
        video_url=video_urls[0] if video_urls else None,
        video_urls=video_urls,
        pricing=pricing,
        conditions=conditions,
    )


def filter_video_sources(sources: list[ReviewSource]) -> list[ReviewSource]:
    return [s for s in sources if s.kind == "video"]


_TIKTOK_COVER_RE = re.compile(r'"cover"\s*:\s*"(https:[^"]+)"')


def tiktok_cover_from_html(html: str) -> str | None:
    match = _TIKTOK_COVER_RE.search(html or "")
    if not match:
        return None
    raw = match.group(1)
    try:
        decoded = json.loads(f'"{raw}"')
    except json.JSONDecodeError:
        decoded = raw.replace("\\u002F", "/").replace("\\/", "/")
    return _http_thumbnail_url(decoded)


def _http_thumbnail_url(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    url = value.strip()
    if url.startswith("https://") or url.startswith("http://"):
        return url
    return None


_ICON_MARKERS = (".svg", ".ico", "favicon", "/logo", "sprite", "pixel")


def best_content_image(images: object) -> str | None:
    """Pick a content image and skip icons, favicons, and non-http URLs."""
    if not isinstance(images, list):
        return None
    ranked: list[tuple[float, str]] = []
    for item in images:
        raw_url = item.get("url") if isinstance(item, dict) else item
        url = _http_thumbnail_url(raw_url)
        if not url:
            continue
        lowered = url.lower()
        if any(marker in lowered for marker in _ICON_MARKERS):
            continue
        score = 0.0
        if isinstance(item, dict):
            try:
                score = float(item.get("score") or 0)
            except (TypeError, ValueError):
                score = 0.0
        ranked.append((score, url))
    if not ranked:
        return None
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    return ranked[0][1]


def _as_int(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return int(value)
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None


def _as_float(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float, str)):
        try:
            number = float(value)
            return number if math.isfinite(number) else None
        except (ValueError, OverflowError):
            return None
    return None


def _as_bool(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    return None


def _clean_hashtags(value: object) -> list[str]:
    raw_items: list[object]
    if isinstance(value, list):
        raw_items = value
    elif isinstance(value, str) and value.strip():
        raw_items = [value]
    else:
        raw_items = []
    tags: list[str] = []
    for item in raw_items:
        tag = str(item).strip().lstrip("#")
        if tag and tag not in tags:
            tags.append(tag)
    return tags[:8]


def _popular_comments(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    ranked: list[tuple[int, str]] = []
    for row in value:
        if not isinstance(row, dict):
            continue
        text = str(row.get("content") or "").strip()
        if len(text) < 12 or re.fullmatch(r"(?:@[\w.]+\s*)+", text):
            continue
        likes = _as_int(row.get("likesCount")) or 0
        ranked.append((likes, text[:180]))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [text for _, text in ranked[:2]]


def _comment_sentiment(row: dict[str, Any]) -> float | None:
    polarity = _as_float(row.get("commentsGlobalSentimentPolarity"))
    if polarity is None:
        return None
    confidence = _as_float(row.get("commentsGlobalSentimentPolarityConfidence"))
    if confidence is not None and confidence < 0.4:
        return None
    return polarity


def _media_fields(row: dict[str, Any]) -> tuple[float | None, str | None]:
    media = row.get("media")
    first = media[0] if isinstance(media, list) and media and isinstance(media[0], dict) else {}
    duration = _as_float(first.get("duration"))
    transcript = str(first.get("transcript") or "").strip()
    return duration, (transcript[:280] or None)


def source_evidence(src: ReviewSource) -> str:
    """Compact evidence line for summary and question answering."""
    parts = [src.title]
    if src.snippet:
        parts.append(src.snippet)
    if src.published_at:
        parts.append(f"published {src.published_at}")
    if src.views_count is not None:
        parts.append(f"{src.views_count:,} views")
    if src.likes_count is not None:
        parts.append(f"{src.likes_count:,} likes")
    if src.comment_sentiment is not None:
        parts.append(f"comment sentiment {src.comment_sentiment:.2f}")
    if src.transcript_excerpt:
        parts.append(f"transcript: {src.transcript_excerpt}")
    for comment in src.popular_comments[:2]:
        parts.append(f"comment: {comment}")
    return " | ".join(parts)[:900]


def evidence_lines(sources: list[ReviewSource], *, per_kind: int = 8) -> list[str]:
    """Keep both written reviews and social clips in the model context."""
    lines: list[str] = []
    for kind in ("text", "video"):
        picked = [src for src in sources if src.kind == kind][:per_kind]
        lines.extend(source_evidence(src) for src in picked)
    if lines:
        return lines
    return [source_evidence(src) for src in sources[: per_kind * 2]]


def parse_social_reach(
    payload: dict[str, Any],
    *,
    sources: list[ReviewSource],
) -> SocialReach | None:
    raw_data = payload.get("data")
    block: dict[str, Any] = raw_data if isinstance(raw_data, dict) else payload
    aggregations = block.get("aggregations")
    aggs: dict[str, Any] = aggregations if isinstance(aggregations, dict) else {}
    videos = [src for src in sources if src.provider == "oriane" and src.kind == "video"]
    if not aggs and not videos:
        return None
    platforms: list[str] = []
    for src in videos:
        if src.platform and src.platform not in platforms:
            platforms.append(src.platform)
    return SocialReach(
        video_count=len(videos),
        total_views=_as_int(aggs.get("totalViewsCount")),
        average_views=_as_float(aggs.get("averageViewsCount")),
        total_likes=_as_int(aggs.get("totalLikesCount")),
        total_interactions=_as_int(aggs.get("totalInteractionsCount")),
        average_engagement=_as_float(aggs.get("averageEngagementRatePerViews")),
        platforms=platforms,
    )


async def attach_tiktok_thumbnails(
    client: httpx.AsyncClient,
    sources: list[ReviewSource],
    *,
    timeout: float = 8.0,
) -> None:
    targets = [
        src
        for src in sources
        if src.kind == "video"
        and not src.thumbnail_url
        and src.url
        and "tiktok.com" in src.url.lower()
    ]
    if not targets:
        return

    async def fill(src: ReviewSource) -> None:
        try:
            resp = await client.get(
                src.url or "",
                headers={"User-Agent": _TIKTOK_UA, "Accept": "text/html"},
                timeout=timeout,
                follow_redirects=True,
            )
            resp.raise_for_status()
            src.thumbnail_url = tiktok_cover_from_html(resp.text)
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning(
                "tiktok_thumbnail_failed",
                extra={"extra_fields": {"error": str(exc), "url": (src.url or "")[:120]}},
            )

    await asyncio.gather(*(fill(src) for src in targets))


def parse_oriane_video_results(
    payload: dict[str, Any],
    *,
    limit: int,
) -> list[ReviewSource]:
    raw_data = payload.get("data")
    data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else payload
    results_raw = data.get("results")
    rows: list[Any] = results_raw if isinstance(results_raw, list) else []
    out: list[ReviewSource] = []
    for idx, row in enumerate(rows[:limit]):
        if not isinstance(row, dict):
            continue
        content_id = str(row.get("id") or f"row-{idx}")
        platform = str(row.get("platform") or "social")
        handle = str(row.get("profileHandle") or "")
        display = str(row.get("profileDisplayName") or handle or platform)
        title_field = row.get("title")
        title = str(title_field).strip() if title_field else f"{display} ({platform})"
        caption = (row.get("caption") or "")[:400] or None
        platform_id = str(row.get("platformId") or "")
        url = content_permalink(platform, platform_id, handle=handle)
        duration_sec, transcript_excerpt = _media_fields(row)
        comment_sentiment = _comment_sentiment(row)
        comments = _popular_comments(row.get("popularComments"))
        score = video_score(
            caption or (title if title_field else None),
            transcript_excerpt,
            comments,
            comment_sentiment,
        )
        thumbnail_url = _http_thumbnail_url(
            row.get("thumbnailMediaUrl") or row.get("thumbnail_url")
        )
        out.append(
            ReviewSource(
                id=f"oriane-{content_id}",
                kind="video",
                title=title,
                url=url,
                snippet=caption,
                sentiment_score=score,
                provider="oriane",
                thumbnail_url=thumbnail_url,
                published_at=str(row.get("publishedAt") or "").strip() or None,
                platform=platform,
                platform_type=str(row.get("platformType") or "").strip() or None,
                author_name=str(row.get("profileDisplayName") or "").strip() or None,
                author_handle=handle.lstrip("@") or None,
                author_avatar_url=_http_thumbnail_url(row.get("profilePictureUrl")),
                author_verified=_as_bool(row.get("profileVerified")),
                author_followers=_as_int(row.get("profileFollowersCount")),
                views_count=_as_int(row.get("viewsCount")),
                likes_count=_as_int(row.get("likesCount")),
                comments_count=_as_int(row.get("commentsCount")),
                shares_count=_as_int(row.get("sharesCount")),
                interactions_count=_as_int(row.get("interactionsCount")),
                duration_sec=duration_sec,
                hashtags=_clean_hashtags(row.get("hashtags")),
                engagement_rate=_as_float(row.get("engagementRatePerViews")),
                comment_sentiment=comment_sentiment,
                transcript_excerpt=transcript_excerpt,
                popular_comments=comments,
                language=str(row.get("captionLanguage") or "").strip() or None,
            )
        )
    return out


def build_summary(
    *,
    label: str,
    category: str,
    tavily_general: dict | None,
    tavily_video: dict | None,
    sources: list[ReviewSource],
    ai_summary: dict[str, Any] | None = None,
) -> ReviewSummary:
    answer = ""
    if tavily_general:
        answer = str(tavily_general.get("answer") or "")
    if not sources and not answer.strip():
        text = f"No review sources were found for {label}."
        return ReviewSummary(
            overall_review=text,
            headline=text,
            overall_sentiment="neutral",
            themes=[],
            pros=[],
            cons=[],
            top_positive=[],
            top_negative=[],
            text_source_count=0,
            video_source_count=0,
        )
    text_count = sum(1 for s in sources if s.kind == "text")
    video_count = sum(1 for s in sources if s.kind == "video")
    headline = answer.strip() or f"Feedback summary for {label} ({category})"
    top_positive, top_negative = review_quotes(sources)
    themes = [] if ai_summary and "themes" in ai_summary else review_keywords(sources, answer)

    base = ReviewSummary(
        overall_review=headline[:600],
        headline=headline[:500],
        overall_sentiment=overall_sentiment(sources, answer),
        themes=themes,
        pros=[],
        cons=[],
        top_positive=top_positive,
        top_negative=top_negative,
        text_source_count=text_count,
        video_source_count=video_count,
    )
    return apply_ai_summary(base, ai_summary) if ai_summary else base


def parse_tavily_results(data: dict, *, tag: str) -> list[ReviewSource]:
    out: list[ReviewSource] = []
    for idx, row in enumerate(data.get("results") or []):
        if not isinstance(row, dict):
            continue
        url = str(row.get("url") or "")
        snippet = (row.get("content") or row.get("snippet") or "")[:400] or None
        title = str(row.get("title") or "Source")
        score = score_text(snippet or title)
        published = row.get("published_date")
        out.append(
            ReviewSource(
                id=f"{tag}-{idx}",
                kind=classify_url(url),
                title=title,
                url=url or None,
                snippet=snippet,
                sentiment_score=score,
                published_at=str(published).strip() if published else None,
                relevance_score=_as_float(row.get("score")),
                favicon_url=_http_thumbnail_url(row.get("favicon")),
                image_url=best_content_image(row.get("images")),
            )
        )
    return out


def apply_ai_summary(base: ReviewSummary, ai: dict[str, Any]) -> ReviewSummary:
    """Merge Nebius synthesis into extractive summary (keeps quotes & counts)."""
    headline = str(ai.get("overall_review") or base.headline)[:500]
    return base.model_copy(
        update={
            "overall_review": str(ai["overall_review"]),
            "headline": headline,
            "overall_sentiment": str(ai.get("overall_sentiment") or base.overall_sentiment),
            "themes": ai.get("themes", base.themes),
            "pros": ai.get("pros", base.pros),
            "cons": ai.get("cons", base.cons),
            "ai_generated": True,
        }
    )
