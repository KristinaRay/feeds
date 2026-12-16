"""Optional search-history persistence for SQLite (tests) and Postgres (Compose)."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from threading import RLock
from time import monotonic
from typing import Any

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.pool import QueuePool

from app.api.review_views import DERIVED_FIELDS, restore_result
from app.api.schemas import ReviewFlowRequest, ReviewSummaryResponse
from app.config import Settings
from app.migrations import migrate
from app.observability import metrics

logger = logging.getLogger(__name__)

_DB_ERRORS = (SQLAlchemyError, OSError, RuntimeError, ValueError)
_WAIT_SECONDS = 3
_STATEMENT_SECONDS = 5
_MAX_BACKOFF = 30

_lock = RLock()
_engine: Engine | None = None
_url: str | None = None
_retry_at = 0.0
_delay = 1


def reset() -> None:
    global _engine, _url, _retry_at, _delay
    with _lock:
        if _engine is not None:
            _engine.dispose()
        _engine = _url = None
        _retry_at = 0.0
        _delay = 1


def status() -> str:
    with _lock:
        if not _url:
            return "disabled"
        return "ok" if _engine is not None else "unavailable"


def enabled() -> bool:
    return status() == "ok"


def settings_url_configured() -> bool:
    return status() != "disabled"


@contextmanager
def try_advisory_lock(key: int) -> Iterator[bool]:
    """Hold a session advisory lock. Yield False when it cannot be acquired."""
    engine = _ready_engine()
    if engine is None:
        yield False
        return
    conn = None
    try:
        conn = engine.connect()
        conn.execute(text("SELECT pg_advisory_lock(:key)"), {"key": key})
        conn.commit()
    except _DB_ERRORS:
        logger.warning("prompt_sync_lock_failed")
        if conn is None:
            _failed(engine)
        else:
            # A failed commit may still leave a session-level lock held.
            with suppress(*_DB_ERRORS):
                conn.invalidate()
            with suppress(*_DB_ERRORS):
                conn.close()
        yield False
        return
    try:
        yield True
    finally:
        try:
            conn.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
            conn.commit()
        except _DB_ERRORS:
            logger.warning("prompt_sync_unlock_failed")
            with suppress(*_DB_ERRORS):
                conn.invalidate()
        with suppress(*_DB_ERRORS):
            conn.close()


def _normalize_url(url: str) -> str:
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url.removeprefix("postgres://")
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url.removeprefix("postgresql://")
    return url


def _new_engine(url: str) -> Engine:
    kwargs: dict[str, Any] = {"pool_timeout": _WAIT_SECONDS, "pool_pre_ping": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": _WAIT_SECONDS}
        if make_url(url).database in (None, "", ":memory:"):
            # Share the in-memory database without simultaneous use of one connection.
            kwargs.update(poolclass=QueuePool, pool_size=1, max_overflow=0)
        engine = create_engine(url, **kwargs)

        @event.listens_for(engine, "before_cursor_execute")
        def set_deadline(conn, cursor, statement, parameters, context, executemany):
            deadline = monotonic() + _STATEMENT_SECONDS
            cursor.connection.set_progress_handler(lambda: monotonic() >= deadline, 1000)

        return engine
    if not url.startswith("postgresql"):
        raise ValueError("Unsupported history database")
    kwargs["connect_args"] = {
        "connect_timeout": _WAIT_SECONDS,
        "options": (
            f"-c statement_timeout={_STATEMENT_SECONDS * 1000} "
            f"-c lock_timeout={_WAIT_SECONDS * 1000}"
        ),
    }
    return create_engine(url, **kwargs)


def init(settings: Settings) -> str:
    global _url
    url = _normalize_url((settings.database_url or "").strip()) or None
    with _lock:
        if url != _url:
            reset()
            _url = url
        _ready_engine()
        return status()


def _failed(engine: Engine | None) -> None:
    """A late failure from an old pool must not retire a recovered pool."""
    global _engine, _retry_at, _delay
    with _lock:
        if engine is not _engine:
            return
        _engine = None
        _retry_at = monotonic() + _delay
        _delay = min(_delay * 2, _MAX_BACKOFF)
        if engine is not None:
            engine.dispose()


def _ready_engine() -> Engine | None:
    """Single-flight initialization; ordinary queries run outside this lock."""
    global _engine
    with _lock:
        if _engine is not None or not _url or monotonic() < _retry_at:
            return _engine
        candidate = None
        try:
            candidate = _new_engine(_url)
            migrate(candidate)
        except _DB_ERRORS as exc:
            _failed(None)
            if candidate is not None:
                candidate.dispose()
            logger.warning("history_store_init_failed: %s", type(exc).__name__)
            metrics.DB_ERRORS.labels(op="init").inc()
            return None
        _engine = candidate
        metrics.DB_OPS.labels(op="init", status="ok").inc()
        return _engine


@contextmanager
def _operation(op: str) -> Iterator[Engine]:
    global _delay
    engine = _ready_engine()
    if engine is None:
        raise RuntimeError("history_unavailable")
    try:
        yield engine
    except (*_DB_ERRORS, TypeError) as exc:
        if not isinstance(exc, (IntegrityError, ValueError, TypeError)):
            _failed(engine)
        logger.warning("history_store_%s_failed: %s", op, type(exc).__name__)
        metrics.DB_ERRORS.labels(op=op).inc()
        raise RuntimeError("history_unavailable") from exc
    with _lock:
        if engine is _engine:
            _delay = 1
    metrics.DB_OPS.labels(op=op, status="ok").inc()


def ping() -> str:
    with suppress(RuntimeError), _operation("ping") as engine, engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    return status()


def _strip_images(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _strip_images(item) for key, item in value.items() if key != "image_base64"}
    if isinstance(value, list):
        return [_strip_images(item) for item in value]
    return value


def _row_to_entry(row: Any, *, compact: bool = False) -> dict[str, Any]:
    mapping = row._mapping
    entry = {
        "id": mapping["id"],
        "label": mapping["label"],
        "category": mapping["category"],
        "input_mode": mapping["input_mode"],
        "question": mapping["question"] or "",
        "text": mapping["query_text"] or "",
        "url": mapping["url"] or "",
        "text_hint": mapping["text_hint"] or "",
        "searched_at": mapping["created_at"],
        "session_id": mapping["session_id"],
    }
    if "result_json" in mapping:
        payload = json.loads(mapping["result_json"])
        if compact:
            for key in DERIVED_FIELDS:
                payload.pop(key, None)
        elif not DERIVED_FIELDS.issubset(payload):
            payload = restore_result(payload)
        entry["result"] = payload
    return entry


def save_run(req: ReviewFlowRequest, result: ReviewSummaryResponse) -> str | None:
    with suppress(RuntimeError), _operation("insert") as engine:
        payload = _strip_images(result.model_dump(mode="json", exclude=DERIVED_FIELDS))
        payload["history_saved"] = True
        label = (result.query_label or req.text or req.text_hint or req.url or "Image search")[:200]
        result_json = json.dumps(payload, default=str, separators=(",", ":"))
        with engine.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO search_runs (
                        id, created_at, session_id, label, category, input_mode,
                        question, query_text, url, text_hint, degraded, latency_ms, result_json
                    ) VALUES (
                        :id, :created_at, :session_id, :label, :category, :input_mode,
                        :question, :query_text, :url, :text_hint, :degraded,
                        :latency_ms, :result_json
                    )
                    """
                ),
                {
                    "id": result.run_id,
                    "created_at": datetime.now(UTC).isoformat(timespec="microseconds"),
                    "session_id": req.session_id,
                    "label": label,
                    "category": result.category.value if result.category is not None else None,
                    "input_mode": req.input_mode.value,
                    "question": req.question or "",
                    "query_text": req.text or "",
                    "url": req.url or "",
                    "text_hint": req.text_hint or "",
                    "degraded": 1 if result.degraded else 0,
                    "latency_ms": result.latency_ms,
                    "result_json": result_json,
                },
            )
        return result.run_id
    return None


