import logging
from typing import Any

import httpx

from app.config import Settings
from app.observability import metrics

logger = logging.getLogger(__name__)

VIDEO_HOSTS = ("youtube.com", "youtu.be", "vimeo.com", "tiktok.com", "dailymotion.com")


def classify_url(url: str) -> str:
    lower = (url or "").lower()
    if any(host in lower for host in VIDEO_HOSTS):
        return "video"
    return "text"


async def search(
    settings: Settings,
    client: httpx.AsyncClient,
    *,
    query: str,
    max_results: int = 8,
) -> dict[str, Any]:
    if not settings.tavily_api_key:
        raise RuntimeError("tavily_unconfigured")

    url = f"{settings.tavily_api_base_url.rstrip('/')}/search"
    payload = {
        "api_key": settings.tavily_api_key,
        "query": query,
        "search_depth": "advanced",
        "include_answer": True,
        "max_results": max_results,
    }
    try:
        resp = await client.post(url, json=payload, timeout=settings.request_timeout_sec)
        resp.raise_for_status()
        return resp.json()
    except Exception as exc:
        metrics.UPSTREAM_ERRORS.labels(source="tavily").inc()
        logger.warning(
            "tavily_search_failed",
            extra={"extra_fields": {"error": str(exc), "query": query[:120]}},
        )
        raise