from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import MagicMock, Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import SQLAlchemyError

from app import migrations, store
from app.config import Settings
from app.main import app


@pytest.fixture(autouse=True)
def isolated_store():
    store.reset()
    yield
    store.reset()


@pytest.fixture
def database(tmp_path):
    return Settings(database_url=f"sqlite:///{tmp_path / 'history.db'}")


def test_http_recovers_failed_init_with_capped_backoff(database, monkeypatch):
    now = 0.0
    monkeypatch.setattr(store, "monotonic", lambda: now)
    factory = Mock(side_effect=OSError("offline"))
    monkeypatch.setattr(store, "create_engine", factory)
    assert store.init(database) == "unavailable"
    assert store.settings_url_configured()
    client = TestClient(app)
    for attempts, delay in enumerate((1, 2, 4, 8, 16, 30, 30), start=1):
        now += delay - 0.1
        assert client.get("/api/v1/history/").status_code == 503
        assert factory.call_count == attempts
        now += 0.1
        if attempts == 7:
            factory.side_effect = create_engine
        response = client.get("/api/v1/history/")
        assert factory.call_count == attempts + 1
    assert response.json() == {"items": []}
    assert store.enabled()


def test_single_flight_recovery_after_query_failure(database, monkeypatch):
    now = 0.0
    monkeypatch.setattr(store, "monotonic", lambda: now)
    assert store.init(database) == "ok"
    assert store._engine is not None
    monkeypatch.setattr(store._engine, "connect", Mock(side_effect=OSError("disconnected")))
    with pytest.raises(RuntimeError, match="history_unavailable"):
        store.list_runs(limit=1)
    assert store.status() == "unavailable"
    factory = Mock(wraps=create_engine)
    monkeypatch.setattr(store, "create_engine", factory)
    with pytest.raises(RuntimeError, match="history_unavailable"):
        store.clear_runs()
    factory.assert_not_called()
    now += 1.0
    start = Barrier(8)

    def read(_):
        start.wait(timeout=5)
        return store.get_run("missing")

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(read, range(8))) == [None] * 8
    factory.assert_called_once()
    assert store.status() == "ok"


def test_postgres_timeouts_without_connecting(monkeypatch):
    factory = Mock(side_effect=OSError("no live connections"))
    monkeypatch.setattr(store, "create_engine", factory)
    assert store.init(Settings(database_url="postgres://db/proofly")) == "unavailable"
    assert factory.call_args.args == ("postgresql+psycopg://db/proofly",)
    kwargs = factory.call_args.kwargs
    assert 0 < kwargs["pool_timeout"] <= 5
    assert 0 < kwargs["connect_args"]["connect_timeout"] <= 5
    assert "statement_timeout=" in kwargs["connect_args"]["options"]
    assert "lock_timeout=" in kwargs["connect_args"]["options"]


def test_sqlite_bounds_lock_pool_and_statement_waits(database, monkeypatch):
    assert store.init(database) == "ok"
    engine = store._engine
    assert engine is not None
    assert 0 < engine.pool.timeout() <= 5
    with engine.connect() as conn:
        assert 0 < conn.exec_driver_sql("PRAGMA busy_timeout").scalar_one() <= 5000
        clock = iter((0, 60))
        monkeypatch.setattr(store, "monotonic", lambda: next(clock, 60))
        with pytest.raises(SQLAlchemyError, match="interrupted"):
            conn.exec_driver_sql(
                "WITH RECURSIVE seq(x) AS (VALUES (1) UNION ALL "
                "SELECT x+1 FROM seq WHERE x<100000) SELECT sum(x) FROM seq"
            )


@pytest.mark.parametrize("error", [OSError, SQLAlchemyError, RuntimeError])
def test_prompt_lock_connect_failure_is_optional(database, monkeypatch, error):
    assert store.init(database) == "ok"
    monkeypatch.setattr(store._engine, "connect", Mock(side_effect=error("disconnected")))
    with store.try_advisory_lock(123) as held:
        assert held is False


def test_uncertain_lock_acquisition_discards_connection(database, monkeypatch):
    assert store.init(database) == "ok"
    conn = Mock()
    conn.commit.side_effect = SQLAlchemyError("commit failed after acquiring session lock")
    monkeypatch.setattr(store._engine, "connect", lambda: conn)
    with store.try_advisory_lock(123) as held:
        assert held is False
    conn.invalidate.assert_called_once()
    conn.close.assert_called_once()


def test_failed_unlock_discards_session_and_preserves_body_error(database, monkeypatch):
    assert store.init(database) == "ok"
    conn = Mock()

    def execute(statement, *args):
        if "pg_advisory_unlock" in str(statement):
            raise SQLAlchemyError("unlock failed")

    conn.execute.side_effect = execute
    monkeypatch.setattr(store._engine, "connect", lambda: conn)
    with pytest.raises(ValueError, match="prompt error"):
        with store.try_advisory_lock(123) as held:
            assert held
            raise ValueError("prompt error")
    conn.invalidate.assert_called_once()
    conn.close.assert_called_once()


def test_postgres_migration_locks_transaction_before_ddl():
    engine = MagicMock()
    engine.dialect.name = "postgresql"
    conn = engine.begin.return_value.__enter__.return_value
    migrations.migrate(engine)
    statements = [str(call.args[0]) for call in conn.execute.call_args_list]
    assert "pg_advisory_xact_lock" in statements[0]
    assert "CREATE TABLE IF NOT EXISTS schema_migrations" in statements[1]
    assert "INSERT INTO schema_migrations" in statements[-1]


def test_concurrent_migration_adopts_existing_rows(database):
    engine = create_engine(database.database_url)
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE search_runs (id TEXT PRIMARY KEY, created_at TEXT, session_id TEXT, "
            "result_json TEXT)"
        )
        conn.exec_driver_sql("INSERT INTO search_runs VALUES ('old', '2025', NULL, '{}')")

    def initialize(_):
        worker = create_engine(database.database_url)
        try:
            migrations.migrate(worker)
        finally:
            worker.dispose()

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(initialize, range(6)))
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT id FROM search_runs").scalar_one() == "old"
        assert conn.exec_driver_sql("SELECT version FROM schema_migrations").scalars().all() == [1]
        assert len(inspect(conn).get_indexes("search_runs")) == 2
    engine.dispose()


def test_failed_migration_rolls_back_ddl_and_version(database, monkeypatch):
    engine = create_engine(database.database_url)
    migrations.migrate(engine)
    broken = (2, ("CREATE TABLE partial (id TEXT)", "INSERT INTO missing VALUES (1)"))
    monkeypatch.setattr(migrations, "MIGRATIONS", (*migrations.MIGRATIONS, broken))
    with pytest.raises(SQLAlchemyError):
        migrations.migrate(engine)
    with engine.connect() as conn:
        assert not inspect(conn).has_table("partial")
        assert conn.execute(text("SELECT version FROM schema_migrations")).scalar_one() == 1
    engine.dispose()
