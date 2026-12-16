"""Search-history calls from Streamlit to the API, with a local fallback signal."""

from __future__ import annotations

from typing import Literal
from urllib.parse import quote

import httpx


def _get_json(url: str, timeout: float, **params: str | int) -> dict | None:
    try:
        resp = httpx.get(url, params=params, timeout=timeout)
        body = resp.json() if resp.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None
    return body if isinstance(body, dict) else None


def fetch_remote_history(api_url: str, *, limit: int, timeout: float = 5.0) -> list[dict] | None:
    body = _get_json(
        f"{api_url.rstrip('/')}/api/v1/history/", timeout, include_result="false", limit=limit
    )
    items = (body or {}).get("items")
    if not isinstance(items, list):
        return None
    return [
        item
        for item in items
        if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]
    ]


def fetch_remote_item(api_url: str, run_id: str, *, timeout: float = 5.0) -> dict | None:
    item = _get_json(
        f"{api_url.rstrip('/')}/api/v1/history/{quote(run_id, safe='')}", timeout, compact="true"
    )
    if not item or item.get("id") != run_id:
        return None
    result = item.get("result")
    if not isinstance(result, dict) or not result or result.get("run_id", run_id) != run_id:
        return None
    return item


def clear_remote_history(
    api_url: str, *, timeout: float = 5.0
) -> Literal["cleared", "disabled", "failed"]:
    base = api_url.rstrip("/")
    try:
        resp = httpx.delete(f"{base}/api/v1/history/", timeout=timeout)
    except httpx.HTTPError:
        return "failed"
    if resp.is_success:
        return "cleared"
    # The API returns 503 both for an outage and when no database is configured.
    if resp.status_code == 503:
        health = _get_json(f"{base}/health", timeout)
        if health and health.get("database") == "disabled":
            return "disabled"
    return "failed"
