"""Append-only migrations for the optional search history database."""

from sqlalchemy import text
from sqlalchemy.engine import Engine

MIGRATIONS = (
    (
        1,
        (
            # The original unversioned schema may already contain history.
            """
            CREATE TABLE IF NOT EXISTS search_runs (
                id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                session_id TEXT,
                label TEXT NOT NULL,
                category TEXT,
                input_mode TEXT NOT NULL,
                question TEXT,
                query_text TEXT,
                url TEXT,
                text_hint TEXT,
                degraded INTEGER NOT NULL,
                latency_ms REAL,
                result_json TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_search_runs_created ON search_runs (created_at)",
            "CREATE INDEX IF NOT EXISTS ix_search_runs_session ON search_runs (session_id)",
        ),
    ),
)


def migrate(engine: Engine) -> None:
    """Serialize workers before even creating the migration ledger."""
    with engine.begin() as conn:
        if engine.dialect.name == "postgresql":
            conn.execute(text("SELECT pg_advisory_xact_lock(748204631160)"))
        elif engine.dialect.name == "sqlite":
            # sqlite3's legacy transaction mode does not BEGIN on DDL.
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        else:
            raise ValueError("Unsupported history database")
        conn.execute(
            text("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY)")
        )
        applied = set(conn.execute(text("SELECT version FROM schema_migrations")).scalars())
        for version, statements in MIGRATIONS:
            if version in applied:
                continue
            for statement in statements:
                conn.execute(text(statement))
            conn.execute(
                text("INSERT INTO schema_migrations (version) VALUES (:version)"),
                {"version": version},
            )
