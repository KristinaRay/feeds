import time
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from app.api.schemas import Category, InputMode, ReviewFlowRequest
from app.config import Settings
from app.main import app
from app.observability.judge import evaluate_review, trace_scores
from app.observability.langfuse import cost_details_for, trace_url
from app.pipeline.review_orchestrator import run_review_flow
from app.pipeline.summarize import extract_presentation
from tests.test_judge import _review
from tests.test_pipeline import _scores, _Trace

client = TestClient(app)


def test_cost_details_use_both_prices():
    settings = Settings(
        nebius_input_usd_per_million=1.5,
        nebius_output_usd_per_million=2,
    )
    data = {"usage": {"prompt_tokens": 1_000_000, "completion_tokens": 500_000}}
    assert cost_details_for(settings, data) == {"input": 1.5, "output": 1.0}


def test_cost_details_omitted_when_a_price_is_missing():
    settings = Settings(nebius_input_usd_per_million=1.5)
    data = {"usage": {"prompt_tokens": 10, "completion_tokens": 10}}
    assert cost_details_for(settings, data) is None


def test_trace_url_needs_project_id():
    settings = Settings(
        langfuse_host="https://cloud.langfuse.com/",
        langfuse_project_id="proj",
    )
    assert trace_url(settings, "abc") == "https://cloud.langfuse.com/project/proj/traces/abc"
    assert trace_url(settings, None) is None
    assert trace_url(Settings(), "abc") is None


def test_degraded_acceptable_result_is_still_a_success():
    rubric = evaluate_review(**_review())
    rows = {
        name: (value, comment)
        for name, value, comment in trace_scores(
            rubric=rubric,
            degraded_sources=["tavily"],
            thrown_steps=["parallel.fetch"],
            latency_seconds=1.25,
        )
    }
    assert rows["degradation_status"] == (1.0, "tavily")
    assert rows["pipeline_success"] == (1.0, None)
    assert rows["execution_status"] == (0.0, "parallel.fetch")
    assert rows["latency_seconds"][0] == 1.25
    assert rows["judge"][0] == 1


@pytest.mark.asyncio
async def test_review_trace_records_separate_status_scores(monkeypatch, unconfigured_settings):
    trace = _Trace()

    @contextmanager
    def _trace(*_args, **_kwargs):
        yield trace

    monkeypatch.setattr("app.pipeline.review_orchestrator.pipeline_trace", _trace)
    result = await run_review_flow(
        unconfigured_settings,
        ReviewFlowRequest(
            category=Category.product,
            input_mode=InputMode.text,
            text="Aurora Lamp",
        ),
    )
    scores = _scores(trace)
    assert result.langfuse_trace_url is None
    assert scores["execution_status"][0] == 0.0
    assert scores["degradation_status"] == (1.0, "tavily")
    assert scores["pipeline_success"][0] == 0.0
    assert "source_coverage" in scores
    assert "latency_seconds" in scores
    assert "judge" in scores


@pytest.mark.asyncio
async def test_langfuse_latency_includes_result_assembly(monkeypatch, unconfigured_settings):
    trace = _Trace()

    @contextmanager
    def _trace(*_args, **_kwargs):
        yield trace

    def _slow_presentation(**kwargs):
        time.sleep(0.05)
        return extract_presentation(**kwargs)

    monkeypatch.setattr("app.pipeline.review_orchestrator.pipeline_trace", _trace)
    monkeypatch.setattr(
        "app.pipeline.review_orchestrator.extract_presentation",
        _slow_presentation,
    )
    result = await run_review_flow(
        unconfigured_settings,
        ReviewFlowRequest(
            category=Category.product,
            input_mode=InputMode.text,
            text="Aurora Lamp",
        ),
    )
    scored_seconds = _scores(trace)["latency_seconds"][0]
    assert result.latency_ms >= 50
    assert abs(result.latency_ms / 1000 - scored_seconds) < 0.001


def test_feedback_requires_a_trace_id():
    missing = client.post("/api/v1/feedback", json={"useful": True})
    empty = client.post("/api/v1/feedback", json={"trace_id": "  ", "useful": False})
    assert missing.status_code == 400
    assert empty.status_code == 400


