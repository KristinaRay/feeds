"""All / All review sources keep Tavily videos and surface several Oriane videos."""

from pathlib import Path

UI_PATH = Path(__file__).resolve().parents[2] / "frontend" / "streamlit_app.py"
UI = UI_PATH.read_text(encoding="utf-8")


def _function(name: str) -> str:
    start = UI.index(f"def {name}")
    next_def = UI.index("\ndef ", start + 1)
    return UI[start:next_def]


def _row(provider: str, kind: str, title: str) -> dict:
    return {"provider": provider, "kind": kind, "title": title}


def test_source_badges_use_compound_sentiment_thresholds() -> None:
    namespace: dict = {}
    exec(_function("sentiment_badge"), namespace)
    badge = namespace["sentiment_badge"]
    assert badge(0.8)[0].startswith("Positive")
    assert badge(-0.05)[0].startswith("Negative")
    assert badge(0.04)[0].startswith("Neutral")
    assert badge(-0.04)[0].startswith("Neutral")
    assert badge(None) is None


def test_all_preview_shows_tavily_videos_and_several_oriane_videos() -> None:
    namespace: dict = {}
    exec(_function("preview_all_sources"), namespace)
    preview = namespace["preview_all_sources"]
    rows = [
        _row("tavily", "text", "text-1"),
        _row("tavily", "text", "text-2"),
        _row("tavily", "text", "text-3"),
        _row("tavily", "text", "text-4"),
        _row("tavily", "video", "tavily-video-1"),
        _row("tavily", "video", "tavily-video-2"),
        _row("tavily", "video", "tavily-video-3"),
        _row("oriane", "video", "oriane-1"),
        _row("oriane", "video", "oriane-2"),
        _row("oriane", "video", "oriane-3"),
        _row("oriane", "video", "oriane-4"),
    ]
    ordered = preview(rows)
    first = ordered[:6]
    titles = [row["title"] for row in first]
    assert sum(title.startswith("oriane-") for title in titles) == 3
    assert sum(title.startswith("tavily-video") for title in titles) >= 1
    assert {row["title"] for row in ordered} == {row["title"] for row in rows}
    assert len(ordered) == len(rows)


def test_all_preview_keeps_rank_order_without_oriane_videos() -> None:
    namespace: dict = {}
    exec(_function("preview_all_sources"), namespace)
    preview = namespace["preview_all_sources"]
    rows = [
        _row("tavily", "text", "text-1"),
        _row("tavily", "video", "tavily-video-1"),
    ]
    assert preview(rows) == rows
