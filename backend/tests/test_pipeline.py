import pytest

from app.api.schemas import FlowRequest
from app.config import Settings
from app.pipeline.orchestrator import run_flow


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
