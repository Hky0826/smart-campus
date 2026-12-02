"""Bounded local storage maintenance for edge Raspberry Pi / CM5 kiosks.

Prunes already-synced SQLite log rows and expired snapshot files so 24/7 edge
devices never exhaust eMMC/SD storage. Performs zero SQLite writes when nothing
needs pruning.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path


def prune_sqlite_logs(db_path: Path, retention_days: int) -> int:
    if not db_path.is_file():
        return 0
    cutoff = (datetime.now(timezone.utc) - timedelta(days=retention_days)).isoformat()
    deleted_total = 0

    conn = sqlite3.connect(str(db_path), timeout=10.0)
    try:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        candidates = [
            ("device_auth_logs", "sync_status = 1 AND timestamp < ?"),
            ("device_surveillance_logs", "sync_status = 1 AND timestamp < ?"),
        ]
        for table_name, where_clause in candidates:
            if table_name not in tables:
                continue
            cur = conn.execute(f"DELETE FROM {table_name} WHERE {where_clause}", (cutoff,))
            deleted_total += max(cur.rowcount, 0)

        if deleted_total > 0:
            conn.commit()
            conn.execute("PRAGMA optimize")
    finally:
        conn.close()

    return deleted_total


def prune_snapshots(snapshot_dir: Path, retention_days: int) -> int:
    if not snapshot_dir.is_dir():
        return 0
    cutoff_epoch = time.time() - (retention_days * 86400)
    removed = 0
    for path in snapshot_dir.rglob("*"):
        if not path.is_file():
            continue
        try:
            if path.stat().st_mtime < cutoff_epoch:
                path.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def main() -> int:
    parser = argparse.ArgumentParser(description="Prune old synced edge logs and snapshots.")
    parser.add_argument(
        "--db",
        type=Path,
        default=Path(os.getenv("EDGE_DB_PATH", str(Path.home() / ".smart-campus-edge" / "edge.db"))),
        help="Path to edge SQLite database",
    )
    parser.add_argument(
        "--snapshots",
        type=Path,
        default=Path(os.getenv("EDGE_ACCESS_SNAPSHOT_DIR", str(Path.home() / ".smart-campus-edge" / "snapshots"))),
        help="Path to local snapshot directory",
    )
    parser.add_argument("--log-days", type=int, default=30, help="Retention days for synced SQLite logs")
    parser.add_argument("--snapshot-days", type=int, default=7, help="Retention days for local snapshots")
    args = parser.parse_args()

    deleted_rows = prune_sqlite_logs(args.db.expanduser(), args.log_days)
    deleted_files = prune_snapshots(args.snapshots.expanduser(), args.snapshot_days)
    print(f"Pruned {deleted_rows} synced SQLite log row(s) and {deleted_files} expired snapshot file(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
