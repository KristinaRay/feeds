import logging
import time
from typing import Any

import httpx

from app.api.schemas import ContentItem
from app.config import Settings
from app.observability import metrics
from app.observability.langfuse import finish_observation, observation

logger = logging.getLogger(__name__)


def _configured(settings: Settings) -> bool:
    return bool(settings.oriane_api_base_url and settings.oriane_api_key)


def _http_url(value: object) -> str | None:
    text = str(value or "").strip()
    if text.startswith("http://") or text.startswith("https://"):
        return text
    return None


def _row_tags(row: dict[str, Any]) -> list[str]:
    tags: list[str] = []
    for item in list(row.get("tags") or []) + list(row.get("hashtags") or []):
        if isinstance(item, dict):
            label = str(item.get("name") or item.get("tag") or "").strip()
        else:
            label = str(item).strip().lstrip("#")
        if label and label not in tags:
            tags.append(label)
    return tags


def _content_rows(data: dict[str, Any] | list[Any]) -> list[Any]:
    if isinstance(data, list):
        return data
    if not isinstance(data, dict):
        raise ValueError("oriane_content_payload")
    nested = data.get("data")
    if isinstance(nested, dict) and isinstance(nested.get("results"), list):
        return nested["results"]
    if isinstance(nested, list):
        return nested
    if isinstance(data.get("results"), list):
        return data["results"]
    items = data.get("items")
    return items if isinstance(items, list) else []


def _parse_items(data: dict[str, Any] | list[Any], limit: int) -> list[ContentItem]:
    items: list[ContentItem] = []
    for row in _content_rows(data)[:limit]:
        if not isinstance(row, dict):
            continue
        title = str(row.get("title") or "").strip()
        caption = str(
            row.get("caption") or row.get("subtitle") or row.get("description") or ""
        ).strip()
        platform = str(row.get("platform") or "")
        handle = str(row.get("profileHandle") or "")
        permalink = content_permalink(
            platform,
            str(row.get("platformId") or ""),
            handle=handle,
        )
        items.append(
            ContentItem(
                id=str(row.get("id") or len(items)),
                title=title or caption[:80] or "Untitled",
                subtitle=caption or row.get("subtitle") or row.get("description"),
                image_url=_http_url(
                    row.get("image_url")
                    or row.get("image")
                    or row.get("thumbnailMediaUrl")
                    or row.get("thumbnail_url")
                ),
                tags=_row_tags(row),
                url=permalink or _http_url(row.get("url") or row.get("link")),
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

    url = f"{base_url.rstrip('/')}/rest/contents/search"
    params: dict[str, str | int] = {
        "limit": max(1, min(limit, 100)),
        "projection": "basic",
        "sort": "viewsCount:desc",
    }
    try:
        with observation(
            settings,
            "oriane.fetch_content",
            as_type="tool",
            input={"topic": topic, "limit": limit},
        ) as obs:
            started = time.perf_counter()
            try:
                resp = await client.post(
                    url,
                    params=params,
                    json=build_contents_search_body(topic),
                    headers={"Authorization": f"Bearer {api_key}"},
                    timeout=max(settings.request_timeout_sec, 20.0),
                )
                resp.raise_for_status()
                items = _parse_items(resp.json(), limit)
            except Exception:
                finish_observation(obs, started=started)
                raise
            finish_observation(obs, started=started, output={"item_count": len(items)})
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
        block = data.get("data", data)
        if not isinstance(block, dict) or not isinstance(block.get("results"), list):
            raise ValueError("oriane_video_results")
        rows = block["results"]
        valid = [
            row
            for row in rows
            if isinstance(row, dict)
            and ((caption := row.get("caption")) is None or isinstance(caption, str))
        ]
        if rows and not valid:
            raise ValueError("oriane_video_rows")
        block["results"] = valid
        return data

    try:
        with observation(
            settings,
            "oriane.search_videos",
            as_type="tool",
            input={"topic": topic, "limit": limit, "projection": projection},
        ) as obs:
            started = time.perf_counter()
            used_projection = projection
            try:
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
                    metrics.UPSTREAM_ERRORS.labels(source="oriane_videos").inc()
                data["_projection_fallback"] = used_projection != projection
                raw_data = data.get("data")
                block: dict[str, Any] = raw_data if isinstance(raw_data, dict) else data
                results = block.get("results") or []
                finish_observation(
                    obs,
                    started=started,
                    output={
                        "video_count": len(results),
                        "projection": used_projection,
                    },
                )
                return data
            except Exception:
                finish_observation(obs, started=started)
                raise
    except Exception as exc:
        metrics.UPSTREAM_ERRORS.labels(source="oriane_videos").inc()
        logger.warning(
            "oriane_video_search_failed",
            extra={"extra_fields": {"error": str(exc), "topic": topic[:80]}},
        )
        raise
