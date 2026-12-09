"""SQLite connection management with foreign-key enforcement and transactions."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


def resolve_sqlite_path(database_url: str) -> str:
    """Convert a SQLite URL (e.g., sqlite:///data/job_hunt.db) to a filesystem path or :memory:."""
    url = database_url.strip()
    if url in ("", ":memory:", "sqlite:///:memory:"):
        return ":memory:"
    if url.startswith("sqlite:///"):
        return url[len("sqlite:///") :]
    if url.startswith("sqlite://"):
        return url[len("sqlite://") :]
    return url


class DatabaseManager:
    """Manages SQLite connections behind a repository-friendly boundary."""

    def __init__(self, db_path: str | Path = "data/job_hunt.db") -> None:
        raw_path = str(db_path)
        self.is_memory = raw_path == ":memory:"
        self.db_path = raw_path
        if not self.is_memory:
            Path(raw_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn: sqlite3.Connection | None = None

    def connect(self) -> sqlite3.Connection:
        """Return an open SQLite connection configured with foreign keys and Row factory."""
        if self._conn is None:
            conn = sqlite3.connect(self.db_path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON;")
            if not self.is_memory:
                conn.execute("PRAGMA journal_mode = WAL;")
            self._conn = conn
        return self._conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Context manager wrapping SQL operations in a single commit/rollback boundary."""
        conn = self.connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None
