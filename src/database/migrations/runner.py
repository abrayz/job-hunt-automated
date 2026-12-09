"""Ordered SQL migration runner for SQLite."""

from __future__ import annotations

from pathlib import Path

from core.contracts import utc_now_iso
from database.connection import DatabaseManager

_DEFAULT_SQL_DIR = Path(__file__).parent / "sql"


class MigrationRunner:
    """Discovers and applies numbered *.sql migration files idempotently."""

    def __init__(
        self,
        db_manager: DatabaseManager,
        sql_dir: Path | None = None,
    ) -> None:
        self.db_manager = db_manager
        self.sql_dir = sql_dir or _DEFAULT_SQL_DIR

    def _ensure_migrations_table(self) -> None:
        with self.db_manager.transaction() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    applied_at_utc TEXT NOT NULL
                );
                """
            )

    def applied_versions(self) -> list[str]:
        self._ensure_migrations_table()
        conn = self.db_manager.connect()
        rows = conn.execute(
            "SELECT version FROM schema_migrations ORDER BY version ASC;"
        ).fetchall()
        return [row["version"] for row in rows]

    def apply_pending(self) -> list[str]:
        """Apply all pending *.sql migrations in filename order and return applied versions."""
        self._ensure_migrations_table()
        already_applied = set(self.applied_versions())
        if not self.sql_dir.exists():
            return []

        sql_files = sorted(self.sql_dir.glob("*.sql"))
        newly_applied: list[str] = []

        for sql_file in sql_files:
            version = sql_file.stem.split("_", 1)[0]
            if version in already_applied:
                continue

            sql_script = sql_file.read_text(encoding="utf-8")
            conn = self.db_manager.connect()
            try:
                conn.executescript(sql_script)
                with self.db_manager.transaction():
                    conn.execute(
                        """
                        INSERT INTO schema_migrations (version, name, applied_at_utc)
                        VALUES (?, ?, ?);
                        """,
                        (version, sql_file.name, utc_now_iso()),
                    )
            except Exception:
                conn.rollback()
                raise

            newly_applied.append(version)

        return newly_applied
