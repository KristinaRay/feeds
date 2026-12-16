"""Offline Streamlit runs against an in-memory HTTP transport."""

import json
import shutil
import sys
from pathlib import Path

import httpx
import pytest

FRONTEND = Path(__file__).resolve().parents[2] / "frontend"
sys.path.insert(0, str(FRONTEND))


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (200, {"recorded": True}, True),
        (201, {"recorded": True}, True),
        (500, {"recorded": True}, False),
        (200, {"recorded": False}, False),
        (200, {"recorded": 1}, False),
        (200, [], False),
        (204, None, False),
        (None, None, False),
    ],
)
def test_feedback_requires_positive_acknowledgement(monkeypatch, status, body, expected):
    from feedback_client import send_feedback

    def handler(request):
        assert request.url.path == "/api/v1/feedback"
        assert json.loads(request.content) == {"trace_id": "abc", "useful": False}
        if status is None:
            raise httpx.ConnectError("offline")
        return httpx.Response(status, json=body)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(httpx, "post", client.post)
        assert send_feedback("http://api.test/", "abc", False) is expected


@pytest.fixture
def app(tmp_path, monkeypatch):
    app_test = pytest.importorskip("streamlit.testing.v1").AppTest
    script = shutil.copy(FRONTEND / "streamlit_app.py", tmp_path)
    requests = []
    result = {"run_id": "run-1", "history_saved": True, "langfuse_trace_id": "abc"}
    feedback = iter([False, True])

    def handler(request):
        requests.append(request.url)
        if request.url.path == "/api/v1/history/":
            return httpx.Response(200, json={"items": []})
        if request.url.path == "/api/v1/feedback":
            return httpx.Response(200, json={"recorded": next(feedback)})
        assert request.url.path == "/api/v1/flows/review-summary"
        return httpx.Response(200, json=result)

    monkeypatch.setenv("PROOFLY_API_URL", "http://api.test")
    monkeypatch.setenv("PROOFLY_HISTORY_PATH", str(tmp_path / "fallback.json"))
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(httpx, "get", client.get)
        monkeypatch.setattr(httpx, "post", client.post)
        monkeypatch.setattr(httpx, "delete", client.delete)
        yield app_test.from_file(script), requests, result


def search(app):
    app.run()
    assert not app.exception
    next(button for button in app.button if button.label == "Prove it").click().run()
    assert not app.exception


def test_streamlit_requests_compact_and_renders_canonical_rows(app):
    ui, requests, result = app
    result.update(
        sources=[
            {
                "provider": "oriane",
                "kind": "video",
                "title": "A review",
                "snippet": "Friendly hosts",
                "hashtags": ["#quiet"],
                "views_count": 1200,
            }
        ],
        degraded_sources=["oriane", "tavily_general", "tavily_video", "nebius"],
        summary={"ai_generated": False},
    )
    search(ui)
    assert [url.path for url in requests].count("/api/v1/history/") == 2
    review = next(url for url in requests if url.path.endswith("review-summary"))
    assert review.params["compact"] == "true"
    assert ui.button(key="history-run-1")
    cards = " ".join(m.value for m in ui.markdown)
    assert all(text in cards for text in ("A review", "Friendly hosts", "#quiet", "1.2K views"))
    warning = " ".join(m.value.lower() for m in ui.warning)
    assert all(text in warning for text in ("oriane", "tavily", "general", "video", "nebius"))
    assert "extractive" in warning and not ui.success


def test_unsaved_review_survives_in_configured_history_file(app, tmp_path):
    ui, _, result = app
    result["history_saved"] = False
    search(ui)
    saved = json.loads((tmp_path / "fallback.json").read_text())
    assert saved[0]["id"] == result["run_id"]


def test_empty_results_do_not_claim_live_coverage(app):
    ui, _, result = app
    result.update(
        sources=[],
        degraded_sources=["tavily"],
        summary={"overall_sentiment": "neutral", "ai_generated": False},
    )
    search(ui)
    warning = " ".join(m.value.lower() for m in ui.warning)
    assert "no review sources" in warning and "tavily" in warning
    assert not ui.success
    assert not any("Sentiment: Neutral" in m.value for m in ui.markdown)


def test_healthy_text_only_result_does_not_claim_video_coverage(app):
    ui, _, result = app
    result.update(
        sources=[{"provider": "tavily", "kind": "text", "snippet": "Great location"}],
        summary={"ai_generated": True},
    )
    search(ui)
    assert [m.value for m in ui.success] == ["AI summary based on 1 review source."]


def test_old_results_render_and_feedback_is_retryable(app):
    ui, _, result = app
    result.update(
        combined_results=[{"provider": "tavily", "kind": "text", "detail": "Legacy snippet"}],
        summary={"ai_generated": False},
    )
    search(ui)
    assert any("Legacy snippet" in m.value for m in ui.markdown)
    assert not ui.success
    ui.button(key="feedback-abc-not").click().run()
    assert any("try again" in m.value.lower() for m in ui.warning)
    assert not any("Marked" in m.value for m in ui.caption)
    ui.button(key="feedback-abc-not").click().run()
    assert any("Marked not useful" in m.value for m in ui.caption)
