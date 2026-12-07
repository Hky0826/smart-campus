"""Tests for shared EdgeSQLiteConnectionPool and surveillance production encryption enforcement."""

from __future__ import annotations

import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from shared.edge_common import sqlite_connection
from shared.edge_common.sqlite_connection import EdgeSQLiteConnectionPool
from surveillance.config import SurveillanceConfig


def test_edge_sqlite_pool_reuses_connection_and_releases_on_close():
    with tempfile.TemporaryDirectory() as tmp_dir:
        db_path = Path(tmp_dir) / "pooled.db"
        open_calls = 0
        real_open = sqlite_connection.open_edge_sqlite

        def _counting_open(*args, **kwargs):
            nonlocal open_calls
            open_calls += 1
            return real_open(*args, **kwargs)

        with patch.object(sqlite_connection, "open_edge_sqlite", side_effect=_counting_open):
            pool = EdgeSQLiteConnectionPool(db_path, persistent=True)
            try:
                for i in range(5):
                    conn = pool.acquire()
                    try:
                        conn.execute("CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY)")
                        conn.execute("INSERT OR IGNORE INTO items (id) VALUES (?)", (i,))
                        conn.commit()
                    finally:
                        conn.close()
                assert open_calls == 1, f"Expected 1 underlying open call, got {open_calls}"
            finally:
                pool.close()


def test_surveillance_config_requires_db_encryption_key_in_production(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("SURVEILLANCE_DB_ENCRYPTION_KEY", raising=False)
    monkeypatch.delenv("EDGE_DB_ENCRYPTION_KEY", raising=False)

    cfg = SurveillanceConfig(database_encryption_key="")
    with pytest.raises(RuntimeError, match="SURVEILLANCE_DB_ENCRYPTION_KEY"):
        cfg.validate_security()

    cfg_ok = SurveillanceConfig(database_encryption_key="strong-prod-key-0123456789")
    cfg_ok.validate_security()


def test_surveillance_claim_pin_enforced_in_production(monkeypatch):
    from fastapi import HTTPException
    from surveillance.app import _require_admin_pin

    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("SURVEILLANCE_ADMIN_PIN", raising=False)
    with pytest.raises(HTTPException) as exc:
        _require_admin_pin("", "pair")
    assert exc.value.status_code == 403

    monkeypatch.setenv("SURVEILLANCE_ADMIN_PIN", "987654")
    with pytest.raises(HTTPException) as exc2:
        _require_admin_pin("000000", "pair")
    assert exc2.value.status_code == 403

    _require_admin_pin("987654", "pair")
