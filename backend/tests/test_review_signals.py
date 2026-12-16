"""Offline checks against real sentiment and keyword extraction."""

import pytest
import yake

from app.api.schemas import InputMode, ReviewFlowRequest, ReviewSource, ReviewSummary
from app.config import Settings
from app.pipeline import review_orchestrator
from app.pipeline.summarize import (
    apply_ai_summary,
    build_summary,
    parse_oriane_video_results,
    parse_tavily_results,
    score_text,
)


def _web(*snippets: str) -> list[ReviewSource]:
    return parse_tavily_results(
        {"results": [{"title": "Review", "content": text} for text in snippets]}, tag="gen"
    )


def _summary(sources: list[ReviewSource], answer: str = "") -> ReviewSummary:
    return build_summary(
        label="Test",
        category="product",
        tavily_general={"answer": answer},
        tavily_video=None,
        sources=sources,
    )


@pytest.mark.parametrize(
    ("text", "direction"),
    [
        ("Not clean and not friendly.", -1),
        ("I would not recommend it.", -1),
        ("Breakfast is included.", 0),
        ("Not bad at all.", 1),
        ("I loved it! 😃", 1),
        ("", 0),
    ],
)
def test_review_polarity(text: str, direction: int) -> None:
    score = _web(text)[0].sentiment_score
    assert -1 <= score <= 1
    assert (score >= 0.05) - (score <= -0.05) == direction


def test_equal_source_votes_ignore_overview_and_review_length() -> None:
    sources = _web("Excellent! " * 20, "I would not recommend it.", "Awful.")
    assert _summary(sources[:2]).overall_sentiment == "mixed"
    summary = _summary(sources, answer="Everyone loves it! Excellent and amazing!")
    assert summary.overall_sentiment == "negative"
    assert summary.pros == summary.cons == []
    assert {q.text for q in summary.top_negative} == {"I would not recommend it.", "Awful."}


def test_quoted_text_must_support_its_label() -> None:
    sources = parse_tavily_results(
        {"results": [{"title": "Amazing!", "content": "Breakfast is included."}]},
        tag="gen",
    )
    summary = _summary(sources)
    assert summary.top_positive == summary.top_negative == []


def test_video_sentiment_uses_comments_and_transcripts_without_inventing_quotes() -> None:
    rows = [
        {"caption": "Excellent!", "commentsGlobalSentimentPolarity": 0.95},
        {"caption": "Room tour", "popularComments": [{"content": "I loved this room!"}]},
        {"media": [{"transcript": "It was awful."}]},
        {"caption": "Room tour", "commentsGlobalSentimentPolarity": 0.9},
    ]
    sources = parse_oriane_video_results({"results": rows}, limit=4)
    assert score_text("Excellent!") < sources[0].sentiment_score <= 1
    assert sources[1].sentiment_score > 0
    assert sources[2].sentiment_score < 0
    summary = _summary(sources)
    assert [q.text for q in summary.top_negative] == ["It was awful."]
    assert all(q.text != "Room tour" for q in summary.top_positive)


def test_extracts_review_keywords_not_engagement_metadata() -> None:
    text = "The wireless charging dock is excellent. Wireless charging works overnight."
    sources = _web(text)
    sources[0].views_count = 9000000
    sources[0].likes_count = 200
    summary = _summary(sources)
    assert 1 <= len(summary.themes) <= 5
    assert "wireless charging" in [theme.lower() for theme in summary.themes]
    assert all(theme.lower() in text.lower() for theme in summary.themes)
    assert not summary.pros and not summary.cons
    merged = apply_ai_summary(summary, {"overall_review": "AI", "themes": [], "cons": []})
    assert merged.ai_generated and merged.themes == [] and merged.cons == []


def test_answer_only_and_no_meaningful_keywords() -> None:
    summary = _summary([], answer="The wireless charging dock is excellent.")
    assert summary.overall_sentiment == "positive"
    assert summary.themes and not summary.top_positive
    assert _summary(_web("the and of")).themes == []


async def test_model_themes_skip_keyword_extraction(
    monkeypatch: pytest.MonkeyPatch, unconfigured_settings: Settings
) -> None:
    async def search(*args, **kwargs):
        return {"results": [{"content": "The wireless charging dock is excellent."}]}

    async def summarize(*args, **kwargs):
        return {"overall_review": "The dock is excellent.", "themes": [], "pros": [], "cons": []}

    def unexpected_extraction(*args, **kwargs):
        pytest.fail("YAKE should only run on fallback")

    monkeypatch.setattr(review_orchestrator.tavily, "search", search)
    monkeypatch.setattr(review_orchestrator.nebius, "summarize_reviews", summarize)
    monkeypatch.setattr(yake.KeywordExtractor, "extract_keywords", unexpected_extraction)
    result = await review_orchestrator.run_review_flow(
        unconfigured_settings, ReviewFlowRequest(input_mode=InputMode.text, text="Charging dock")
    )
    assert result.summary.ai_generated and result.summary.themes == []
    assert result.summary.top_positive
