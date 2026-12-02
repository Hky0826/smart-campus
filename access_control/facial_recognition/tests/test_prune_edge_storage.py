"""Tests for bounded edge SQLite log and snapshot pruning."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from access_control.deploy.prune_edge_storage import prune_snapshots, prune_sqlite_logs


def test_prune_sqlite_logs_removes_only_old_synced_rows() -> None:
    now = datetime.now(timezone.utc)
    old_ts = (now - timedelta(days=45)).isoformat()
    recent_ts = (now - timedelta(days=5)).isoformat()

    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "edge.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute(
            """
            CREATE TABLE device_auth_logs (
                log_id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                sync_status INTEGER NOT NULL
            )
            """
        )
        conn.executemany(
            "INSERT INTO device_auth_logs (timestamp, sync_status) VALUES (?, ?)",
            [
                (old_ts, 1),      # should be pruned
                (old_ts, 0),      # unsynced -> MUST be kept!
                (recent_ts, 1),   # recent -> MUST be kept!
            ],
        )
        conn.commit()
        conn.close()

        deleted = prune_sqlite_logs(db_path, retention_days=30)
        assert deleted == 1

        conn = sqlite3.connect(str(db_path))
        remaining = conn.execute("SELECT timestamp, sync_status FROM device_auth_logs").fetchall()
        conn.close()
        assert len(remaining) == 2
        assert (old_ts, 0) in remaining
        assert (recent_ts, 1) in remaining


def test_prune_snapshots_removes_only_expired_files() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        snap_dir = Path(tmp) / "snapshots"
        snap_dir.mkdir()
        old_file = snap_dir / "old.jpg"
        fresh_file = snap_dir / "fresh.jpg"
        old_file.write_bytes(b"old")
        fresh_file.write_bytes(b"fresh")

        ten_days_ago = time.time() - (10 * 86400)
        os.utime(old_file, (ten_days_ago, ten_days_ago))

        removed = prune_snapshots(snap_dir, retention_days=7)
        assert removed == 1
        assert not old_file.exists()
        assert fresh_file.exists()
