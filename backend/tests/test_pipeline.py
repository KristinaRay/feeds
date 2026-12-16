from contextlib import contextmanager

import pytest

from app.api.schemas import FlowRequest
from app.config import Settings
from app.pipeline.orchestrator import run_flow


class _Obs:
    def __init__(self, name: str) -> None:
        self.name = name
        self.updates: list[dict] = []

    def update(self, **kwargs: object) -> "_Obs":
        self.updates.append(kwargs)
        return self

    def __enter__(self) -> "_Obs":
        return self

    def __exit__(self, *_args: object) -> None:
        return None


class _Trace:
    def __init__(self) -> None:
        self.scores: list[dict] = []
        self.updates: list[dict] = []
        self.children: list[_Obs] = []
        self.trace_id = "trace-1"

    def score_trace(self, **kwargs: object) -> None:
        self.scores.append(kwargs)

    def update(self, **kwargs: object) -> None:
        self.updates.append(kwargs)

    def start_as_current_observation(self, **kwargs: object) -> _Obs:
        child = _Obs(str(kwargs.get("name")))
        self.children.append(child)
        return child


_active_trace: _Trace | None = None


@contextmanager
def _recording_trace(*_args: object, **_kwargs: object):
    if _active_trace is None:
        raise RuntimeError("recording trace was not set")
    yield _active_trace


def _scores(trace: _Trace) -> dict[str, tuple[object, object]]:
    return {str(row["name"]): (row["value"], row.get("comment")) for row in trace.scores}


@pytest.mark.asyncio
async def test_flow_uses_fixtures_when_unconfigured(unconfigured_settings: Settings):
    settings = unconfigured_settings
    req = FlowRequest(topic="indie games", limit=3)
    result = await run_flow(settings, req)

    assert result.degraded is True
    assert set(result.degraded_sources) == {"oriane"}
    assert "mobbin" not in result.degraded_sources
    assert len(result.prototype.items) >= 1
    assert result.prototype.layout.pattern == "review_summary"
    assert result.reference.source != "mobbin"
    assert "indie games" in result.prototype.hero_title.lower() or result.prototype.items


@pytest.mark.asyncio
async def test_flow_merges_fake_upstream(monkeypatch):
    from app.api.schemas import ContentItem

    settings = Settings(
        oriane_api_base_url="https://oriane.test",
        oriane_api_key="test",
        tavily_api_key=None,
        langfuse_public_key=None,
        langfuse_secret_key=None,
    )

    async def fake_content(*_a, **_k):
        return [
            ContentItem(
                id="c1",
                title="Alex River picks",
                subtitle="Weekly",
                tags=["fake"],
                source="oriane",
            )
        ]

    monkeypatch.setattr("app.pipeline.orchestrator.oriane.fetch_content", fake_content)

    result = await run_flow(settings, FlowRequest(topic="makers", limit=2))
    assert result.degraded is False
    assert result.prototype.layout.columns == 2
    assert result.prototype.items[0].title == "Alex River picks"


@pytest.mark.asyncio
async def test_empty_oriane_result_is_fallback_without_error(monkeypatch):
    settings = Settings(
        oriane_api_base_url="https://oriane.test",
        oriane_api_key="test",
        langfuse_public_key=None,
        langfuse_secret_key=None,
    )

    async def fake_content(*_args, **_kwargs):
        return []

    global _active_trace
    trace = _Trace()
    _active_trace = trace
    monkeypatch.setattr("app.pipeline.orchestrator.pipeline_trace", _recording_trace)
    monkeypatch.setattr("app.pipeline.orchestrator.oriane.fetch_content", fake_content)

    result = await run_flow(settings, FlowRequest(topic="makers", limit=2))
    scores = _scores(trace)
    fetch = next(child for child in trace.children if child.name == "oriane.fetch")
    assert result.degraded is True
    assert scores["execution_status"][0] == 1.0
    assert scores["degradation_status"][0] == 1.0
    assert scores["pipeline_success"][0] == 1.0
    assert all(update.get("level") != "ERROR" for update in fetch.updates)
    assert any(
        (update.get("metadata") or {}).get("execution_status") == "ok"
        and (update.get("metadata") or {}).get("degradation_status") == "fallback"
        for update in fetch.updates
    )
