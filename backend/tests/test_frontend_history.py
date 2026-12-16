"""Exercise the same history state across reruns, with no real backend or local data."""

import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "frontend"))

API = "http://api.test"
PAYLOAD = {"input_mode": "text", "text": "North Pier Lodge", "question": "Is it quiet?"}


@pytest.fixture
def history(monkeypatch, tmp_path):
    from history_state import SearchHistory

    monkeypatch.setattr(httpx, "get", lambda *a, **k: httpx.Response(503))
    monkeypatch.setattr(httpx, "delete", lambda *a, **k: httpx.Response(503))
    return SearchHistory(API, tmp_path / "history.json")


def test_local_search_survives_full_remote_recovery_and_restart(history, monkeypatch, tmp_path):
    from history_state import SearchHistory

    history.refresh()
    result = {"run_id": "local", "history_saved": False}
    history.remember(PAYLOAD, result)
    history.remember(PAYLOAD, result)
    assert history.active_id == "local"
    remote = [{"id": str(i), "label": "North Pier Lodge"} for i in range(15)]
    remote.append(remote[0])
    monkeypatch.setattr(httpx, "get", lambda *a, **k: httpx.Response(200, json={"items": remote}))
    for current in (history, SearchHistory(API, tmp_path / "history.json")):
        current.refresh()
        ids = [item["id"] for item in current.items]
        assert len(set(ids)) == len(ids)
        assert "0" in ids and "local" in ids
        local = next(item for item in current.items if item["id"] == "local")
        assert current.restore(local) == result
        assert current.active_id == "local"
    saved = json.loads((tmp_path / "history.json").read_text())
    assert [item["id"] for item in saved] == ["local"]


def test_saved_search_reuses_run_id_and_cached_result(history, monkeypatch, tmp_path):
    result = {"run_id": "one", "history_saved": True}
    history.remember(PAYLOAD, result)
    assert history.active_id == "one"
    assert history.items[0]["id"] == "one"
    assert not (tmp_path / "history.json").exists()

    def handler(request):
        assert request.url.path == "/api/v1/history/"
        return httpx.Response(200, json={"items": [{"id": "one"}, {"id": "two"}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(httpx, "get", client.get)
        history.refresh()
        assert len(history.items) == 2
        assert history.restore(history.items[0]) == result
    monkeypatch.setattr(httpx, "get", lambda *a, **k: httpx.Response(404))
    assert history.restore(history.items[1]) is None
    assert history.active_id == "one"
    history.refresh()
    assert history.restore(history.items[0]) == result


def test_new_search_keeps_remote_cache_bounded_without_evicting_local(history, monkeypatch):
    history.remember(PAYLOAD, {"run_id": "local", "history_saved": False})
    rows = [{"id": str(i)} for i in range(15)]
    monkeypatch.setattr(httpx, "get", lambda *a, **k: httpx.Response(200, json={"items": rows}))
    history.refresh()
    history.remember(PAYLOAD, {"run_id": "new", "history_saved": True})
    assert len(history.items) == 16
    assert [item["id"] for item in history.items[:2]] == ["new", "local"]


def test_uncached_restore_fetches_compact_item_once(history, monkeypatch):
    requests = []
    result = {"run_id": "one", "sources": []}

    def handler(request):
        requests.append(request.url.path)
        if request.url.path == "/api/v1/history/":
            return httpx.Response(200, json={"items": [{"id": "one"}]})
        assert request.url.path == "/api/v1/history/one"
        assert request.url.params["compact"] == "true"
        return httpx.Response(200, json={"id": "one", "result": result})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(httpx, "get", client.get)
        for _ in range(2):
            history.refresh()
            assert history.restore(history.items[0]) == result
            assert history.active_id == "one"
    assert requests.count("/api/v1/history/one") == 1


def test_atomic_write_failure_retains_disk_and_session_results(history, tmp_path, monkeypatch):
    history.remember(PAYLOAD, {"run_id": "first", "history_saved": False})
    path = tmp_path / "history.json"
    original = path.read_bytes()

    def fail(*args, **kwargs):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", fail)
        history.remember(PAYLOAD, {"run_id": "second", "history_saved": False})
        history.refresh()
        assert path.read_bytes() == original
        assert list(tmp_path.iterdir()) == [path]
        assert history.local_error
        assert {item["id"] for item in history.items} == {"first", "second"}
    history.remember(PAYLOAD, {"run_id": "third", "history_saved": False})
    assert {item["id"] for item in json.loads(path.read_text())} == {"first", "second", "third"}
    assert not history.local_error


def test_overlapping_session_saves_preserve_both_runs(history, tmp_path, monkeypatch):
    import history_state

    path = tmp_path / "history.json"
    other = history_state.SearchHistory(API, path)
    first_ready = threading.Event()
    second_written = threading.Event()
    write = history_state._write_local

    def overlap(target, entries):
        if entries[0]["id"] == "first":
            first_ready.set()
            second_written.wait(timeout=0.2)
        write(target, entries)
        if entries[0]["id"] == "second":
            second_written.set()

    monkeypatch.setattr(history_state, "_write_local", overlap)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(history.remember, PAYLOAD, {"run_id": "first"})
        assert first_ready.wait(timeout=2)
        other.remember(PAYLOAD, {"run_id": "second"})
        first.result(timeout=2)
    assert {entry["id"] for entry in json.loads(path.read_text())} == {"first", "second"}


def test_clear_preserves_local_on_outage_but_works_when_disabled(history, monkeypatch, tmp_path):
    history.remember(PAYLOAD, {"run_id": "local", "history_saved": False})
    path = tmp_path / "history.json"
    assert not history.clear()
    assert path.exists() and history.items and history.active_id == "local"
    monkeypatch.setattr(
        httpx, "delete", lambda *a, **k: httpx.Response(503, json={"detail": "history_unavailable"})
    )
    monkeypatch.setattr(
        httpx, "get", lambda *a, **k: httpx.Response(200, json={"database": "disabled"})
    )
    assert history.clear()
    assert not history.items and history.active_id is None
    assert not path.exists() or json.loads(path.read_text()) == []


def test_local_clear_failure_does_not_report_success(history, monkeypatch):
    history.remember(PAYLOAD, {"run_id": "local", "history_saved": False})
    history.remember(PAYLOAD, {"run_id": "remote", "history_saved": True})
    monkeypatch.setattr(httpx, "delete", lambda *a, **k: httpx.Response(200, json={"deleted": 1}))

    def denied(*args, **kwargs):
        raise PermissionError("read only")

    monkeypatch.setattr(Path, "unlink", denied)
    assert not history.clear()
    assert history.local_error and history.items
    assert history.active_id is None
    assert [item["id"] for item in history.items] == ["local"]
