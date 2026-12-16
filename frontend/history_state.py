"""Per-session review history. Only searches not saved by the API go to local JSON."""

import json
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from history_client import clear_remote_history, fetch_remote_history, fetch_remote_item

HISTORY_LIMIT = 15
# Streamlit runs sessions on separate threads in the same UI process.
_local_lock = threading.Lock()


def _entry(payload: dict, result: dict) -> dict:
    label = result.get("query_label") or payload.get("text") or payload.get("text_hint")
    return {
        "id": result.get("run_id") or uuid.uuid4().hex,
        "label": label or payload.get("url") or "Image search",
        "category": result.get("category") or payload.get("category"),
        "input_mode": payload.get("input_mode"),
        "question": payload.get("question") or "",
        "text": payload.get("text") or "",
        "url": payload.get("url") or "",
        "text_hint": payload.get("text_hint") or "",
        "searched_at": datetime.now(UTC).isoformat(),
        "result": result,
    }


def _timestamp(entry: dict) -> float:
    try:
        # Old JSON used local, naive timestamps; API metadata uses UTC.
        return datetime.fromisoformat(entry["searched_at"]).timestamp()
    except (KeyError, TypeError, ValueError, OSError, OverflowError):
        return 0


def _read_local(path: Path) -> dict[str, dict]:
    try:
        items = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(items, list):
        raise ValueError("Expected a list of searches")
    # Legacy files can also contain remote snapshots or metadata without a result.
    entries: dict[str, dict] = {}
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("result"), dict):
            continue
        run_id = item["result"].get("run_id") or item.get("id")
        if isinstance(run_id, str) and run_id:
            entries.setdefault(run_id, {**item, "id": run_id})
    return entries


def _write_local(path: Path, items: list[dict]) -> None:
    file = NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False)
    temporary = Path(file.name)
    try:
        with file:
            json.dump(items, file, ensure_ascii=False)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


class SearchHistory:
    def __init__(self, api_url: str, path: Path):
        self.api_url = api_url
        self.path = path
        self.active_id: str | None = None
        self.remote_available = False
        self.local_error = ""
        self.clear_error = ""
        self._remote: dict[str, dict] = {}
        self._local: dict[str, dict] = {}
        self._pending: dict[str, dict] = {}
        self._load_local()

    def _load_local(self) -> bool:
        try:
            self._local = _read_local(self.path)
        except (OSError, ValueError):
            self.local_error = "Could not read local history. New local searches are session-only."
            return False
        return True

    @property
    def items(self) -> list[dict]:
        # A full remote page must not evict the independent local fallback history.
        entries = self._remote | self._local | self._pending
        return sorted(entries.values(), key=_timestamp, reverse=True)

    def refresh(self) -> None:
        rows = fetch_remote_history(self.api_url, limit=HISTORY_LIMIT)
        self.remote_available = rows is not None
        if rows is None:
            return
        # Retain cached results only for IDs still on the current page.
        self._remote = {row["id"]: {**self._remote.get(row["id"], {}), **row} for row in rows}

    def remember(self, payload: dict, result: dict) -> None:
        entry = _entry(payload, result)
        run_id = entry["id"]
        self.active_id = run_id
        if result.get("history_saved") is True:
            self._remote.pop(run_id, None)
            self._remote = {run_id: entry, **self._remote}
            if len(self._remote) > HISTORY_LIMIT:
                self._remote.popitem()
            return

        self._pending[run_id] = entry
        with _local_lock:
            self._persist_pending()

    def _persist_pending(self) -> None:
        # Serialize the full read–merge–replace, not just the atomic rename.
        if not self._load_local():
            return
        entries = self._local | self._pending
        recent = sorted(entries.values(), key=_timestamp, reverse=True)[:HISTORY_LIMIT]
        try:
            _write_local(self.path, recent)
        except OSError:
            self.local_error = "Could not save local history. New searches are session-only."
            return
        self._local = {item["id"]: item for item in recent}
        self._pending.clear()
        self.local_error = ""

    def restore(self, item: dict) -> dict | None:
        run_id = item["id"]
        if not isinstance(item.get("result"), dict):
            fetched = fetch_remote_item(self.api_url, run_id)
            if not fetched:
                return None
            item.update(fetched)
        self.active_id = run_id
        return item["result"]

    def clear(self) -> bool:
        self.clear_error = ""
        if clear_remote_history(self.api_url) == "failed":
            self.clear_error = "Remote clear failed. Local searches were kept. Please try again."
            return False
        if self.active_id in self._remote:
            self.active_id = None
        self._remote.clear()
        try:
            with _local_lock:
                self.path.unlink(missing_ok=True)
        except OSError:
            self.local_error = "Could not clear local history. Try again."
            return False
        self._local.clear()
        self._pending.clear()
        self.active_id = None
        self.local_error = ""
        return True
