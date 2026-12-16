"""Local English sentiment and extractive keywords for review evidence."""

from statistics import fmean

import yake
from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

from app.api.schemas import ReviewQuote, ReviewSource

_VADER = SentimentIntensityAnalyzer()
_THRESHOLD = 0.05
_KEYWORD_CHARS = 12_000


def score_text(text: str) -> float:
    """VADER compound polarity, from -1 to 1."""
    return float(_VADER.polarity_scores(text)["compound"])


def video_score(
    caption: str | None,
    transcript: str | None,
    comments: list[str],
    comment_polarity: float | None,
) -> float:
    """Give the audience one signal, without counting sampled comments twice."""
    scores = [score_text(text) for text in (caption, transcript) if text]
    if comment_polarity is not None and -1 <= comment_polarity <= 1:
        scores.append(comment_polarity)
    elif comments:
        scores.append(fmean(score_text(comment) for comment in comments))
    return round(fmean(scores), 4) if scores else 0.0


def overall_sentiment(sources: list[ReviewSource], answer: str) -> str:
    """Count each ranked source once. The overview isn't an extra reviewer."""
    scores = [source.sentiment_score for source in sources] or [score_text(answer)]
    positive = sum(score >= _THRESHOLD for score in scores)
    negative = sum(score <= -_THRESHOLD for score in scores)
    if positive == negative:
        return "mixed"
    return "positive" if positive > negative else "negative"


def review_keywords(sources: list[ReviewSource], answer: str) -> list[str]:
    # Keep engagement counts, generated titles and formatting out of the corpus.
    parts = [
        text.strip()
        for src in sources
        for text in (src.snippet, src.transcript_excerpt, *src.popular_comments)
        if text and text.strip()
    ]
    corpus = (".\n".join(dict.fromkeys(parts)) or answer.strip())[:_KEYWORD_CHARS]
    if not corpus:
        return []
    extractor = yake.KeywordExtractor(lan="en", n=2, top=10)
    themes: list[str] = []
    for phrase, _ in extractor.extract_keywords(corpus):
        keyword = phrase.casefold()
        if any(keyword in theme.split() for theme in themes):
            continue
        themes.append(keyword)
        if len(themes) == 5:
            break
    return themes


def review_quotes(sources: list[ReviewSource]) -> tuple[list[ReviewQuote], list[ReviewQuote]]:
    """Rank the displayed excerpts themselves, not their titles or engagement."""
    ranked: list[tuple[float, ReviewQuote]] = []
    seen: set[str] = set()
    for src in sources:
        text = (src.snippet or src.transcript_excerpt or "").strip()[:280]
        if not text or text in seen:
            continue
        seen.add(text)
        score = score_text(text)
        if abs(score) >= _THRESHOLD:
            ranked.append((score, ReviewQuote(text=text, source_title=src.title, url=src.url)))
    ranked.sort(key=lambda pair: pair[0])
    positive = [quote for score, quote in reversed(ranked) if score > 0][:3]
    negative = [quote for score, quote in ranked if score < 0][:3]
    return positive, negative
