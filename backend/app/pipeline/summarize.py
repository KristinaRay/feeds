import asyncio
import json
import logging
import re
from typing import Any

import httpx

from app.api.schemas import (
    CombinedResultRow,
    ContentItem,
    EntityPresentation,
    ReviewQuote,
    ReviewSource,
    ReviewSummary,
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
        text = (src.snippet or "").strip()
        if not text:
            continue
        hit = sum(1 for t in terms if t in f"{src.title} {text}".lower())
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

    if not pricing:
        pricing = f"Pricing for {label} not found in reviewed sources."
    if not conditions:
        conditions = "Standard terms; verify cancellation and fees on the provider site."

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
        score = score_text(f"{title} {caption or ''}")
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
    snippets = [s.snippet for s in sources if s.snippet]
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
        out.append(
            ReviewSource(
                id=f"{tag}-{idx}",
                kind=classify_url(url),
                title=title,
                url=url or None,
                snippet=snippet,
                sentiment_score=score,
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
                sentiment_score=src.sentiment_score,
                thumbnail_url=src.thumbnail_url,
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