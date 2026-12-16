import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "frontend"))

from history_client import clear_remote_history, fetch_remote_history  # noqa: E402


def test_fetch_remote_history_returns_items(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/history/"
        assert request.url.params["limit"] == "15"
        assert request.url.params["include_result"] == "false"
        return httpx.Response(
            200,
            json={"items": [{"id": "run-1", "label": "North Pier Lodge"}, {"id": ""}]},
        )

    transport = httpx.MockTransport(handler)
    real_client = httpx.Client

    class _Client(real_client):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = transport
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", _Client)
    monkeypatch.setattr(httpx, "get", lambda *a, **k: _Client().get(*a, **k))
    items = fetch_remote_history("http://api.test", limit=15)
    assert items == [{"id": "run-1", "label": "North Pier Lodge"}]


def test_fetch_remote_history_unavailable(monkeypatch):
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"detail": "history_unavailable"})

    monkeypatch.setattr(
        httpx,
        "get",
        lambda *a, **k: httpx.Client(transport=httpx.MockTransport(handler)).get(*a, **k),
    )
    assert fetch_remote_history("http://api.test", limit=15) is None


def test_fetch_remote_history_invalid_json(monkeypatch):
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"not-json")

    monkeypatch.setattr(
        httpx,
        "get",
        lambda *a, **k: httpx.Client(transport=httpx.MockTransport(handler)).get(*a, **k),
    )
    assert fetch_remote_history("http://api.test", limit=15) is None


def test_clear_remote_history_swallows_errors(monkeypatch):
    def boom(*_a, **_k):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(httpx, "delete", boom)
    assert clear_remote_history("http://api.test") == "failed"


@pytest.mark.parametrize(
    ("status", "database", "expected"),
    [
        (200, None, "cleared"),
        (500, None, "failed"),
        (503, "disabled", "disabled"),
        (503, "unavailable", "failed"),
        (503, "ok", "failed"),
    ],
)
def test_clear_distinguishes_disabled_database_from_outage(monkeypatch, status, database, expected):
    def handler(request):
        if request.method == "DELETE":
            assert request.url.path == "/api/v1/history/"
            return httpx.Response(
                status, json={"deleted": 2} if status == 200 else {"detail": "history_unavailable"}
            )
        assert request.url.path == "/health"
        assert database is not None
        return httpx.Response(200, json={"database": database})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(httpx, "delete", client.delete)
        monkeypatch.setattr(httpx, "get", client.get)
        assert clear_remote_history("http://api.test/") == expected


@pytest.mark.parametrize(
    "body",
    [
        {"id": "wrong", "result": {"run_id": "wrong"}},
        {"id": "run-1"},
        {"id": "run-1", "result": None},
        None,
    ],
)
def test_restore_rejects_unknown_or_malformed_results(monkeypatch, body):
    from history_client import fetch_remote_item

    monkeypatch.setattr(httpx, "get", lambda *a, **k: httpx.Response(200, json=body))
    assert fetch_remote_item("http://api.test", "run-1") is None
