import inspect
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.exc import SQLAlchemyError

from app import store
from app.api import history
from app.api.schemas import (
    Category,
    EntityPresentation,
    InputMode,
    ReviewFlowRequest,
    ReviewSummaryResponse,
)
from app.config import get_settings
from app.fallbacks import data as layout_fixtures
from app.main import app
from app.pipeline.summarize import build_summary


def _summary_response() -> ReviewSummaryResponse:
    summary = build_summary(
        label="North Pier Lodge",
        category="hotel",
        tavily_general=None,
        tavily_video=None,
        sources=[],
    )
    return ReviewSummaryResponse(
        category=Category.hotel,
        query_label="North Pier Lodge",
        image_query_inferred=False,
        summary=summary,
        sources=[],
        presentation=EntityPresentation(),
        reference=layout_fixtures.fixture_reference("hotel reviews"),
        degraded=True,
        degraded_sources=["tavily"],
        latency_ms=12.5,
    )


@pytest.fixture
def history_db(tmp_path, monkeypatch: pytest.MonkeyPatch):
    url = f"sqlite:///{tmp_path / 'history.db'}"
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    store.reset()
    assert store.init(get_settings()) == "ok"
    yield
    store.reset()
    get_settings.cache_clear()


def test_store_round_trip(history_db):
    req = ReviewFlowRequest(
        input_mode=InputMode.text,
        text="North Pier Lodge",
        question="Is it quiet?",
        session_id="sess-1",
    )
    result = _summary_response()
    run_id = store.save_run(req, result)
    assert run_id == result.run_id
    assert result.history_saved is False
    listed = store.list_runs(limit=15)
    assert listed[0]["id"] == run_id
    assert listed[0]["label"] == "North Pier Lodge"
    fetched = store.get_run(run_id)
    assert fetched is not None
    assert fetched["question"] == "Is it quiet?"
    assert fetched["result"]["run_id"] == run_id
    assert fetched["result"]["history_saved"] is True
    assert store.delete_run(run_id) is True
    assert store.get_run(run_id) is None
    assert store.list_runs(limit=15) == []


def test_insert_recovers_without_health_check(history_db, monkeypatch):
    now = 0.0
    monkeypatch.setattr(store, "monotonic", lambda: now)
    req = ReviewFlowRequest(input_mode=InputMode.text, text="North Pier")
    result = _summary_response()

    def fail_connect():
        raise OSError("database offline")

    monkeypatch.setattr(store._engine, "connect", fail_connect)
    assert store.save_run(req, result) is None
    assert store.status() == "unavailable"
    now += 1
    assert store.save_run(req, result) == result.run_id
    assert store.save_run(req, result) is None  # Duplicate ID, not a database outage.
    assert store.enabled()
    assert store.clear_runs() == 1


def test_store_strips_image_payload(history_db):
    req = ReviewFlowRequest(
        input_mode=InputMode.image,
        image_base64="aW1hZ2U=",
        text_hint="Sample poster",
    )
    result = _summary_response()
    run_id = store.save_run(req, result)
    assert run_id
    fetched = store.get_run(run_id)
    assert fetched is not None
    blob = str(fetched)
    assert "aW1hZ2U=" not in blob
    assert "image_base64" not in fetched["result"]
    assert fetched["text_hint"] == "Sample poster"


def test_compact_persistence_and_history_views(history_db):
    req = ReviewFlowRequest(input_mode=InputMode.text, text="North Pier", session_id="one")
    run_id = store.save_run(req, _summary_response())
    assert store._engine is not None
    with store._engine.connect() as conn:
        saved = json.loads(conn.execute(text("SELECT result_json FROM search_runs")).scalar_one())
    derived = {"video_results", "combined_results", "links"}
    assert derived.isdisjoint(saved)
    statements = []

    @event.listens_for(store._engine, "before_cursor_execute")
    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement.lower())

    client = TestClient(app)
    url = "/api/v1/history/"
    params = {"include_result": "false", "session_id": "one"}
    metadata = client.get(url, params=params).json()["items"]
    assert len(metadata) == 1 and metadata[0]["id"] == run_id
    assert "result" not in metadata[0]
    assert statements and all("result_json" not in sql and "*" not in sql for sql in statements)
    params["session_id"] = "other"
    assert client.get(url, params=params).json()["items"] == []
    assert client.get(f"{url}{run_id}?compact=true").json()["result"] == saved
    full = client.get(f"{url}{run_id}").json()
    assert derived <= full["result"].keys()
    assert client.get(url).json()["items"] == [full]


