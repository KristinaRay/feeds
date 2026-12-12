import logging
from typing import Any

import httpx

from app.api.schemas import ReferenceLayout
from app.config import Settings
from app.observability import metrics

logger = logging.getLogger(__name__)


def _configured(settings: Settings) -> bool:
    return bool(settings.mobbin_api_base_url and settings.mobbin_api_key)


def _parse_reference(data: dict[str, Any], screen_id: str | None, topic: str) -> ReferenceLayout:
    screen = data.get("screen") or data
    return ReferenceLayout(
        screen_id=str(screen.get("id") or screen_id or "unknown"),
        pattern=str(screen.get("pattern") or screen.get("type") or "discovery_feed"),
        title=str(screen.get("title") or f"Reference for {topic}"),
        columns=int(screen.get("columns") or 2),
        show_hero=bool(screen.get("show_hero", True)),
        accent_color=str(screen.get("accent_color") or "#5B5FEA"),
        source="mobbin",
    )


async def fetch_reference(
    settings: Settings,
    client: httpx.AsyncClient,
    *,
    topic: str,
    screen_id: str | None,
) -> ReferenceLayout:
    if not _configured(settings):
        raise RuntimeError("mobbin_unconfigured")

    base_url = settings.mobbin_api_base_url
    api_key = settings.mobbin_api_key
    if base_url is None or api_key is None:
        raise RuntimeError("mobbin_unconfigured")

    path = f"/screens/{screen_id}" if screen_id else "/screens/search"
    url = f"{base_url.rstrip('/')}{path}"
    params: dict[str, str | int] | None = None
    if not screen_id:
        params = {"q": topic, "limit": 1}

    try:
        resp = await client.get(
            url,
            params=params,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=settings.request_timeout_sec,
        )
        resp.raise_for_status()
        body = resp.json()
        row = body.get("data") or body
        if isinstance(row, list):
            row = row[0] if row else {}
        return _parse_reference(row if isinstance(row, dict) else {}, screen_id, topic)
    except Exception as exc:
        metrics.UPSTREAM_ERRORS.labels(source="mobbin").inc()
        logger.warning("mobbin_fetch_failed", extra={"extra_fields": {"error": str(exc)}})
        raise