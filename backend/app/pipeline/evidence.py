"""Relevance ranking and evidence selection shared by AI and extractive reviews."""

import math
import re
from datetime import UTC, datetime

from app.api.schemas import ReviewSource

_STOPWORDS = frozenset(
    "the an and for does are was how what with about any this that good worth they "
    "there have has can could would should will where when which from their these "
    "you your here available included offer offers provide provides".split()
)
_WORD = re.compile(r"[^\W_]+")


def answer_question_extractive(
    question: str, sources: list[ReviewSource], tavily_answer: str = ""
) -> str | None:
    """Prefer direct evidence over the web overview on equal whole-word matches."""
    terms = {word for word in _WORD.findall(question.casefold()) if len(word) > 2} - _STOPWORDS
    if not terms:
        return None
    candidates = [
        part
        for src in sources
        for part in (src.snippet, src.transcript_excerpt, *src.popular_comments)
        if part
    ]
    candidates.append(tavily_answer)
    best = None
    best_hits = 0
    for text in candidates:
        # Score only the passage the user will see, never a title or engagement metadata.
        for passage in re.split(r"(?<=[.!?])\s+|\n+", text):
            excerpt = passage.strip()[:280]
            hits = len(terms.intersection(_WORD.findall(excerpt.casefold())))
            if hits > best_hits:
                best, best_hits = excerpt, hits
    return best


def _parse_published(value: str | None) -> datetime | None:
    """Treat date-only and timezone-less provider timestamps as UTC."""
    if not value:
        return None
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        try:
            parsed = datetime.strptime(text, "%a, %d %b %Y %H:%M:%S GMT")
        except ValueError:
            return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


def rank_sources(sources: list[ReviewSource], *, label: str) -> list[ReviewSource]:
    tokens = {word for word in _WORD.findall(label.casefold()) if len(word) > 2}
    phrase = " ".join(label.casefold().split())
    ranked: list[ReviewSource] = []
    now = datetime.now(UTC)
    for src in sources:
        score = (src.relevance_score or 0) * 12
        score += math.log10(max(0, src.views_count or 0) + 1) * 0.6
        score += math.log10(max(0, src.likes_count or 0) + 1) * 0.25
        score += min(src.engagement_rate or 0, 20) * 0.1
        published = _parse_published(src.published_at)
        if published is not None:
            age_days = (now - published).days
            if age_days <= 365:
                score += 1.5
            elif age_days <= 730:
                score += 0.5
        blob = f"{src.title} {src.snippet or ''}".casefold()
        if tokens.intersection(_WORD.findall(blob)):
            score += 1.5
        if phrase and phrase in blob:
            score += 4
        ranked.append(src.model_copy(update={"rank_score": round(score, 4)}))
    return sorted(ranked, key=lambda item: item.rank_score, reverse=True)