def list_runs(
    *, limit: int, session_id: str | None = None, include_result: bool = True
) -> list[dict[str, Any]]:
    columns = (
        "id, created_at, session_id, label, category, input_mode, "
        "question, query_text, url, text_hint"
    )
    if include_result:
        columns += ", result_json"
    sql = f"SELECT {columns} FROM search_runs"
    params: dict[str, Any] = {"limit": limit}
    if session_id:
        sql += " WHERE session_id = :session_id"
        params["session_id"] = session_id
    sql += " ORDER BY created_at DESC, id DESC LIMIT :limit"
    with _operation("list") as engine:
        with engine.connect() as conn:
            rows = conn.execute(text(sql), params).fetchall()
        return [_row_to_entry(row) for row in rows]


def get_run(run_id: str, *, compact: bool = False) -> dict[str, Any] | None:
    with _operation("get") as engine:
        with engine.connect() as conn:
            row = conn.execute(
                text("SELECT * FROM search_runs WHERE id = :id"),
                {"id": run_id},
            ).fetchone()
        return _row_to_entry(row, compact=compact) if row is not None else None


def delete_run(run_id: str) -> bool:
    with _operation("delete") as engine, engine.begin() as conn:
        result = conn.execute(
            text("DELETE FROM search_runs WHERE id = :id"),
            {"id": run_id},
        )
        return bool(result.rowcount)


def clear_runs() -> int:
    with _operation("clear") as engine, engine.begin() as conn:
        result = conn.execute(text("DELETE FROM search_runs"))
        return int(result.rowcount or 0)
