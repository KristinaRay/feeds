"""Test harness: no network, no repo `.env`, no install bootstrap (keeps CI under timeout)."""

from __future__ import annotations

import os

# Must be set before any `app.*` import so Settings skips `.env` files.
os.environ["PROOFLY_TEST"] = "1"

from collections.abc import Generator

import pytest

from app.config import Settings, get_settings


@pytest.fixture
def unconfigured_settings() -> Settings:
    return Settings(
        oriane_api_base_url=None,
        oriane_api_key=None,
        tavily_api_key=None,
        nebius_api_key=None,
        nebius_research_model=None,
        langfuse_public_key=None,
        langfuse_secret_key=None,
    )


@pytest.fixture(autouse=True)
def _isolate_upstream_keys(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    get_settings.cache_clear()
    for key in (
        "ORIANE_API_KEY",
        "TAVILY_API_KEY",
        "NEBIUS_API_KEY",
        "NEBIUS_BASE_URL",
        "NEBIUS_VISION_MODEL",
        "NEBIUS_RESEARCH_MODEL",
        "GOOGLE_MAPS_API_KEY",
        "ORIANE_API_BASE_URL",
        "LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_SECRET_KEY",
        "DATABASE_URL",
    ):
        monkeypatch.delenv(key, raising=False)
        monkeypatch.setenv(key, "")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
