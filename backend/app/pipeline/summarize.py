import asyncio
import json
import logging
import math
import re
from datetime import UTC, datetime
from typing import Any

import httpx

from app.api.schemas import (
    CombinedResultRow,
    ContentItem,
    EntityPresentation,
    ReviewQuote,
    ReviewSource,
    ReviewSummary,
    SocialReach,
)
from app.clients.oriane import content_permalink
from app.clients.tavily import classify_url

_POS = ("great", "love", "excellent", "amazing", "recommend", "friendly", "clean", "fast")
_NEG = ("bad", "terrible", "awful", "slow", "rude", "dirty", "scam", "avoid", "poor")
_PRICE_RE = re.compile(r"(?:from\s+)?\$[\d,]+(?:\.\d{2})?(?:\s*/\s*\w+)?", re.I)
_CONDITION_HINTS = ("cancellation", "refund", "terms", "fee", "deposit", "policy", "minimum")
logger = logging.getLogger(__name__)
_TIKTOK_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


def score_text(text: str) -> float:
    low = text.lower()
    return float(sum(1 for w in _POS if w in low) - sum(1 for w in _NEG if w in low))


def _sentiment_from_text(text: str) -> str:
    score = score_text(text)
    if score > 1:
        return "positive"
    if score < -1:
        return "negative"
    return "mixed"


def _themes(snippets: list[str], limit: int = 5) -> list[str]:
    buckets: dict[str, int] = {}
    keys = (
        ("service", ("service", "staff", "support", "helpful")),
        ("value", ("price", "value", "fee", "cost", "cheap", "expensive", "worth")),
        ("quality", ("quality", "clean", "comfort", "food", "durable")),
        ("location", ("location", "convenient", "parking", "access", "nearby")),
        ("atmosphere", ("atmosphere", "ambience", "vibe", "decor", "view", "cozy")),
        ("wait times", ("wait", "queue", "delay", "booking", "reservation")),
        ("ease of use", ("interface", "app", "intuitive", "setup", "ux", "bug", "crash")),
        ("safety & trust", ("safe", "secure", "fraud", "trust", "reliable", "warranty")),
        ("story & content", ("plot", "acting", "story", "characters", "writing", "ending")),
        ("learning value", ("instructor", "curriculum", "lesson", "beginner", "advanced")),
    )
    blob = " ".join(snippets).lower()
    for name, words in keys:
        buckets[name] = sum(blob.count(w) for w in words)
    ranked = sorted(buckets.items(), key=lambda x: x[1], reverse=True)
    return [name for name, score in ranked if score > 0][:limit] or ["overall experience"]


_STOPWORDS = {
    "the", "a", "an", "is", "it", "for", "and", "or", "of", "to", "in", "on",
    "does", "do", "are", "was", "how", "what", "with", "about", "any", "this",
    "that", "good", "worth", "they",
}


def answer_question_extractive(
    question: str,
    sources: list[ReviewSource],
    tavily_answer: str = "",
) -> str | None:
    """Pick the source snippet most relevant to the user's question."""
    terms = {
        w
        for w in re.findall(r"[a-z0-9']+", question.lower())
        if len(w) > 2 and w not in _STOPWORDS
    }
    candidates: list[tuple[int, str]] = []
    if tavily_answer:
        hit = sum(1 for t in terms if t in tavily_answer.lower())
        candidates.append((hit + 1, tavily_answer.strip()[:280]))
    for src in sources:
        text = source_evidence(src)
        if not text:
            continue
        hit = sum(1 for t in terms if t in text.lower())
        candidates.append((hit, text[:280]))
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0], reverse=True)
    best_hits, best_text = candidates[0]
    if not terms or best_hits == 0:
        return None
    return best_text


def _quotes_from_sources(
    sources: list[ReviewSource],
    *,
    positive: bool,
    limit: int = 3,
) -> list[ReviewQuote]:
    ranked = sorted(sources, key=lambda s: s.sentiment_score, reverse=positive)
    if positive:
        ranked = [s for s in ranked if s.sentiment_score > 0]
    else:
        ranked = [s for s in ranked if s.sentiment_score < 0]
        ranked.sort(key=lambda s: s.sentiment_score)

    quotes: list[ReviewQuote] = []
    for src in ranked[:limit]:
        text = (src.snippet or src.title).strip()
        quotes.append(
            ReviewQuote(text=text[:280], source_title=src.title, url=src.url)
        )
    return quotes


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
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None


