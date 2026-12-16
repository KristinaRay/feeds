"""Upload code prompts to Langfuse without dropping a working cache."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.config import Settings
from app.observability.langfuse import get_langfuse
from app.prompts import PROMPTS
from app.store import try_advisory_lock

logger = logging.getLogger(__name__)

LOCK_KEY = 748204631159

_cache: dict[str, CachedPrompt] = {}
_thread_lock = threading.Lock()


@dataclass(frozen=True)
class CachedPrompt:
    client: Any
    version: int
    synced_at: str


class _FetchFailed(Exception):
    pass


def clear_prompt_cache() -> None:
    _cache.clear()


def prompt_generation_fields(settings: Settings, name: str) -> tuple[dict[str, Any], Any | None]:
    """Metadata for the prompt object actually linked, plus that object."""
    meta: dict[str, Any] = {
        "release": settings.langfuse_release,
        "prompt_name": name,
    }
    cached = _cache.get(name)
    if cached is None:
        return meta, None
    meta["prompt_version"] = cached.version
    meta["prompt_synced_at"] = cached.synced_at
    return meta, cached.client


def sync_prompts(settings: Settings) -> None:
    if not settings.langfuse_prompt_sync:
        return
    if not (settings.langfuse_public_key and settings.langfuse_secret_key):
        return
    if _uses_postgres(settings):
        with try_advisory_lock(LOCK_KEY) as held:
            if not held:
                logger.warning("prompt_sync_skipped")
                return
            _sync_all(settings)
        return
    with _thread_lock:
        _sync_all(settings)


def _uses_postgres(settings: Settings) -> bool:
    url = (settings.database_url or "").strip().lower()
    return url.startswith("postgres")


def _sync_all(settings: Settings) -> None:
    client = get_langfuse(settings)
    if client is None:
        return
    for name, text in PROMPTS.items():
        _sync_one(client, name, text)


def _sync_one(client: Any, name: str, text: str) -> None:
    try:
        if _cache_if_current(client, name, text):
            return
    except _FetchFailed as exc:
        logger.warning(
            "prompt_sync_fetch_failed",
            extra={"extra_fields": {"prompt": name, "error": str(exc)}},
        )
        return
    try:
        client.create_prompt(name=name, prompt=text, labels=["production"], type="text")
    except Exception as exc:  # noqa: BLE001 - isolate SDK failures per prompt
        if _is_conflict(exc):
            _accept_refetch(client, name, text)
            return
        logger.warning(
            "prompt_sync_create_failed",
            extra={"extra_fields": {"prompt": name, "error": str(exc)}},
        )
        return
    _accept_refetch(client, name, text)


def _accept_refetch(client: Any, name: str, text: str) -> None:
    try:
        if _cache_if_current(client, name, text):
            return
    except _FetchFailed as exc:
        logger.warning(
            "prompt_sync_refetch_failed",
            extra={"extra_fields": {"prompt": name, "error": str(exc)}},
        )
        return
    logger.warning(
        "prompt_sync_mismatch",
        extra={"extra_fields": {"prompt": name}},
    )


def _cache_if_current(client: Any, name: str, text: str) -> bool:
    try:
        prompt = client.get_prompt(
            name,
            label="production",
            type="text",
            cache_ttl_seconds=0,
            max_retries=0,
        )
    except Exception as exc:
        if _is_missing(exc):
            return False
        raise _FetchFailed(str(exc)) from exc

    try:
        if getattr(prompt, "prompt", None) != text:
            return False
        version = getattr(prompt, "version", None)
    except Exception as exc:
        raise _FetchFailed(str(exc)) from exc
    if not isinstance(version, int):
        raise _FetchFailed("unreadable prompt version")
    _cache[name] = CachedPrompt(
        client=prompt,
        version=version,
        synced_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    logger.info(
        "prompt_synced",
        extra={"extra_fields": {"prompt": name, "version": version}},
    )
    return True


def _status(exc: BaseException) -> int | None:
    code = getattr(exc, "status_code", None)
    return code if isinstance(code, int) else None


def _is_missing(exc: BaseException) -> bool:
    if _status(exc) == 404:
        return True
    return "notfound" in type(exc).__name__.lower() or "not found" in str(exc).lower()


def _is_conflict(exc: BaseException) -> bool:
    if _status(exc) == 409:
        return True
    name = type(exc).__name__.lower()
    if "conflict" in name:
        return True
    text = str(exc).lower()
    return "already exists" in text or "conflict" in text
