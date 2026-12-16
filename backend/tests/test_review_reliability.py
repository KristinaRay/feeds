"""Regression tests for the review flow's evidence, timing and persistence contracts."""

import asyncio
import threading
from contextlib import nullcontext
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main, store
from app.api import routes
from app.api.schemas import Category, InputMode, ReviewFlowRequest
from app.clients import nebius, oriane, tavily
from app.config import Settings, get_settings
from app.pipeline import review_orchestrator as pipeline
from app.pipeline.query_resolver import resolve_query
from app.pipeline.review_fetch import fetch_evidence
from app.pipeline.review_steps import ReviewStatus
from app.pipeline.summarize import (
    answer_question_extractive,
    parse_tavily_results,
    rank_sources,
)
from tests.test_pipeline import _scores, _Trace

PATH = "/api/v1/flows/review-summary"
REQUEST = ReviewFlowRequest(
    category=Category.product,
    input_mode=InputMode.text,
    text="Harbor",
    question="Is there parking?",
)
WEB = {
    "answer": "Rooms are small.",
    "results": [{"content": "Parking is free.", "url": "https://reviews.test/harbor"}],
}
AI = {"overall_review": "Guests report free parking.", "themes": ["parking"]}


@pytest.fixture
def providers(monkeypatch):
    trace = _Trace()
    monkeypatch.setattr(pipeline, "pipeline_trace", lambda *a, **k: nullcontext(trace))
    monkeypatch.setattr(pipeline.tavily, "search", AsyncMock(return_value=WEB))
    monkeypatch.setattr(pipeline.oriane, "fetch_content", AsyncMock(return_value=[]))
    monkeypatch.setattr(pipeline.oriane, "search_videos", AsyncMock(return_value={}))
    monkeypatch.setattr(pipeline.nebius, "summarize_reviews", AsyncMock(return_value=AI))
    monkeypatch.setattr(pipeline.nebius, "answer_question", AsyncMock(return_value="Free parking."))
    return trace


def test_date_only_and_naive_publish_dates_rank_like_utc():
    dates = [
        "2026-12-12",
        "2026-12-12T00:00:00",
        "2026-12-12T01:00:00+01:00",
        "2026-12-12T00:00:00Z",
        "Sat, 12 Dec 2026 00:00:00 GMT",
    ]
    rows = parse_tavily_results({"results": [{"published_date": d} for d in dates]}, tag="g")
    assert len({r.rank_score for r in rank_sources(rows, label="hotel")}) == 1


def test_extractive_answer_requires_a_hit_in_the_displayed_evidence():
    sources = parse_tavily_results(WEB, tag="general")
    assert answer_question_extractive("Is there parking?", sources, "Rooms are small.") == (
        "Parking is free."
    )
    assert answer_question_extractive("Is there a spa?", sources, "Lots of space.") is None
    assert answer_question_extractive("Is there a pool?", [], "Outdoor pool.") == "Outdoor pool."
    sources[0].transcript_excerpt = "Pool opens at 7."
    sources[0].snippet = "Nothing here. " * 30
    assert answer_question_extractive("Pool hours?", sources) == "Pool opens at 7."


@pytest.mark.parametrize("stage", ["answer_question", "summarize_reviews"])
@pytest.mark.parametrize("failure", [None, RuntimeError("offline")])
async def test_isolated_model_fallback_matches_trace_and_response(
    stage, failure, providers, monkeypatch, unconfigured_settings
):
    monkeypatch.setattr(pipeline.nebius, stage, AsyncMock(return_value=None, side_effect=failure))
    result = await pipeline.run_review_flow(unconfigured_settings, REQUEST)
    assert result.degraded and result.degraded_sources == ["nebius"]
    assert _scores(providers)["degradation_status"] == (1.0, "nebius")
    assert _scores(providers)["execution_status"][0] == (0.0 if failure else 1.0)
    if stage == "answer_question":
        assert result.question_answer == "Parking is free."
        assert result.summary.ai_generated
    else:
        assert result.question_answer == "Free parking."
        assert not result.summary.ai_generated


async def test_partial_search_keeps_sources_and_identifies_only_failed_branch(
    providers, monkeypatch, unconfigured_settings
):
    monkeypatch.setattr(pipeline.tavily, "search", AsyncMock(side_effect=[WEB, TimeoutError()]))
    result = await pipeline.run_review_flow(unconfigured_settings, REQUEST)
    assert result.degraded_sources == ["tavily_video"]
    assert result.sources and result.summary.ai_generated
    assert _scores(providers)["degradation_status"] == (1.0, "tavily_video")


async def test_malformed_provider_reply_and_projection_retry_keep_good_results():
    def serve(request):
        if request.url.host == "api.tavily.com":
            return httpx.Response(200, json=[] if b"youtube" in request.content else WEB)
        if request.url.params["projection"] == "full":
            return httpx.Response(503)
        return httpx.Response(200, json={"results": [{"caption": "Parking available."}]})

    settings = Settings(
        tavily_api_key="test", oriane_api_key="test", oriane_api_base_url="https://social.test",
        oriane_video_projection="full",
    )
    status = ReviewStatus()
    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        evidence = await fetch_evidence(
            settings, client, resolve_query(REQUEST), REQUEST.category, _Trace(), status
        )
    assert {s.provider for s in evidence.sources} == {"tavily", "oriane"}
    assert status.degraded_sources == ["tavily_video", "oriane_projection"]
    assert status.thrown_steps == ["parallel.fetch"]


