"""SQLite 3 connection and transaction management with WAL mode and FK enforcement."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


def get_connection(db_path: Path, *, read_only: bool = False) -> sqlite3.Connection:
    """Open a configured SQLite connection with foreign keys and busy timeout enabled.

    Args:
        db_path: Target SQLite database file path.
        read_only: If True, opens an existing database in SQLite URI read-only mode.
    """
    resolved = db_path.resolve()
    if read_only:
        if not resolved.is_file():
            raise FileNotFoundError(
                f"Database file does not exist for read-only access: {resolved}"
            )
        conn = sqlite3.connect(
            f"{resolved.as_uri()}?mode=ro",
            uri=True,
            timeout=10.0,
            check_same_thread=False,
        )
    else:
        resolved.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            resolved,
            timeout=10.0,
            check_same_thread=False,
        )

    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    if not read_only:
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
    return conn


@contextmanager
def transaction(db_path: Path, *, read_only: bool = False) -> Iterator[sqlite3.Connection]:
    """Yield a SQLite connection wrapped in an atomic commit/rollback boundary."""
    conn = get_connection(db_path, read_only=read_only)
    try:
        yield conn
        if not read_only:
            conn.commit()
    except Exception:
        if not read_only:
            conn.rollback()
        raise
    finally:
        conn.close()