def _as_float(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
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


def _parse_published(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    for fmt in ("%a, %d %b %Y %H:%M:%S GMT",):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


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


def rank_sources(sources: list[ReviewSource], *, label: str) -> list[ReviewSource]:
    tokens = {word for word in re.findall(r"[a-z0-9]+", label.lower()) if len(word) > 2}
    ranked: list[ReviewSource] = []
    now = datetime.now(UTC)
    for src in sources:
        score = 0.0
        if src.relevance_score is not None:
            score += src.relevance_score * 12
        if src.views_count:
            score += math.log10(src.views_count + 1) * 0.6
        if src.likes_count:
            score += math.log10(src.likes_count + 1) * 0.25
        if src.engagement_rate:
            score += min(src.engagement_rate, 20) * 0.1
        published = _parse_published(src.published_at)
        if published is not None:
            age_days = max(0, (now - published).days)
            if age_days <= 365:
                score += 1.5
            elif age_days <= 730:
                score += 0.5
        blob = f"{src.title} {src.snippet or ''}".lower()
        if tokens and any(token in blob for token in tokens):
            score += 1.5
        label_phrase = " ".join(label.lower().split())
        if label_phrase and label_phrase in blob:
            score += 4
        ranked.append(src.model_copy(update={"rank_score": round(score, 4)}))
    ranked.sort(key=lambda item: item.rank_score, reverse=True)
    return ranked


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
        score = score_text(f"{title} {caption or ''}")
        if comment_sentiment is not None:
            score += comment_sentiment * 2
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
                popular_comments=_popular_comments(row.get("popularComments")),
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
    snippets = [source_evidence(s) for s in sources if s.snippet or s.transcript_excerpt]
    sentiment = _sentiment_from_text(f"{answer} {' '.join(snippets)}")
    themes = _themes([answer, *snippets])
    pros = [f"Positive signals around {themes[0]}"] if sentiment != "negative" else []
    cons = [f"Negative signals around {themes[-1]}"] if sentiment != "positive" else []
    if not pros and snippets:
        pros = ["Some sources highlight satisfactory aspects"]
    if not cons and sentiment == "mixed":
        cons = ["Mixed feedback across sources"]

    text_count = sum(1 for s in sources if s.kind == "text")
    video_count = sum(1 for s in sources if s.kind == "video")
    headline = answer.strip() or f"Feedback summary for {label} ({category})"
    top_positive = _quotes_from_sources(sources, positive=True)
    top_negative = _quotes_from_sources(sources, positive=False)

    return ReviewSummary(
        overall_review=headline[:600],
        headline=headline[:500],
        overall_sentiment=sentiment,
        themes=themes,
        pros=pros[:4],
        cons=cons[:4],
        top_positive=top_positive,
        top_negative=top_negative,
        text_source_count=text_count,
        video_source_count=video_count,
    )


def parse_tavily_results(data: dict, *, tag: str) -> list[ReviewSource]:
    out: list[ReviewSource] = []
    for idx, row in enumerate(data.get("results") or []):
        if not isinstance(row, dict):
            continue
        url = str(row.get("url") or "")
        snippet = (row.get("content") or row.get("snippet") or "")[:400] or None
        title = str(row.get("title") or "Source")
        score = score_text(f"{title} {snippet or ''}")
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


def build_combined_results(
    sources: list[ReviewSource],
    oriane_items: list[ContentItem] | None,
) -> list[CombinedResultRow]:
    """Single table-ready list: Tavily review hits + Oriane metadata rows."""
    rows: list[CombinedResultRow] = []
    for src in sources:
        rows.append(
            CombinedResultRow(
                provider=src.provider,
                kind=src.kind,
                title=src.title,
                detail=src.snippet,
                url=src.url,
                tags=src.hashtags,
                sentiment_score=src.sentiment_score,
                thumbnail_url=src.thumbnail_url,
                published_at=src.published_at,
                relevance_score=src.relevance_score,
                favicon_url=src.favicon_url,
                image_url=src.image_url,
                platform=src.platform,
                author_name=src.author_name,
                author_handle=src.author_handle,
                author_verified=src.author_verified,
                views_count=src.views_count,
                likes_count=src.likes_count,
                comments_count=src.comments_count,
                duration_sec=src.duration_sec,
                popular_comments=src.popular_comments,
                rank_score=src.rank_score,
            )
        )
    for item in oriane_items or []:
        rows.append(
            CombinedResultRow(
                provider="oriane",
                kind="metadata",
                title=item.title,
                detail=item.subtitle,
                url=item.url,
                tags=item.tags,
            )
        )
    return rows


def apply_ai_summary(base: ReviewSummary, ai: dict[str, Any]) -> ReviewSummary:
    """Merge Nebius synthesis into extractive summary (keeps quotes & counts)."""
    headline = str(ai.get("overall_review") or base.headline)[:500]
    themes = ai.get("themes") or base.themes
    pros = ai.get("pros") or base.pros
    cons = ai.get("cons") or base.cons
    return base.model_copy(
        update={
            "overall_review": str(ai["overall_review"]),
            "headline": headline,
            "overall_sentiment": str(ai.get("overall_sentiment") or base.overall_sentiment),
            "themes": themes,
            "pros": pros,
            "cons": cons,
            "ai_generated": True,
        }
    )
