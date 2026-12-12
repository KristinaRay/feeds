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
    assert set(result.degraded_sources) == {"mobbin", "oriane"}
    assert len(result.prototype.items) >= 1
    assert result.prototype.layout.pattern == "discovery_feed"
    assert "indie games" in result.prototype.hero_title.lower() or result.prototype.items


@pytest.mark.asyncio
async def test_flow_merges_fake_upstream(monkeypatch):
    from app.api.schemas import ContentItem, ReferenceLayout

    settings = Settings(
        mobbin_api_base_url="https://mobbin.test",
        mobbin_api_key="test",
        oriane_api_base_url="https://oriane.test",
        oriane_api_key="test",
        tavily_api_key=None,
        langfuse_public_key=None,
        langfuse_secret_key=None,
    )

    async def fake_ref(*_a, **_k):
        return ReferenceLayout(
            screen_id="scr-99",
            pattern="discovery_feed",
            title="Fake reference",
            columns=3,
            source="mobbin",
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

    monkeypatch.setattr("app.pipeline.orchestrator.mobbin.fetch_reference", fake_ref)
    monkeypatch.setattr("app.pipeline.orchestrator.oriane.fetch_content", fake_content)

    result = await run_flow(settings, FlowRequest(topic="makers", limit=2))
    assert result.degraded is False
    assert result.prototype.layout.columns == 3
    assert result.prototype.items[0].title == "Alex River picks"