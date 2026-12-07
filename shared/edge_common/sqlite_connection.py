"""Shared SQLite / SQLCipher connection helper and thread-local connection pool for edge devices."""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import weakref
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)


def open_edge_sqlite(
    db_path: str | Path,
    encryption_key: str = "",
    *,
    foreign_keys: bool = True,
    wal_mode: bool = False,
    synchronous: str = "NORMAL",
    busy_timeout_ms: int = 5000,
    row_factory: Optional[object] = sqlite3.Row,
) -> sqlite3.Connection:
    """Open an edge SQLite or SQLCipher connection with consistent eMMC-friendly pragmas."""
    resolved_path = Path(db_path)
    resolved_key = encryption_key or os.getenv("EDGE_DB_ENCRYPTION_KEY", "")
    if resolved_key:
        try:
            from pysqlcipher3 import dbapi2 as encrypted_sqlite
        except ImportError as exc:
            raise RuntimeError("pysqlcipher3 is required when EDGE_DB_ENCRYPTION_KEY is configured") from exc
        conn = encrypted_sqlite.connect(str(resolved_path))
        escaped_key = resolved_key.replace("'", "''")
        conn.execute(f"PRAGMA key = '{escaped_key}'")
    else:
        conn = sqlite3.connect(str(resolved_path))

    if row_factory is not None:
        conn.row_factory = row_factory
    conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
    if wal_mode:
        conn.execute("PRAGMA journal_mode = WAL")
    sync_mode = str(synchronous or "NORMAL").strip().upper()
    if sync_mode not in {"OFF", "NORMAL", "FULL", "EXTRA"}:
        sync_mode = "NORMAL"
    conn.execute(f"PRAGMA synchronous = {sync_mode}")
    conn.execute("PRAGMA temp_store = MEMORY")
    if foreign_keys:
        conn.execute("PRAGMA foreign_keys = ON")
    return conn


class _PooledConnectionProxy:
    """Lightweight proxy around a persistent SQLite/SQLCipher connection.

    Allows existing ``try: ... finally: conn.close()`` call sites to reuse the
    underlying thread-local connection (avoiding repeated SQLCipher PBKDF2 key
    derivation and PRAGMA storms) while rolling back any uncommitted work when
    released.
    """

    __slots__ = ("_conn", "_released")

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._released = False

    def close(self) -> None:
        if self._released:
            return
        self._released = True
        try:
            if getattr(self._conn, "in_transaction", False):
                self._conn.rollback()
        except Exception:
            logger.debug("Ignoring rollback failure during pooled SQLite release", exc_info=True)

    def __enter__(self) -> "_PooledConnectionProxy":
        self._conn.__enter__()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> Any:
        return self._conn.__exit__(exc_type, exc_val, exc_tb)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in self.__slots__:
            object.__setattr__(self, name, value)
        else:
            setattr(self._conn, name, value)


class EdgeSQLiteConnectionPool:
    """Thread-local persistent SQLite / SQLCipher connection pool for edge repositories.

    Derives the SQLCipher key and applies PRAGMAs once per thread instead of on
    every query. Call ``close()`` during shutdown/teardown to release all open
    file handles cleanly across threads.
    """

    def __init__(
        self,
        db_path: str | Path,
        encryption_key: str = "",
        *,
        foreign_keys: bool = True,
        wal_mode: bool = True,
        synchronous: str = "NORMAL",
        busy_timeout_ms: int = 5000,
        row_factory: Optional[object] = sqlite3.Row,
        create_parent: bool = True,
        require_exists: bool = False,
        persistent: Optional[bool] = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.encryption_key = encryption_key
        self.foreign_keys = foreign_keys
        self.wal_mode = wal_mode
        self.synchronous = synchronous
        self.busy_timeout_ms = busy_timeout_ms
        self.row_factory = row_factory
        self.create_parent = create_parent
        self.require_exists = require_exists
        if persistent is None:
            # Always pool in production (Linux/Windows) and whenever SQLCipher is active.
            # On Windows under pytest with unencrypted temp DBs, close on release unless
            # callers opt in, avoiding WinError 32 during TemporaryDirectory cleanup.
            self.persistent = (os.name != "nt") or bool(encryption_key) or not bool(os.getenv("PYTEST_CURRENT_TEST"))
        else:
            self.persistent = bool(persistent)

        self._lock = threading.Lock()
        self._connections: dict[int, tuple[sqlite3.Connection, tuple[int, int] | None]] = {}
        self._closed = False
        self._finalizer = weakref.finalize(self, _close_all_handles, self._connections, self._lock)

    def _file_identity(self) -> tuple[int, int] | None:
        if str(self.db_path) == ":memory:":
            return None
        try:
            st = self.db_path.stat()
            return (st.st_dev, st.st_ino)
        except OSError:
            return None

    def acquire(self, *, wal_mode: Optional[bool] = None) -> sqlite3.Connection | _PooledConnectionProxy:
        """Return a pooled connection proxy for the current thread."""
        if self.require_exists and str(self.db_path) != ":memory:" and not self.db_path.exists():
            raise FileNotFoundError(f"SQLite database not found: {self.db_path}")

        use_wal = self.wal_mode if wal_mode is None else wal_mode
        if not self.persistent:
            if self.create_parent and str(self.db_path) != ":memory:":
                self.db_path.parent.mkdir(parents=True, exist_ok=True)
            return open_edge_sqlite(
                self.db_path,
                encryption_key=self.encryption_key,
                foreign_keys=self.foreign_keys,
                wal_mode=use_wal,
                synchronous=self.synchronous,
                busy_timeout_ms=self.busy_timeout_ms,
                row_factory=self.row_factory,
            )

        tid = threading.get_ident()

        with self._lock:
            self._closed = False
            entry = self._connections.get(tid)
            if entry is not None:
                conn, cached_ident = entry
                current_ident = self._file_identity()
                if cached_ident is None or current_ident == cached_ident:
                    try:
                        # Lightweight liveness check without disk I/O
                        if conn.row_factory is not self.row_factory:
                            conn.row_factory = self.row_factory
                        return _PooledConnectionProxy(conn)
                    except sqlite3.Error:
                        pass
                # Underlying file was replaced or connection broke; recycle it
                self._connections.pop(tid, None)
                try:
                    conn.close()
                except Exception:
                    pass

        if self.create_parent and str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)

        conn = open_edge_sqlite(
            self.db_path,
            encryption_key=self.encryption_key,
            foreign_keys=self.foreign_keys,
            wal_mode=use_wal,
            synchronous=self.synchronous,
            busy_timeout_ms=self.busy_timeout_ms,
            row_factory=self.row_factory,
        )
        ident = self._file_identity()
        with self._lock:
            self._connections[tid] = (conn, ident)
        return _PooledConnectionProxy(conn)

    def close(self) -> None:
        """Close every pooled SQLite/SQLCipher handle across all threads."""
        _close_all_handles(self._connections, self._lock)
        self._closed = True


def _close_all_handles(
    connections: dict[int, tuple[sqlite3.Connection, tuple[int, int] | None]],
    lock: threading.Lock,
) -> None:
    with lock:
        items = list(connections.values())
        connections.clear()
    for conn, _ in items:
        try:
            conn.close()
        except Exception:
            pass