@pytest.mark.parametrize("provider", ["web", "social"])
async def test_invalid_provider_rows_are_not_scored(provider):
    def serve(request):
        bad = {"content": {}, "caption": ["bad"]}
        return httpx.Response(200, json={"results": [bad]})

    settings = Settings(
        tavily_api_key="test", oriane_api_key="test", oriane_api_base_url="https://social.test"
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        with pytest.raises(ValueError):
            if provider == "web":
                await tavily.search(settings, client, query="hotel")
            else:
                await oriane.search_videos(settings, client, topic="hotel", limit=3)


@pytest.mark.parametrize(
    "raw",
    [
        '{"overall_review": ["invalid"]}',
        '{"overall_review": "Good", "themes": "parking"}',
        '{"overall_review": "Good", "cons": [{"text": "noise"}]}',
    ],
)
def test_invalid_summary_fields_do_not_become_review_claims(raw):
    assert nebius.parse_review_summary(raw) is None


async def test_independent_model_calls_overlap(providers, monkeypatch, unconfigured_settings):
    qa_started = asyncio.Event()
    summary_started = asyncio.Event()

    async def answer(*args, **kwargs):
        qa_started.set()
        await summary_started.wait()
        return "Free parking."

    async def summarize(*args, **kwargs):
        summary_started.set()
        await qa_started.wait()
        return AI

    monkeypatch.setattr(pipeline.nebius, "answer_question", answer)
    monkeypatch.setattr(pipeline.nebius, "summarize_reviews", summarize)
    async with asyncio.timeout(5):
        result = await pipeline.run_review_flow(unconfigured_settings, REQUEST)
    assert not result.degraded and result.question_answer == "Free parking."


async def test_no_evidence_skips_model_calls(providers, monkeypatch, unconfigured_settings):
    monkeypatch.setattr(pipeline.tavily, "search", AsyncMock(return_value={}))
    result = await pipeline.run_review_flow(unconfigured_settings, REQUEST)
    assert result.question_answer is None
    assert not result.summary.ai_generated
    assert not any(c.name in {"nebius.summary", "nebius.qa"} for c in providers.children)


def test_compact_and_full_results_round_trip_with_the_same_id(providers, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "sqlite:///:memory:")
    get_settings.cache_clear()
    with TestClient(main.app) as client:
        compact = client.post(PATH + "?compact=true", json=REQUEST.model_dump()).json()
        assert compact["history_saved"] is True
        assert {"video_results", "combined_results", "links"}.isdisjoint(compact)
        url = f"/api/v1/history/{compact['run_id']}"
        assert client.get(url + "?compact=true").json()["result"] == compact
        detail = client.get(url).json()["result"]
        assert detail["combined_results"][0]["detail"] == "Parking is free."
        assert detail["links"] == compact["sources"]
        full = client.post(PATH, json=REQUEST.model_dump()).json()
        assert full["run_id"] != compact["run_id"]
        assert full == client.get(f"/api/v1/history/{full['run_id']}").json()["result"]


async def test_optional_writes_do_not_block_the_event_loop(providers, monkeypatch):
    loop_thread = threading.get_ident()
    threads = []

    def record(*args):
        threads.append(threading.get_ident())
        return None

    monkeypatch.setattr(store, "save_run", record)
    result = await routes.review_summary(REQUEST, Settings())
    assert threads and loop_thread not in threads
    assert result.run_id and not result.history_saved


async def test_late_history_write_keeps_the_completed_review(providers, monkeypatch):
    review = await pipeline.run_review_flow(Settings(), REQUEST)
    monkeypatch.setattr(routes, "run_review_flow", AsyncMock(return_value=review))
    release = threading.Event()

    def late_commit(body, result):
        release.wait(timeout=2)
        return result.run_id

    monkeypatch.setattr(store, "save_run", late_commit)
    try:
        result = await routes.review_summary(REQUEST, Settings(review_timeout_sec=0.05))
        assert result.run_id == review.run_id and not result.history_saved
    finally:
        release.set()


def test_review_deadline_cancels_slow_flow(monkeypatch):
    cancelled = threading.Event()

    async def slow(*args, **kwargs):
        try:
            await asyncio.wait_for(asyncio.Event().wait(), timeout=1)
        finally:
            cancelled.set()

    monkeypatch.setattr(routes, "run_review_flow", slow)
    monkeypatch.setenv("REVIEW_TIMEOUT_SEC", "0.05")
    get_settings.cache_clear()
    response = TestClient(main.app, raise_server_exceptions=False).post(
        PATH, json=REQUEST.model_dump()
    )
    assert response.status_code == 504
    assert cancelled.is_set()


def test_optional_startup_failures_do_not_prevent_health_checks(monkeypatch):
    def unavailable(*args):
        raise RuntimeError("optional integration unavailable")

    monkeypatch.setattr(main, "verify_langfuse", unavailable)
    monkeypatch.setattr(main, "sync_prompts", unavailable)
    with TestClient(main.app) as client:
        assert client.get("/health").json()["status"] == "ok"
