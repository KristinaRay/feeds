import logging
import time
from typing import Any

import httpx

from app.config import Settings
from app.observability import metrics
from app.observability.langfuse import finish_observation, observation

logger = logging.getLogger(__name__)

VIDEO_HOSTS = ("youtube.com", "youtu.be", "vimeo.com", "tiktok.com", "dailymotion.com")


def classify_url(url: str) -> str:
    lower = (url or "").lower()
    if any(host in lower for host in VIDEO_HOSTS):
        return "video"
    return "text"


def build_search_payload(query: str, *, max_results: int, api_key: str) -> dict[str, Any]:
    return {
        "api_key": api_key,
        "query": query,
        "search_depth": "advanced",
        "include_answer": True,
        "max_results": max_results,
        "include_images": True,
        "include_image_descriptions": True,
        "include_favicon": True,
        "include_published_date": True,
        "include_raw_content": False,
    }


async def search(
    settings: Settings,
    client: httpx.AsyncClient,
    *,
    query: str,
    max_results: int = 8,
    topic: str | None = None,
) -> dict[str, Any]:
    if not settings.tavily_api_key:
        raise RuntimeError("tavily_unconfigured")

    url = f"{settings.tavily_api_base_url.rstrip('/')}/search"
    payload = build_search_payload(
        query, max_results=max_results, api_key=settings.tavily_api_key or ""
    )
    if topic:
        payload["topic"] = topic
    try:
        with observation(
            settings,
            "tavily.search",
            as_type="tool",
            input={"query": query, "max_results": max_results},
        ) as obs:
            started = time.perf_counter()
            timeout = max(float(settings.request_timeout_sec), 25.0)
            try:
                resp = await client.post(url, json=payload, timeout=timeout)
                resp.raise_for_status()
                data = resp.json()
                if not isinstance(data, dict) or not isinstance(data.get("results", []), list):
                    raise ValueError("tavily_search_payload")
                rows = data.get("results", [])
                valid = [
                    row for row in rows
                    if isinstance(row, dict)
                    and all(
                        row.get(key) is None or isinstance(row[key], str)
                        for key in ("content", "snippet")
                    )
                ]
                if rows and not valid:
                    raise ValueError("tavily_search_rows")
                data["results"] = valid
            except Exception:
                finish_observation(obs, started=started)
                raise
            results = data.get("results") or []
            answer = str(data.get("answer") or "")
            try:
                finish_observation(
                    obs,
                    started=started,
                    output={
                        "answer": answer[:500] if answer else None,
                        "result_count": len(results),
                    },
                )
                if answer:
                    with observation(
                        settings,
                        "tavily.answer",
                        as_type="generation",
                        model="tavily-search",
                        input={"query": query},
                        metadata={"provider": "tavily"},
                    ) as gen:
                        gen.update(output=answer)
            except (AttributeError, TypeError, ValueError):
                pass
            return data
    except Exception as exc:
        metrics.UPSTREAM_ERRORS.labels(source="tavily").inc()
        logger.warning(
            "tavily_search_failed",
            extra={"extra_fields": {"error": str(exc), "query": query[:120]}},
        )
        raise