def test_feedback_records_score(monkeypatch: pytest.MonkeyPatch):
    recorded: dict = {}

    class _Client:
        def create_score(self, **kwargs: object) -> None:
            recorded.update(kwargs)

    monkeypatch.setattr("app.observability.langfuse.get_langfuse", lambda _settings: _Client())
    response = client.post(
        "/api/v1/feedback",
        json={"trace_id": "abc", "useful": True},
    )
    assert response.status_code == 200
    assert response.json() == {"recorded": True}
    assert recorded["name"] == "user_feedback"
    assert recorded["value"] == 1.0
    assert recorded["trace_id"] == "abc"


def test_feedback_reports_score_write_failure(monkeypatch: pytest.MonkeyPatch):
    from langfuse.api.core.api_error import ApiError

    class _Client:
        def create_score(self, **_kwargs: object) -> None:
            raise ApiError(status_code=500, headers={}, body="down")

    monkeypatch.setattr("app.observability.langfuse.get_langfuse", lambda _settings: _Client())
    response = client.post(
        "/api/v1/feedback",
        json={"trace_id": "abc", "useful": False},
    )
    assert response.status_code == 200
    assert response.json() == {"recorded": False}


def test_feedback_reports_unconfigured():
    response = client.post(
        "/api/v1/feedback",
        json={"trace_id": "abc", "useful": False},
    )
    assert response.status_code == 200
    assert response.json() == {"recorded": False}


def test_checked_in_cases_match_expected_scores():
    from app.eval import EVAL_CASES

    for case in EVAL_CASES:
        result = case.score()
        assert result.source_coverage == case.expected_coverage
        assert result.judge == case.expected_judge
        assert result.pipeline_success == case.expected_success


def test_dataset_run_metadata(monkeypatch: pytest.MonkeyPatch):
    from app.eval import DATASET_REVISION, build_run_metadata

    settings = Settings(langfuse_release="0.1.0", version_tag="abc123def456")
    meta = build_run_metadata(settings, evaluated_at="2026-12-15T12:00:00Z")
    assert meta == {
        "application_release": "0.1.0",
        "version_tag": "abc123def456",
        "rubric_version": 1,
        "evaluated_at": "2026-12-15T12:00:00Z",
        "dataset_revision": DATASET_REVISION,
    }


def test_publish_dataset_adds_one_run(monkeypatch: pytest.MonkeyPatch):
    from app.eval import publish_dataset

    class _Item:
        def __init__(self, item_id: str) -> None:
            self.id = item_id

    class _Dataset:
        def __init__(self) -> None:
            self.items: list[_Item] = [_Item("both-sources")]
            self.runs: list[dict] = []

        def run_experiment(self, **kwargs: object) -> None:
            self.runs.append(kwargs)

    dataset = _Dataset()

    class _Langfuse:
        def __init__(self) -> None:
            self.created: list[str] = []
            self.datasets = {"proofly-reviews": dataset}

        def get_dataset(self, name: str) -> _Dataset:
            if name not in self.datasets:
                raise RuntimeError("missing")
            return self.datasets[name]

        def create_dataset(self, *, name: str) -> None:
            self.datasets[name] = dataset

        def create_dataset_item(self, *, dataset_name: str, id: str, **_kwargs: object) -> None:
            self.created.append(id)
            dataset.items.append(_Item(id))

    langfuse = _Langfuse()
    monkeypatch.setattr("app.eval.get_langfuse", lambda _settings: langfuse)
    settings = Settings(
        langfuse_public_key="pk",
        langfuse_secret_key="sk",
        langfuse_release="0.1.0",
        version_tag="abc123def456",
    )
    publish_dataset(settings, evaluated_at="2026-12-15T12:00:00Z")
    assert "both-sources" not in langfuse.created
    assert "text-only" in langfuse.created
    assert len(dataset.runs) == 1
    assert dataset.runs[0]["metadata"]["version_tag"] == "abc123def456"
    assert dataset.runs[0]["metadata"]["dataset_revision"] == 1