def test_legacy_results_preserved_on_full_read(history_db):
    req = ReviewFlowRequest(input_mode=InputMode.text, text="Old search")
    run_id = store.save_run(req, _summary_response())
    legacy = _summary_response().model_dump(mode="json", exclude={"run_id", "history_saved"})
    legacy["links"] = [{"url": "https://example.org/legacy"}]
    assert store._engine is not None
    with store._engine.begin() as conn:
        conn.execute(
            text("UPDATE search_runs SET result_json = :data"), {"data": json.dumps(legacy)}
        )
    client = TestClient(app)
    url = f"/api/v1/history/{run_id}"
    assert client.get(url).json()["result"] == legacy
    compact = client.get(url, params={"compact": True}).json()["result"]
    assert {"links", "combined_results", "video_results"}.isdisjoint(compact)
    assert client.get(url).json()["result"] == legacy


def test_history_handlers_run_in_fastapi_worker_threads():
    for handler in (
        history.list_history,
        history.get_history,
        history.delete_history_item,
        history.clear_history,
    ):
        assert not inspect.iscoroutinefunction(handler)


def test_history_endpoints(history_db):
    client = TestClient(app)
    empty = client.get("/api/v1/history/")
    assert empty.status_code == 200
    assert empty.json() == {"items": []}

    created = client.post(
        "/api/v1/flows/review-summary",
        json={"input_mode": "text", "text": "North Pier Lodge"},
    )
    assert created.status_code == 200
    listed = client.get("/api/v1/history/")
    assert listed.status_code == 200
    items = listed.json()["items"]
    assert len(items) == 1
    run_id = items[0]["id"]
    assert client.get(f"/api/v1/history/{run_id}").status_code == 200
    assert client.get("/api/v1/history/missing").status_code == 404
    assert client.delete("/api/v1/history/missing").status_code == 404
    assert client.delete(f"/api/v1/history/{run_id}").status_code == 200
    assert client.get("/api/v1/history/").json() == {"items": []}
    assert client.get("/api/v1/history/", params={"limit": 0}).status_code == 422
    assert client.get("/api/v1/history/", params={"limit": 51}).status_code == 422


def test_history_unavailable_without_database():
    store.reset()
    client = TestClient(app)
    response = client.get("/api/v1/history/")
    assert response.status_code == 503
    assert response.json()["detail"] == "history_unavailable"


@pytest.mark.parametrize("error", [RuntimeError, SQLAlchemyError])
def test_persist_failure_still_returns_review(monkeypatch: pytest.MonkeyPatch, error):
    def boom(*_args, **_kwargs):
        raise error("disk full")

    monkeypatch.setattr(store, "save_run", boom)
    client = TestClient(app, raise_server_exceptions=False)
    response = client.post(
        "/api/v1/flows/review-summary",
        json={"input_mode": "text", "text": "North Pier Lodge"},
    )
    assert response.status_code == 200
    assert response.json()["query_label"] == "North Pier Lodge"
    assert response.json()["history_saved"] is False


def test_request_id_and_health_database():
    client = TestClient(app)
    response = client.get("/health", headers={"X-Request-ID": "req-sample-1"})
    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "req-sample-1"
    assert response.json()["database"] == "disabled"
    assert response.json()["status"] == "ok"
    long_id = "x" * 200
    replaced = client.get("/health", headers={"X-Request-ID": long_id})
    assert replaced.headers["X-Request-ID"] != long_id
    assert len(replaced.headers["X-Request-ID"]) <= 128


def test_metrics_include_database_series():
    client = TestClient(app)
    body = client.get("/metrics").text
    assert "proofly_db_ops_total" in body
    assert "proofly_db_errors_total" in body
    assert 'le="60.0"' in body
