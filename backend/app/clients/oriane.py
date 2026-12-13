import logging
from typing import Any

import httpx

from app.api.schemas import ContentItem
from app.config import Settings
from app.observability import metrics
from app.observability.langfuse import observation

logger = logging.getLogger(__name__)


def _configured(settings: Settings) -> bool:
    return bool(settings.oriane_api_base_url and settings.oriane_api_key)


def _parse_items(data: dict[str, Any] | list[Any], limit: int) -> list[ContentItem]:
    rows = data if isinstance(data, list) else (data.get("items") or data.get("data") or [])
    items: list[ContentItem] = []
    for row in rows[:limit]:
        if not isinstance(row, dict):
            continue
        items.append(
            ContentItem(
                id=str(row.get("id") or len(items)),
                title=str(row.get("title") or "Untitled"),
                subtitle=row.get("subtitle") or row.get("description"),
                image_url=row.get("image_url") or row.get("image"),
                tags=list(row.get("tags") or []),
                url=row.get("url") or row.get("link"),
                source="oriane",
            )
        )
    return items


def build_contents_search_body(topic: str) -> dict[str, Any]:
    """Oriane REST body for social video search (POST /rest/contents/search)."""
    topic = topic.strip()
    values = [topic]
    if topic and "review" not in topic.lower():
        values.append(f"{topic} review")
    return {
        "operator": "and",
        "filters": {
            "format": {"includes": ["video"]},
            "caption": {
                "includesFuzzy": {
                    "values": values[:5],
                    "operator": "or",
                },
            },
        },
    }


def content_permalink(
    platform: str,
    platform_id: str,
    *,
    handle: str | None = None,
) -> str | None:
    plat = platform.lower()
    handle_clean = (handle or "").lstrip("@")
    pid = str(platform_id).strip()
    if not pid:
        return None
    if plat == "youtube":
        return f"https://www.youtube.com/watch?v={pid}"
    if plat == "tiktok" and handle_clean:
        return f"https://www.tiktok.com/@{handle_clean}/video/{pid}"
    if plat == "instagram":
        return f"https://www.instagram.com/reel/{pid}/"
    return None


async def fetch_content(
    settings: Settings,
    client: httpx.AsyncClient,
    *,
    topic: str,
    limit: int,
) -> list[ContentItem]:
    if not _configured(settings):
        raise RuntimeError("oriane_unconfigured")

    base_url = settings.oriane_api_base_url
    api_key = settings.oriane_api_key
    if base_url is None or api_key is None:
        raise RuntimeError("oriane_unconfigured")

    url = f"{base_url.rstrip('/')}/content/search"
    try:
        with observation(
            settings,
            "oriane.fetch_content",
            as_type="tool",
            input={"topic": topic, "limit": limit},
        ) as obs:
            resp = await client.get(
                url,
                params={"q": topic, "limit": limit},
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=settings.request_timeout_sec,
            )
            resp.raise_for_status()
            items = _parse_items(resp.json(), limit)
            try:
                obs.update(output={"item_count": len(items)})
            except (AttributeError, TypeError, ValueError):
                pass
            return items
    except Exception as exc:
        metrics.UPSTREAM_ERRORS.labels(source="oriane").inc()
        logger.warning("oriane_fetch_failed", extra={"extra_fields": {"error": str(exc)}})
        raise


async def search_videos(
    settings: Settings,
    client: httpx.AsyncClient,
    *,
    topic: str,
    limit: int,
    projection: str = "basic",
) -> dict[str, Any]:
    """Indexed social videos (Instagram, TikTok, YouTube) via Oriane contents search."""
    empty: dict[str, Any] = {"data": {"results": []}}
    if not _configured(settings):
        return empty

    base_url = settings.oriane_api_base_url
    api_key = settings.oriane_api_key
    if base_url is None or api_key is None:
        return empty

    url = f"{base_url.rstrip('/')}/rest/contents/search"
    params: dict[str, str | int] = {
        "limit": max(1, min(limit, 100)),
        "projection": projection,
        "sort": "viewsCount:desc",
    }
    body = build_contents_search_body(topic)
    timeout = max(settings.request_timeout_sec, 20.0)

    async def _request(projection_name: str) -> dict[str, Any]:
        params["projection"] = projection_name
        resp = await client.post(
            url,
            params=params,
            json=body,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict):
            raise ValueError("oriane_video_payload")
        return data

    try:
        with observation(
            settings,
            "oriane.search_videos",
            as_type="tool",
            input={"topic": topic, "limit": limit, "projection": projection},
        ) as obs:
            used_projection = projection
            try:
                data = await _request(projection)
            except (httpx.HTTPError, ValueError, TypeError) as exc:
                if projection == "basic":
                    raise
                logger.warning(
                    "oriane_video_projection_fallback",
                    extra={
                        "extra_fields": {
                            "error": str(exc),
                            "projection": projection,
                            "topic": topic[:80],
                        }
                    },
                )
                used_projection = "basic"
                data = await _request("basic")
            raw_data = data.get("data")
            block: dict[str, Any] = raw_data if isinstance(raw_data, dict) else data
            results = block.get("results") or []
            try:
                obs.update(
                    output={
                        "video_count": len(results),
                        "projection": used_projection,
                    }
                )
            except (AttributeError, TypeError, ValueError):
                pass
            return data
    except Exception as exc:
        metrics.UPSTREAM_ERRORS.labels(source="oriane_videos").inc()
        logger.warning(
            "oriane_video_search_failed",
            extra={"extra_fields": {"error": str(exc), "topic": topic[:80]}},
        )
        raise
