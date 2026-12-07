"""Cloud synchronization engine for the access-control edge pipelines."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import datetime
import json
import logging
import sqlite3
import threading
import time
from array import array
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from pydantic import BaseModel

from ..setup_sqlite import backfill_missing_sync_keys, connect_edge_sqlite, initialize_sqlite_database, migrate_legacy_schema, table_columns
from .access_policy import clear_policy_freshness, configured_max_policy_age_seconds, record_policy_freshness
from .utils.sync_key import generate_sync_key
from .device_signing import signed_headers, validate_cloud_url


from shared.edge_common.sqlite_connection import EdgeSQLiteConnectionPool

logger = logging.getLogger(__name__)
DEFAULT_EMBEDDING_MODEL = "openvc_sface"


class SQLiteEdgeDB:
    """SQLite storage used by downstream and upstream synchronization."""

    def __init__(self, db_path: str | Path = "device_local.db", encryption_key: str = "") -> None:
        self.db_path = Path(db_path)
        self.encryption_key = encryption_key or os.getenv("EDGE_DB_ENCRYPTION_KEY", "")
        self.lock = threading.Lock()
        self._last_sync_timestamp: Optional[str] = None
        self._pending_sync_timestamp: Optional[str] = None
        self._pending_policy_metadata: Optional[Dict[str, Any]] = None
        self._pool = EdgeSQLiteConnectionPool(
            self.db_path,
            encryption_key=self.encryption_key,
            foreign_keys=True,
            wal_mode=True,
            busy_timeout_ms=5000,
            row_factory=None,
            create_parent=True,
        )
        self.initialize_schema()

    def _get_connection(self, *, wal_mode: bool = False) -> sqlite3.Connection:
        return self._pool.acquire(wal_mode=wal_mode)

    def close(self) -> None:
        """Close all pooled SQLite/SQLCipher handles."""
        self._pool.close()

    def __enter__(self) -> "SQLiteEdgeDB":
        return self

    def __exit__(self, _exc_type, _exc_val, _exc_tb) -> None:
        self.close()

    def initialize_schema(self) -> None:
        with self.lock:
            try:
                if not self.encryption_key:
                    initialize_sqlite_database(self.db_path)
                else:
                    # Schema creation must use the same SQLCipher connection as
                    # all subsequent reads/writes; opening this file with the
                    # stdlib sqlite3 module would leave it unencrypted or fail
                    # with "file is not a database".
                    self.db_path.parent.mkdir(parents=True, exist_ok=True)
                    conn = self._get_connection(wal_mode=True)
                    try:
                        conn.executescript((Path(__file__).resolve().parents[1] / "setup_sqlite.sql").read_text(encoding="utf-8"))
                        migrate_legacy_schema(conn.cursor())
                        conn.commit()
                    except Exception:
                        conn.rollback()
                        raise
                    finally:
                        conn.close()

                conn_clips = self._get_connection(wal_mode=True)
                try:
                    conn_clips.execute(
                        """
                        CREATE TABLE IF NOT EXISTS device_surveillance_clips (
                            clip_id INTEGER PRIMARY KEY AUTOINCREMENT,
                            sync_key TEXT UNIQUE NOT NULL,
                            start_time TEXT NOT NULL,
                            end_time TEXT NOT NULL,
                            duration_seconds REAL NOT NULL DEFAULT 0,
                            file_path TEXT NOT NULL,
                            thumbnail_path TEXT,
                            file_size_bytes INTEGER NOT NULL DEFAULT 0,
                            fps REAL NOT NULL DEFAULT 10.0,
                            resolution TEXT,
                            person_count INTEGER NOT NULL DEFAULT 0,
                            recognized_count INTEGER NOT NULL DEFAULT 0,
                            has_unknown INTEGER NOT NULL DEFAULT 0,
                            trigger_type TEXT NOT NULL DEFAULT 'CONTINUOUS',
                            appearances_json TEXT NOT NULL DEFAULT '[]',
                            sync_status INTEGER NOT NULL DEFAULT 0,
                            synced_at TEXT
                        )
                        """
                    )
                    conn_clips.commit()
                finally:
                    conn_clips.close()
                logger.info("SQLite sync schema initialized at %s", self.db_path)
            except Exception:
                logger.exception("Error initializing SQLite sync schema")
                raise

    def consume_control_nonce(self, nonce: str, expires_at: int) -> bool:
        """Atomically accept a cloud control nonce once only."""
        with self.lock:
            conn = self._get_connection()
            try:
                conn.execute("DELETE FROM edge_control_nonces WHERE expires_at <= ?", (int(time.time()),))
                conn.execute(
                    "INSERT INTO edge_control_nonces (nonce, expires_at) VALUES (?, ?)",
                    (nonce, expires_at),
                )
                conn.commit()
                return True
            except sqlite3.IntegrityError:
                conn.rollback()
                return False
            finally:
                conn.close()

    def enqueue_clip(self, clip: Any) -> None:
        with self.lock:
            conn = self._get_connection()
            try:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO device_surveillance_clips (
                        sync_key, start_time, end_time, duration_seconds,
                        file_path, thumbnail_path, file_size_bytes, fps,
                        resolution, person_count, recognized_count, has_unknown,
                        trigger_type, appearances_json, sync_status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                    """,
                    (
                        clip.sync_key,
                        clip.start_time,
                        clip.end_time,
                        float(clip.duration_seconds),
                        clip.file_path,
                        clip.thumbnail_path,
                        int(clip.file_size_bytes),
                        float(clip.fps),
                        clip.resolution,
                        int(clip.person_count),
                        int(clip.recognized_count),
                        1 if clip.has_unknown else 0,
                        clip.trigger_type,
                        json.dumps(clip.appearances or []),
                    ),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                logger.exception("Failed to enqueue access-control clip")
            finally:
                conn.close()

    def get_pending_clips(self, limit: int = 2) -> List[Dict[str, Any]]:
        with self.lock:
            conn = self._get_connection()
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(
                    """
                    SELECT * FROM device_surveillance_clips
                    WHERE sync_status = 0
                    ORDER BY clip_id ASC
                    LIMIT ?
                    """,
                    (max(1, int(limit)),),
                ).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def mark_clip_synced(self, sync_key: str) -> None:
        with self.lock:
            conn = self._get_connection()
            try:
                conn.execute(
                    "UPDATE device_surveillance_clips SET sync_status = 1, synced_at = ? WHERE sync_key = ?",
                    (datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None).isoformat(), sync_key),
                )
                conn.commit()
            finally:
                conn.close()

    @staticmethod
    def _table_columns(cursor: sqlite3.Cursor, table_name: str) -> set[str]:
        return table_columns(cursor, table_name)

    def save_users_delta(self, users: List[Dict[str, Any]]) -> None:
        if not users:
            return
        with self.lock:
            conn = self._get_connection()
            cursor = conn.cursor()
            try:
                user_columns = self._table_columns(cursor, "device_users")
                for user in users:
                    user_id = user["user_id"]
                    is_active = int(user.get("is_active", 1))
                    embeddings_present = self._has_embedding_payload(user)
                    embedding_records = self._embedding_records_from_user(user)

                    if "face_vector" in user_columns:
                        legacy_face_vector = embedding_records[0]["embedding"] if embedding_records else b""
                        cursor.execute(
                            """
                            INSERT INTO device_users (user_id, face_vector, is_active, last_synced_at)
                            VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                            ON CONFLICT(user_id) DO UPDATE SET
                                face_vector=excluded.face_vector,
                                is_active=excluded.is_active,
                                last_synced_at=CURRENT_TIMESTAMP
                            """,
                            (user_id, legacy_face_vector, is_active),
                        )
                    else:
                        cursor.execute(
                            """
                            INSERT INTO device_users (user_id, is_active, last_synced_at)
                            VALUES (?, ?, CURRENT_TIMESTAMP)
                            ON CONFLICT(user_id) DO UPDATE SET
                                is_active=excluded.is_active,
                                last_synced_at=CURRENT_TIMESTAMP
                            """,
                            (user_id, is_active),
                        )
                    if embeddings_present:
                        cursor.execute("DELETE FROM device_user_face_embeddings WHERE user_id = ?", (user_id,))
                        for record in embedding_records:
                            cursor.execute(
                                """
                                INSERT INTO device_user_face_embeddings (
                                    user_id,
                                    template_name,
                                    model_name,
                                    embedding,
                                    last_synced_at
                                )
                                VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
                                ON CONFLICT(user_id, template_name, model_name) DO UPDATE SET
                                    embedding=excluded.embedding,
                                    last_synced_at=CURRENT_TIMESTAMP
                                """,
                                (
                                    user_id,
                                    record["template_name"],
                                    record["model_name"],
                                    record["embedding"],
                                ),
                            )
                    if "visitor_start" in user_columns and "visitor_expiry" in user_columns:
                        cursor.execute(
                            "UPDATE device_users SET visitor_start = ?, visitor_expiry = ? WHERE user_id = ?",
                            (user.get("visitor_start"), user.get("visitor_expiry"), user_id),
                        )
                conn.commit()
                logger.info("Processed delta update for %s users", len(users))
            except Exception:
                conn.rollback()
                logger.exception("Failed to commit users delta")
                raise
            finally:
                conn.close()

    @staticmethod
    def _has_embedding_payload(user: Dict[str, Any]) -> bool:
        return any(
            key in user
            for key in (
                "face_vector_b64",
                "embedding_b64",
                "face_vector",
                "embedding",
                "embedding_blob",
                "embeddings",
                "face_embeddings",
                "user_face_embeddings",
                "templates",
            )
        )

    @classmethod
    def _embedding_records_from_user(cls, user: Dict[str, Any]) -> List[Dict[str, Any]]:
        records = []
        for payload in cls._iter_embedding_payloads(user):
            record = cls._embedding_record_from_payload(payload)
            if record is not None:
                records.append(record)
        return records

    @staticmethod
    def _iter_embedding_payloads(user: Dict[str, Any]) -> List[Dict[str, Any]]:
        payloads: List[Dict[str, Any]] = []
        direct_keys = {"face_vector_b64", "embedding_b64", "face_vector", "embedding", "embedding_blob"}
        if direct_keys.intersection(user):
            payloads.append(user)

        for key in ("embeddings", "face_embeddings", "user_face_embeddings", "templates"):
            value = user.get(key)
            if value is None:
                continue
            if isinstance(value, list):
                for item in value:
                    if isinstance(item, dict):
                        payloads.append(item)
                    else:
                        payloads.append({"embedding": item})
            elif isinstance(value, dict):
                if direct_keys.intersection(value):
                    payloads.append(value)
                else:
                    for template_name, embedding in value.items():
                        if isinstance(embedding, dict):
                            item = dict(embedding)
                            item.setdefault("template_name", template_name)
                            payloads.append(item)
                        else:
                            payloads.append({"template_name": template_name, "embedding": embedding})
        return payloads

    @classmethod
    def _embedding_record_from_payload(cls, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        value = None
        for key in ("embedding_b64", "face_vector_b64", "embedding_blob", "embedding", "face_vector"):
            if key in payload:
                value = payload[key]
                break
        embedding = cls._decode_embedding(value)
        if not embedding:
            return None
        return {
            "template_name": str(payload.get("template_name") or payload.get("template") or payload.get("pose") or "front"),
            "model_name": str(payload.get("model_name") or DEFAULT_EMBEDDING_MODEL),
            "embedding": embedding,
        }

    @staticmethod
    def _decode_embedding(value: Any) -> Optional[bytes]:
        if value is None:
            return None
        if isinstance(value, bytes):
            return value
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return None
            return base64.b64decode(stripped, validate=True)
        if isinstance(value, list):
            return array("f", (float(item) for item in value)).tobytes()
        return None

    def save_roles_delta(self, roles: List[Dict[str, Any]]) -> None:
        """Replace the local role snapshot, including an empty snapshot."""
        with self.lock:
            conn = self._get_connection()
            cursor = conn.cursor()
            try:
                # Upsert roles first and prune only stale role IDs so ON DELETE CASCADE
                # does not wipe valid device_rbac / device_node_rbac / device_user_roles rows.
                role_ids: list[int] = []
                for role in roles:
                    role_id = int(role["role_id"])
                    role_ids.append(role_id)
                    cursor.execute(
                        """
                        INSERT INTO device_roles (role_id, role_name, last_synced_at)
                        VALUES (?, ?, CURRENT_TIMESTAMP)
                        ON CONFLICT(role_id) DO UPDATE SET
                            role_name=excluded.role_name,
                            last_synced_at=CURRENT_TIMESTAMP
                        """,
                        (role_id, role["role_name"]),
                    )
                if role_ids:
                    placeholders = ", ".join("?" for _ in role_ids)
                    cursor.execute(f"DELETE FROM device_roles WHERE role_id NOT IN ({placeholders})", role_ids)
                else:
                    cursor.execute("DELETE FROM device_roles")
                conn.commit()
                logger.info("Processed delta update for %s roles", len(roles))
            except Exception:
                conn.rollback()
                logger.exception("Failed to commit roles delta")
                raise
            finally:
                conn.close()

    def save_user_roles_delta(self, user_roles: List[Dict[str, Any]]) -> None:
        """Replace the complete local user-role assignment snapshot."""
        with self.lock:
            conn = self._get_connection()
            cursor = conn.cursor()
            try:
                cursor.execute("DELETE FROM device_user_roles")

                saved_count = 0
                for user_role in user_roles:
                    user_id = user_role["user_id"]
                    role_id = user_role["role_id"]
                    cursor.execute("SELECT 1 FROM device_users WHERE user_id = ?", (user_id,))
                    if cursor.fetchone() is None:
                        continue
                    cursor.execute("SELECT 1 FROM device_roles WHERE role_id = ?", (role_id,))
                    if cursor.fetchone() is None:
                        continue
                    cursor.execute(
                        """
                        INSERT INTO device_user_roles (user_id, role_id, last_synced_at)
                        VALUES (?, ?, CURRENT_TIMESTAMP)
                        ON CONFLICT(user_id, role_id) DO UPDATE SET
                            last_synced_at=CURRENT_TIMESTAMP
                        """,
                        (user_id, role_id),
                    )
                    saved_count += 1
                conn.commit()
                logger.info("Processed delta update for %s user-role assignments", saved_count)
            except Exception:
                conn.rollback()
                logger.exception("Failed to commit user-role assignments delta")
                raise
            finally:
                conn.close()

    def save_authorization_snapshot(
        self,
        roles: List[Dict[str, Any]],
        user_roles: List[Dict[str, Any]],
        rbac: Optional[List[Dict[str, Any]]] = None,
        device_rbac: Optional[List[Dict[str, Any]]] = None,
        node_user_access: Optional[List[Dict[str, Any]]] = None,
        device_user_access: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        """Atomically replace roles, user-role mappings, and optional RBAC tables."""
        with self.lock:
            conn = self._get_connection()
            cursor = conn.cursor()
            try:
                role_ids: list[int] = []
                for role in roles:
                    role_id = int(role["role_id"])
                    role_ids.append(role_id)
                    cursor.execute(
                        """
                        INSERT INTO device_roles (role_id, role_name, last_synced_at)
                        VALUES (?, ?, CURRENT_TIMESTAMP)
                        ON CONFLICT(role_id) DO UPDATE SET
                            role_name=excluded.role_name,
                            last_synced_at=CURRENT_TIMESTAMP
                        """,
                        (role_id, role["role_name"]),
                    )
                if role_ids:
                    placeholders = ", ".join("?" for _ in role_ids)
                    cursor.execute(f"DELETE FROM device_roles WHERE role_id NOT IN ({placeholders})", role_ids)
                else:
                    cursor.execute("DELETE FROM device_roles")

                cursor.execute("DELETE FROM device_user_roles")
                saved_count = 0
                for user_role in user_roles:
                    cursor.execute(
                        """
                        INSERT INTO device_user_roles (user_id, role_id, last_synced_at)
                        SELECT ?, ?, CURRENT_TIMESTAMP
                        WHERE EXISTS (SELECT 1 FROM device_users WHERE user_id = ?)
                          AND EXISTS (SELECT 1 FROM device_roles WHERE role_id = ?)
                        """,
                        (
                            user_role["user_id"],
                            user_role["role_id"],
                            user_role["user_id"],
                            user_role["role_id"],
                        ),
                    )
                    saved_count += cursor.rowcount

                if rbac is not None:
                    cursor.execute("DELETE FROM device_node_rbac")
                    for entry in rbac:
                        cursor.execute(
                            """
                            INSERT INTO device_node_rbac (node_id, role_id, last_synced_at)
                            VALUES (?, ?, CURRENT_TIMESTAMP)
                            """,
                            (entry["node_id"], entry["role_id"]),
                        )

                if device_rbac is not None:
                    cursor.execute("DELETE FROM device_rbac")
                    for entry in device_rbac:
                        cursor.execute(
                            """
                            INSERT INTO device_rbac (device_id, role_id, last_synced_at)
                            VALUES (?, ?, CURRENT_TIMESTAMP)
                            """,
                            (entry["device_id"], entry["role_id"]),
                        )

                if node_user_access is not None:
                    cursor.execute("DELETE FROM device_node_user_access")
                    for entry in node_user_access:
                        cursor.execute(
                            """
                            INSERT INTO device_node_user_access (node_id, user_id, last_synced_at)
                            SELECT ?, ?, CURRENT_TIMESTAMP
                            WHERE EXISTS (SELECT 1 FROM device_users WHERE user_id = ?)
                            """,
                            (entry["node_id"], entry["user_id"], entry["user_id"]),
                        )

                if device_user_access is not None:
                    cursor.execute("DELETE FROM device_user_access")
                    for entry in device_user_access:
                        cursor.execute(
                            """
                            INSERT INTO device_user_access (device_id, user_id, last_synced_at)
                            SELECT ?, ?, CURRENT_TIMESTAMP
                            WHERE EXISTS (SELECT 1 FROM device_users WHERE user_id = ?)
                            """,
                            (entry["device_id"], entry["user_id"], entry["user_id"]),
                        )

                conn.commit()
                logger.info("Replaced authorization snapshot: %s roles, %s assignments", len(roles), saved_count)
            except Exception:
                conn.rollback()
                logger.exception("Failed to replace authorization snapshot")
                raise
            finally:
                conn.close()

    def save_rbac_delta(self, rbac: List[Dict[str, Any]]) -> None:
        with self.lock:
            conn = self._get_connection()
            cursor = conn.cursor()
            try:
                cursor.execute("DELETE FROM device_node_rbac")
                for entry in rbac:
                    cursor.execute(
                        """
                        INSERT INTO device_node_rbac (node_id, role_id, last_synced_at)
                        VALUES (?, ?, CURRENT_TIMESTAMP)
                        """,
                        (entry["node_id"], entry["role_id"]),
                    )
                conn.commit()
                logger.info("Processed delta update for %s RBAC entries", len(rbac))
            except Exception:
                conn.rollback()
                logger.exception("Failed to commit RBAC delta")
                raise
            finally:
                conn.close()

    def save_device_rbac_delta(self, rbac: List[Dict[str, Any]]) -> None:
        with self.lock:
            conn = self._get_connection()
            cursor = conn.cursor()
            try:
                cursor.execute("DELETE FROM device_rbac")
                for entry in rbac:
                    cursor.execute(
                        """
                        INSERT INTO device_rbac (device_id, role_id, last_synced_at)
                        VALUES (?, ?, CURRENT_TIMESTAMP)
                        """,
                        (entry["device_id"], entry["role_id"]),
                    )
                conn.commit()
                logger.info("Processed delta update for %s Device RBAC entries", len(rbac))
            except Exception:
                conn.rollback()
                logger.exception("Failed to commit Device RBAC delta")
                raise
            finally:
                conn.close()

    def save_policy_metadata(self, *, node_id: int | None, policy_version: str | None, synced_at: str | None, device_id: str | None = None) -> None:
        with self.lock:
            conn = self._get_connection()
            try:
                values = {"cloud_node_id": node_id, "policy_version": policy_version, "policy_synced_at": synced_at}
                if device_id:
                    values["cloud_device_id"] = device_id
                if any(value is None for k, value in values.items() if k != "cloud_device_id"):
                    conn.execute("DELETE FROM sync_metadata WHERE key IN ('cloud_node_id', 'policy_version', 'policy_synced_at')")
                    clear_policy_freshness(self.db_path)
                else:
                    for key, value in values.items():
                        conn.execute("INSERT INTO sync_metadata (key, val) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET val=excluded.val", (key, str(value)))
                    record_policy_freshness(
                        self.db_path,
                        policy_version=policy_version,
                        synced_at=synced_at,
                        node_id=node_id,
                        device_id=device_id,
                    )
                self._pending_policy_metadata = None
                conn.commit()
            finally:
                conn.close()

    def get_policy_metadata(self) -> Dict[str, Optional[str]]:
        with self.lock:
            conn = self._get_connection()
            try:
                rows = conn.execute(
                    "SELECT key, val FROM sync_metadata WHERE key IN ('cloud_node_id', 'cloud_device_id', 'policy_version', 'policy_synced_at')"
                ).fetchall()
                return {str(k): (str(v) if v is not None else None) for k, v in rows}
            finally:
                conn.close()

    def record_idle_sync_heartbeat(
        self,
        *,
        timestamp: Optional[str] = None,
        policy_version: Optional[str] = None,
        policy_synced_at: Optional[str] = None,
        node_id: int | None = None,
        device_id: Optional[str] = None,
    ) -> None:
        """Advance sync cursor and policy freshness in RAM without writing to SQLite."""
        with self.lock:
            if timestamp:
                self._last_sync_timestamp = timestamp
                self._pending_sync_timestamp = timestamp
            if policy_version and policy_synced_at:
                record_policy_freshness(
                    self.db_path,
                    policy_version=policy_version,
                    synced_at=policy_synced_at,
                    node_id=node_id,
                    device_id=device_id,
                )
                self._pending_policy_metadata = {
                    "node_id": node_id,
                    "policy_version": policy_version,
                    "synced_at": policy_synced_at,
                    "device_id": device_id,
                }

    def flush_sync_metadata(self) -> None:
        """Persist any pending in-memory sync timestamps once (e.g. on clean shutdown)."""
        with self.lock:
            pending_ts = self._pending_sync_timestamp
            pending_policy = self._pending_policy_metadata
            if not pending_ts and not pending_policy:
                return
            conn = self._get_connection()
            try:
                if pending_ts:
                    conn.execute(
                        """
                        INSERT INTO sync_metadata (key, val) VALUES ('last_synced_at', ?)
                        ON CONFLICT(key) DO UPDATE SET val = excluded.val
                        """,
                        (pending_ts,),
                    )
                if pending_policy and pending_policy.get("node_id") is not None and pending_policy.get("policy_version") and pending_policy.get("synced_at"):
                    values = {
                        "cloud_node_id": pending_policy["node_id"],
                        "policy_version": pending_policy["policy_version"],
                        "policy_synced_at": pending_policy["synced_at"],
                    }
                    if pending_policy.get("device_id"):
                        values["cloud_device_id"] = pending_policy["device_id"]
                    for key, value in values.items():
                        conn.execute(
                            "INSERT INTO sync_metadata (key, val) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET val=excluded.val",
                            (key, str(value)),
                        )
                conn.commit()
                self._pending_sync_timestamp = None
                self._pending_policy_metadata = None
            except Exception:
                conn.rollback()
                logger.exception("Failed to flush pending sync metadata")
            finally:
                conn.close()

    def deactivate_user_instantly(self, user_id: int) -> bool:
        with self.lock:
            conn = self._get_connection()
            cursor = conn.cursor()
            try:
                cursor.execute(
                    """
                    UPDATE device_users
                    SET is_active = 0, last_synced_at = CURRENT_TIMESTAMP
                    WHERE user_id = ?
                    """,
                    (user_id,),
                )
                success = cursor.rowcount > 0
                conn.commit()
                return success
            except Exception:
                conn.rollback()
                logger.exception("Database error during instant deactivation")
                return False
            finally:
                conn.close()

    def delete_users_locally(self, user_ids: List[int]) -> None:
        if not user_ids:
            return
        with self.lock:
            conn = self._get_connection()
            cursor = conn.cursor()
            try:
                placeholders = ",".join("?" for _ in user_ids)
                cursor.execute(f"DELETE FROM device_user_roles WHERE user_id IN ({placeholders})", user_ids)
                cursor.execute(f"DELETE FROM device_users WHERE user_id IN ({placeholders})", user_ids)
                conn.commit()
                logger.info("Deleted %s users from local database", len(user_ids))
            except Exception:
                conn.rollback()
                logger.exception("Failed to delete local users")
                raise
            finally:
                conn.close()

    def get_local_user_ids(self) -> List[int]:
        with self.lock:
            conn = self._get_connection()
            cursor = conn.cursor()
            try:
                cursor.execute("SELECT user_id FROM device_users")
                return [int(row[0]) for row in cursor.fetchall()]
            finally:
                conn.close()

    def count_local_users(self) -> int:
        with self.lock:
            conn = self._get_connection()
            try:
                row = conn.execute("SELECT COUNT(*) FROM device_users").fetchone()
                return int(row[0]) if row else 0
            finally:
                conn.close()

    def count_unsynced_logs(self) -> int:
        with self.lock:
            conn = self._get_connection()
            try:
                row = conn.execute("SELECT COUNT(*) FROM device_auth_logs WHERE sync_status = 0").fetchone()
                return int(row[0]) if row else 0
            finally:
                conn.close()

    def get_last_sync_timestamp(self) -> Optional[str]:
        with self.lock:
            if self._last_sync_timestamp is not None:
                return self._last_sync_timestamp
            conn = self._get_connection()
            cursor = conn.cursor()
            try:
                cursor.execute("SELECT val FROM sync_metadata WHERE key = 'last_synced_at'")
                row = cursor.fetchone()
                if row and row[0]:
                    self._last_sync_timestamp = str(row[0])
                    return self._last_sync_timestamp
                return None
            finally:
                conn.close()

    def update_last_sync_timestamp(self, timestamp: str) -> None:
        with self.lock:
            conn = self._get_connection()
            cursor = conn.cursor()
            try:
                cursor.execute(
                    """
                    INSERT INTO sync_metadata (key, val) VALUES ('last_synced_at', ?)
                    ON CONFLICT(key) DO UPDATE SET val = excluded.val
                    """,
                    (timestamp,),
                )
                conn.commit()
                self._last_sync_timestamp = timestamp
                self._pending_sync_timestamp = None
            except Exception:
                conn.rollback()
                logger.exception("Failed to save sync timestamp")
            finally:
                conn.close()

    def log_authentication_event(
        self,
        user_id: Optional[int],
        auth_status: str,
        confidence_score: Optional[float],
        timestamp: Any,
    ) -> int:
        with self.lock:
            conn = self._get_connection()
            cursor = conn.cursor()
            try:
                ts = timestamp.isoformat() if hasattr(timestamp, "isoformat") else str(timestamp)
                cursor.execute(
                    """
                    INSERT INTO device_auth_logs (sync_key, user_id, auth_status, confidence_score, timestamp, sync_status)
                    VALUES (?, ?, ?, ?, ?, 0)
                    """,
                    (generate_sync_key(), user_id, auth_status.upper(), confidence_score, ts),
                )
                conn.commit()
                return int(cursor.lastrowid)
            except Exception:
                conn.rollback()
                logger.exception("Failed to buffer authentication log locally")
                raise
            finally:
                conn.close()

    def get_unsynced_logs(self) -> List[Dict[str, Any]]:
        with self.lock:
            conn = self._get_connection()
            cursor = conn.cursor()
            try:
                if backfill_missing_sync_keys(cursor, "device_auth_logs"):
                    conn.commit()
                cursor.execute(
                    """
                    SELECT
                        log_id,
                        sync_key,
                        user_id,
                        auth_status,
                        confidence_score,
                        face_count,
                        reason,
                        spoofing_checked,
                        spoofing_passed,
                        timestamp,
                        image_path,
                        node_id,
                        policy_version,
                        decision_reason,
                        correlation_id
                    FROM device_auth_logs
                    WHERE sync_status = 0
                    ORDER BY timestamp ASC
                    """
                )
                return [
                    {
                        "log_id": row[0],
                        "sync_key": row[1],
                        "user_id": row[2],
                        "auth_status": row[3],
                        "confidence_score": row[4],
                        "face_count": row[5],
                        "reason": row[6],
                        "spoofing_checked": row[7],
                        "spoofing_passed": row[8],
                        "timestamp": row[9],
                        "image_path": row[10],
                        "node_id": row[11],
                        "policy_version": row[12],
                        "decision_reason": row[13],
                        "correlation_id": row[14],
                    }
                    for row in cursor.fetchall()
                ]
            except Exception:
                logger.exception("Error fetching unsynced logs")
                return []
            finally:
                conn.close()

    def mark_logs_as_synced(self, log_ids: List[int]) -> None:
        if not log_ids:
            return
        with self.lock:
            conn = self._get_connection()
            cursor = conn.cursor()
            try:
                placeholders = ",".join("?" for _ in log_ids)
                cursor.execute(
                    f"""
                    UPDATE device_auth_logs
                    SET sync_status = 1, synced_at = CURRENT_TIMESTAMP
                    WHERE log_id IN ({placeholders})
                    """,
                    log_ids,
                )
                conn.commit()
            except Exception:
                conn.rollback()
                logger.exception("Failed to commit local sync status update")
                raise
            finally:
                conn.close()

    def log_surveillance_event(
        self,
        user_id: Optional[int],
        recognition_status: str,
        confidence_score: Optional[float],
        matched_template: Optional[str] = None,
        face_count: int = 1,
        bbox: Optional[Any] = None,
        image_path: Optional[str] = None,
        timestamp: Any = None,
    ) -> int:
        with self.lock:
            conn = self._get_connection()
            cursor = conn.cursor()
            try:
                ts = timestamp.isoformat() if hasattr(timestamp, "isoformat") else str(timestamp or datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None).isoformat())
                bbox_value = bbox if isinstance(bbox, str) or bbox is None else json.dumps(bbox)
                cursor.execute(
                    """
                    INSERT INTO device_surveillance_logs (
                        sync_key,
                        user_id,
                        recognition_status,
                        confidence_score,
                        matched_template,
                        face_count,
                        bbox,
                        timestamp,
                        image_path,
                        sync_status
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                    """,
                    (
                        generate_sync_key(),
                        user_id,
                        recognition_status.upper(),
                        confidence_score,
                        matched_template,
                        int(face_count),
                        bbox_value,
                        ts,
                        image_path,
                    ),
                )
                conn.commit()
                return int(cursor.lastrowid)
            except Exception:
                conn.rollback()
                logger.exception("Failed to buffer surveillance log locally")
                raise
            finally:
                conn.close()

    def get_unsynced_surveillance_logs(self) -> List[Dict[str, Any]]:
        with self.lock:
            conn = self._get_connection()
            cursor = conn.cursor()
            try:
                if backfill_missing_sync_keys(cursor, "device_surveillance_logs"):
                    conn.commit()
                cursor.execute(
                    """
                    SELECT
                        log_id,
                        sync_key,
                        user_id,
                        recognition_status,
                        confidence_score,
                        matched_template,
                        face_count,
                        bbox,
                        timestamp,
                        image_path
                    FROM device_surveillance_logs
                    WHERE sync_status = 0
                    ORDER BY timestamp ASC
                    """
                )
                return [
                    {
                        "log_id": row[0],
                        "sync_key": row[1],
                        "user_id": row[2],
                        "recognition_status": row[3],
                        "confidence_score": row[4],
                        "matched_template": row[5],
                        "face_count": row[6],
                        "bbox": self._decode_json_field(row[7]),
                        "timestamp": row[8],
                        "image_path": row[9],
                    }
                    for row in cursor.fetchall()
                ]
            except Exception:
                logger.exception("Error fetching unsynced surveillance logs")
                return []
            finally:
                conn.close()

    @staticmethod
    def _decode_json_field(value: Any) -> Any:
        if not isinstance(value, str) or not value.strip():
            return value
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value

    def mark_surveillance_logs_as_synced(self, log_ids: List[int]) -> None:
        if not log_ids:
            return
        with self.lock:
            conn = self._get_connection()
            cursor = conn.cursor()
            try:
                placeholders = ",".join("?" for _ in log_ids)
                cursor.execute(
                    f"""
                    UPDATE device_surveillance_logs
                    SET sync_status = 1, synced_at = CURRENT_TIMESTAMP
                    WHERE log_id IN ({placeholders})
                    """,
                    log_ids,
                )
                conn.commit()
            except Exception:
                conn.rollback()
                logger.exception("Failed to commit local surveillance sync status update")
                raise
            finally:
                conn.close()


    def prune_offline_outbox(self, max_rows: Optional[int] = None) -> int:
        """Keep local device_auth_logs bounded during prolonged offline periods (FIFO pruning)."""
        limit = max_rows if max_rows is not None else int(os.getenv("EDGE_MAX_OFFLINE_LOGS", "10000"))
        if limit <= 0:
            return 0
        with self.lock:
            conn = self._get_connection()
            try:
                cur = conn.cursor()
                cur.execute("SELECT COUNT(*) FROM device_auth_logs")
                total = int(cur.fetchone()[0] or 0)
                excess = total - limit
                if excess <= 0:
                    return 0
                cur.execute(
                    """
                    DELETE FROM device_auth_logs
                    WHERE log_id IN (
                        SELECT log_id FROM device_auth_logs
                        ORDER BY sync_status DESC, log_id ASC
                        LIMIT ?
                    )
                    """,
                    (excess,),
                )
                deleted = cur.rowcount or 0
                conn.commit()
                if deleted:
                    logger.warning("Pruned %s oldest local authentication logs to stay under %s-row cap", deleted, limit)
                return deleted
            except Exception:
                conn.rollback()
                return 0
            finally:
                conn.close()


class DeactivatePayload(BaseModel):
    user_id: int
    is_active: int


def create_edge_app(
    db: SQLiteEdgeDB,
    downstream_worker: Optional["DownstreamSyncWorker"] = None,
    installation_credential: str | None = None,
    device_id: str = "",
    device_secret: str = "",
) -> FastAPI:
    app = FastAPI(title="Edge Device Receiver Daemon")

    if installation_credential or device_secret:
        class _InstallationMiddleware(BaseHTTPMiddleware):
            async def dispatch(self, request: Request, call_next):
                if request.url.path == "/health":
                    return await call_next(request)

                if device_secret:
                    supplied_device_id = request.headers.get("X-Device-ID", "")
                    timestamp = request.headers.get("X-Device-Timestamp", "")
                    nonce = request.headers.get("X-Device-Nonce", "")
                    signature = request.headers.get("X-Device-Signature", "")
                    try:
                        timestamp_value = int(timestamp)
                    except (TypeError, ValueError):
                        return JSONResponse({"detail": "Invalid device timestamp"}, status_code=401)
                    if (
                        supplied_device_id != device_id
                        or not nonce
                        or len(nonce) < 16
                        or len(nonce) > 128
                        or abs(time.time() - timestamp_value) > 300
                    ):
                        return JSONResponse({"detail": "Invalid signed edge request"}, status_code=401)
                    body = await request.body()
                    canonical = "\n".join(
                        (
                            request.method.upper(),
                            request.url.path,
                            request.url.query,
                            timestamp,
                            nonce,
                            hashlib.sha256(body).hexdigest(),
                        )
                    ).encode()
                    expected = base64.urlsafe_b64encode(
                        hmac.new(device_secret.encode(), canonical, hashlib.sha256).digest()
                    ).decode().rstrip("=")
                    if not signature or not hmac.compare_digest(expected, signature):
                        return JSONResponse({"detail": "Invalid device signature"}, status_code=401)
                    if not db.consume_control_nonce(nonce, timestamp_value + 300):
                        return JSONResponse({"detail": "Replayed device request"}, status_code=401)
                elif request.headers.get("X-Installation-Credential") != installation_credential:
                    return JSONResponse({"detail": "Installation authentication required"}, status_code=401)
                return await call_next(request)
        app.add_middleware(_InstallationMiddleware)

    @app.post("/api/edge/deactivate")
    def handle_deactivation(payload: DeactivatePayload) -> Dict[str, str]:
        if payload.is_active != 0:
            raise HTTPException(status_code=400, detail="Invalid sync command payload")

        success = db.deactivate_user_instantly(payload.user_id)
        if success:
            return {"status": "success", "message": f"User {payload.user_id} deactivated locally"}
        return {"status": "not_found", "message": f"User {payload.user_id} not cached locally"}

    @app.post("/api/edge/trigger-sync")
    def handle_trigger_sync() -> Dict[str, str]:
        if downstream_worker is None:
            logger.warning("Trigger-sync received but no downstream worker is wired")
            return {"status": "skipped", "message": "No downstream worker available"}

        thread = threading.Thread(target=downstream_worker.perform_sync, daemon=True)
        thread.start()
        return {"status": "triggered", "message": "Immediate delta sync initiated"}

    return app


class DownstreamSyncWorker:
    """Polls cloud database deltas into the local SQLite cache."""

    def __init__(
        self,
        db: SQLiteEdgeDB,
        cloud_url: str,
        poll_interval_sec: int = 60,
        device_id: str = "",
        device_secret: str = "",
        allow_insecure_loopback: bool = False,
        ws_poll_interval_sec: int = 120,
    ) -> None:
        self.db = db
        self.cloud_url = cloud_url.rstrip("/")
        validate_cloud_url(cloud_url, allow_insecure_loopback)
        self.device_secret = device_secret or os.getenv("EDGE_SYNC_DEVICE_SECRET", "")
        self.device_id = device_id or os.getenv("EDGE_SYNC_DEVICE_ID", "")
        self.poll_interval = poll_interval_sec
        self.ws_poll_interval = ws_poll_interval_sec
        self.ws_status_fn = None
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=3)

    def _next_poll_interval(self) -> int:
        base = max(1, int(self.poll_interval))
        if callable(self.ws_status_fn) and self.ws_status_fn():
            max_age = configured_max_policy_age_seconds() or 300
            safe_ws_cap = max(30, max_age // 2)
            target = min(max(30, int(self.ws_poll_interval)), safe_ws_cap)
            return max(base, target)
        return base

    def _run_loop(self) -> None:
        try:
            self.perform_startup_cleanup()
        except Exception:
            logger.exception("Error performing startup cleanup")

        while not self._stop_event.is_set():
            try:
                self.perform_sync()
            except Exception:
                logger.exception("Sync error in background downstream loop")
            self._stop_event.wait(self._next_poll_interval())

    def perform_startup_cleanup(self) -> None:
        url = f"{self.cloud_url}/api/sync/downstream/user-ids"
        try:
            logger.info("Syncing cloud database baseline for deleted users at startup")
            response = requests.get(url, headers=signed_headers(self.device_secret, self.device_id, "GET", url), timeout=10.0)
            if response.status_code != 200:
                logger.warning("Startup cleanup skipped, cloud returned HTTP %s", response.status_code)
                return

            cloud_user_ids = {int(user_id) for user_id in response.json()}
            local_user_ids = self.db.get_local_user_ids()
            orphaned_ids = [user_id for user_id in local_user_ids if user_id not in cloud_user_ids]
            if orphaned_ids:
                self.db.delete_users_locally(orphaned_ids)
                logger.info("Startup cleanup deleted %s orphaned users", len(orphaned_ids))
            else:
                logger.info("Startup cleanup found no orphaned local users")
        except Exception:
            logger.exception("Network error during startup user validation")

    def perform_sync(self) -> None:
        # Request access_control module templates from cloud (openvc_sface embeddings)
        params: Dict[str, str] = {"module": "access_control"}
        last_sync = self.db.get_last_sync_timestamp()
        policy_meta = self.db.get_policy_metadata()
        local_policy_version = policy_meta.get("policy_version")
        if last_sync:
            params["last_synced_at"] = last_sync
            if local_policy_version:
                params["known_policy_version"] = local_policy_version

        url = f"{self.cloud_url}/api/sync/downstream/delta"
        try:
            response = requests.get(url, params=params, headers=signed_headers(self.device_secret, self.device_id, "GET", url, params=params), timeout=10.0)
            if response.status_code != 200:
                logger.error("Cloud returned downstream sync HTTP %s", response.status_code)
                return

            data = response.json()
            users = data.get("users", [])
            deleted_ids = data.get("deleted_user_ids", [])
            incoming_node_id = data.get("node_id")
            incoming_version = data.get("policy_version")
            incoming_synced_at = data.get("policy_synced_at") or data.get("timestamp")
            timestamp = data.get("timestamp")
            policy_unchanged = bool(data.get("policy_unchanged"))

            db_modified = False
            if users:
                self.db.save_users_delta(users)
                db_modified = True

            metadata_matches = (
                incoming_version is not None
                and incoming_version == local_policy_version
                and (
                    (incoming_node_id is None and policy_meta.get("cloud_node_id") is None)
                    or (incoming_node_id is not None and str(incoming_node_id) == policy_meta.get("cloud_node_id"))
                )
                and (not self.device_id or self.device_id == policy_meta.get("cloud_device_id"))
            )

            wrote_policy_metadata = False
            if policy_unchanged:
                # Cloud omitted unchanged snapshot arrays; only write metadata if node/device binding changed.
                if not metadata_matches:
                    self.db.save_policy_metadata(
                        node_id=incoming_node_id,
                        policy_version=incoming_version,
                        synced_at=incoming_synced_at,
                        device_id=self.device_id,
                    )
                    wrote_policy_metadata = True
                    db_modified = True
            elif not (metadata_matches and not users and not deleted_ids):
                self.db.save_authorization_snapshot(
                    data.get("roles", []),
                    data.get("user_roles", data.get("device_user_roles", [])),
                    rbac=data.get("node_rbac", []),
                    device_rbac=data.get("device_rbac") if "device_rbac" in data else None,
                    node_user_access=data.get("node_user_access") if "node_user_access" in data else None,
                    device_user_access=data.get("device_user_access") if "device_user_access" in data else None,
                )
                self.db.save_policy_metadata(
                    node_id=incoming_node_id,
                    policy_version=incoming_version,
                    synced_at=incoming_synced_at,
                    device_id=self.device_id,
                )
                wrote_policy_metadata = True
                db_modified = True

            if deleted_ids:
                self.db.delete_users_locally(deleted_ids)
                db_modified = True

            if db_modified:
                if timestamp:
                    self.db.update_last_sync_timestamp(timestamp)
                if not wrote_policy_metadata:
                    self.db.record_idle_sync_heartbeat(
                        policy_version=incoming_version,
                        policy_synced_at=incoming_synced_at,
                        node_id=incoming_node_id,
                        device_id=self.device_id,
                    )
            else:
                # Zero-write idle poll: advance sync cursor and policy freshness lease in RAM only.
                self.db.record_idle_sync_heartbeat(
                    timestamp=timestamp,
                    policy_version=incoming_version,
                    policy_synced_at=incoming_synced_at,
                    node_id=incoming_node_id,
                    device_id=self.device_id,
                )

            remote_access_cfg = data.get("access_config")
            if isinstance(remote_access_cfg, dict) and remote_access_cfg:
                from .config import sync_access_config_overrides
                applied, changed = sync_access_config_overrides(remote_access_cfg)
                door_mode = remote_access_cfg.get("door_mode")
                if door_mode:
                    try:
                        from .hardware.door_controller import get_door_controller
                        ctrl = get_door_controller()
                        if ctrl.mode.value != str(door_mode).strip().upper():
                            ctrl.set_mode(str(door_mode), reason="cloud_sync_reconcile")
                    except Exception:
                        logger.debug("Failed to reconcile door_mode from delta sync", exc_info=True)
                cb = getattr(self, "on_config_update", None)
                if callable(cb) and changed:
                    cb(applied)
        except requests.exceptions.RequestException as exc:
            logger.warning("Downstream cloud sync offline (%s: %s). Operating in local offline mode.", url, type(exc).__name__)
        except Exception:
            logger.exception("Downstream sync unexpected error")


class UpstreamSyncClient:
    """Sends device heartbeats and replays unsynced edge logs to the cloud."""

    def __init__(
        self,
        db: SQLiteEdgeDB,
        cloud_url: str,
        device_id: str,
        device_name: str,
        local_ip: str,
        local_port: int = 8000,
        log_push_interval_sec: int = 60,
        device_secret: str = "",
        allow_insecure_loopback: bool = False,
    ) -> None:
        self.db = db
        self.cloud_url = cloud_url.rstrip("/")
        validate_cloud_url(cloud_url, allow_insecure_loopback)
        self.device_id = device_id
        self.device_secret = device_secret or os.getenv("EDGE_SYNC_DEVICE_SECRET", "")
        self.device_name = device_name
        self.local_ip = local_ip
        self.local_port = local_port
        self.log_push_interval = log_push_interval_sec
        self.is_online = False
        self._stop_event = threading.Event()
        self._heartbeat_thread: Optional[threading.Thread] = None
        self._replay_thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._heartbeat_thread and self._heartbeat_thread.is_alive():
            return
        self._stop_event.clear()
        self._heartbeat_thread = threading.Thread(target=self._run_heartbeat_loop, daemon=True)
        self._replay_thread = threading.Thread(target=self._run_replay_loop, daemon=True)
        self._heartbeat_thread.start()
        self._replay_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._heartbeat_thread:
            self._heartbeat_thread.join(timeout=3)
        if self._replay_thread:
            self._replay_thread.join(timeout=3)

    def _run_heartbeat_loop(self) -> None:
        while not self._stop_event.is_set():
            self._check_connection_and_heartbeat()
            self._stop_event.wait(30)

    def _check_connection_and_heartbeat(self) -> None:
        url = f"{self.cloud_url}/api/sync/upstream/heartbeat"
        cached_users = None
        pending_logs = None
        last_sync_at = None
        try:
            cached_users = self.db.count_local_users()
            pending_logs = self.db.count_unsynced_logs()
            last_sync_at = self.db.get_last_sync_timestamp()
        except Exception:
            logger.debug("Could not gather local DB metrics for heartbeat", exc_info=True)
        payload = {
            "device_id": self.device_id,
            "device_name": self.device_name,
            "ip_address": f"{self.local_ip}:{self.local_port}",
            "app_version": "access-control-1.0",
            "embedding_model": DEFAULT_EMBEDDING_MODEL,
            "cached_users": cached_users,
            "pending_logs": pending_logs,
            "last_sync_at": last_sync_at,
            "ws_connected": bool(getattr(self, "ws_status_fn", lambda: False)()),
            "device_utc_time": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }
        try:
            body = json.dumps(payload, separators=(",", ":")).encode()
            response = requests.post(url, data=body, headers={**signed_headers(self.device_secret, self.device_id, "POST", url, body), "Content-Type": "application/json"}, timeout=5.0)
            online = response.status_code == 200
            if online:
                try:
                    srv_time = response.json().get("server_utc_time")
                    if srv_time:
                        parsed = datetime.datetime.fromisoformat(str(srv_time).replace("Z", "+00:00"))
                        if parsed.tzinfo is None:
                            parsed = parsed.replace(tzinfo=datetime.timezone.utc)
                        skew = abs((datetime.datetime.now(datetime.timezone.utc) - parsed).total_seconds())
                        if skew > 60:
                            logger.warning("Clock skew detected (%.1fs vs cloud); check NTP synchronization", skew)
                except Exception:
                    pass
            if online and not self.is_online:
                logger.info("Cloud link restored; sync status ONLINE")
            if not online and self.is_online:
                logger.warning("Cloud heartbeat failed; sync status OFFLINE")
            self.is_online = online
        except Exception:
            if self.is_online:
                logger.warning("Cloud connection dropped; sync status OFFLINE")
            self.is_online = False

    def _run_replay_loop(self) -> None:
        while not self._stop_event.is_set():
            if self.is_online:
                try:
                    self.replay_pending_logs()
                except Exception:
                    logger.exception("Error in chronological log replay queue")
            try:
                self.db.prune_offline_outbox()
            except Exception:
                logger.warning("Failed to prune offline outbox during replay loop", exc_info=True)
            self._stop_event.wait(self.log_push_interval)

    def replay_pending_logs(self) -> None:
        self.replay_pending_authentication_logs()
        self.replay_pending_surveillance_logs()
        self.replay_pending_clips()

    def replay_pending_clips(self) -> None:
        if not hasattr(self.db, "get_pending_clips"):
            return
        pending_clips = self.db.get_pending_clips(limit=2)
        if not pending_clips:
            return
        url = f"{self.cloud_url}/api/sync/upstream/surveillance-clips"
        for clip in pending_clips:
            mp4_path = Path(clip["file_path"]).expanduser()
            if not mp4_path.exists() or not mp4_path.is_file():
                self.db.mark_clip_synced(clip["sync_key"])
                continue
            try:
                video_b64 = base64.b64encode(mp4_path.read_bytes()).decode("ascii")
            except OSError:
                continue
            thumb_b64, _ = self._read_image_payload(clip.get("thumbnail_path"))
            try:
                appearances = json.loads(clip.get("appearances_json") or "[]")
            except Exception:
                appearances = []
            payload = {
                "sync_key": clip["sync_key"],
                "device_id": self.device_id,
                "start_time": clip["start_time"],
                "end_time": clip["end_time"],
                "duration_seconds": float(clip.get("duration_seconds") or 0.0),
                "fps": float(clip.get("fps") or 10.0),
                "resolution": clip.get("resolution") or "",
                "person_count": int(clip.get("person_count") or 0),
                "recognized_count": int(clip.get("recognized_count") or 0),
                "has_unknown": bool(clip.get("has_unknown")),
                "trigger_type": clip.get("trigger_type") or "CONTINUOUS",
                "appearances": appearances,
                "video_b64": video_b64,
                "video_filename": mp4_path.name,
                "thumbnail_b64": thumb_b64,
            }
            try:
                resp = signed_request(
                    method="POST",
                    url=url,
                    device_id=self.device_id,
                    device_secret=self.device_secret,
                    payload=payload,
                    timeout=90.0,
                )
                if resp.status_code == 200:
                    self.db.mark_clip_synced(clip["sync_key"])
                    try:
                        mp4_path.unlink(missing_ok=True)
                        if clip.get("thumbnail_path"):
                            Path(clip["thumbnail_path"]).expanduser().unlink(missing_ok=True)
                    except OSError:
                        pass
                    logger.info("Uploaded access-control clip %s to cloud", clip["sync_key"])
                else:
                    logger.error("Cloud returned clip upload HTTP %s", resp.status_code)
            except Exception:
                logger.exception("Failed uploading access-control clip %s", clip["sync_key"])

    def replay_pending_authentication_logs(self) -> None:
        pending_logs = self.db.get_unsynced_logs()
        if not pending_logs:
            return

        payload_logs = []
        log_id_mapping = {}
        for index, log in enumerate(pending_logs):
            image_b64, image_filename = self._read_image_payload(log.get("image_path"))
            payload_logs.append(
                {
                    "sync_key": log["sync_key"],
                    "user_id": log["user_id"],
                    "device_id": self.device_id,
                    "auth_status": log["auth_status"],
                    "confidence_score": log["confidence_score"],
                    "face_count": log["face_count"],
                    "reason": log["reason"],
                    "spoofing_checked": log["spoofing_checked"],
                    "spoofing_passed": log["spoofing_passed"],
                    "timestamp": log["timestamp"],
                    "image_path": log["image_path"],
                    "image_b64": image_b64,
                    "image_filename": image_filename,
                    "node_id": log.get("node_id"),
                    "policy_version": log.get("policy_version"),
                    "decision_reason": log.get("decision_reason"),
                    "correlation_id": log.get("correlation_id"),
                }
            )
            log_id_mapping[index] = log["log_id"]

        url = f"{self.cloud_url}/api/sync/upstream/logs"
        try:
            import json
            body = json.dumps({"logs": payload_logs}, separators=(",", ":")).encode()
            response = requests.post(url, data=body, headers={**signed_headers(self.device_secret, self.device_id, "POST", url, body), "Content-Type": "application/json"}, timeout=15.0)
            if response.status_code != 200:
                logger.error("Cloud returned upstream sync HTTP %s", response.status_code)
                return

            result = response.json()
            successful_indices = result.get("successful_indices", [])
            synced_ids = [log_id_mapping[index] for index in successful_indices if index in log_id_mapping]
            if synced_ids:
                self.db.mark_logs_as_synced(synced_ids)
                logger.info("Replay sync completed for %s auth logs", len(synced_ids))
        except Exception:
            logger.exception("Upstream transmission timeout during log replay")

    def replay_pending_surveillance_logs(self) -> None:
        pending_logs = self.db.get_unsynced_surveillance_logs()
        if not pending_logs:
            return

        payload_logs = []
        log_id_mapping = {}
        for index, log in enumerate(pending_logs):
            image_b64, image_filename = self._read_image_payload(log.get("image_path"))
            payload_logs.append(
                {
                    "sync_key": log["sync_key"],
                    "user_id": log["user_id"],
                    "device_id": self.device_id,
                    "recognition_status": log["recognition_status"],
                    "confidence_score": log["confidence_score"],
                    "matched_template": log["matched_template"],
                    "face_count": log["face_count"],
                    "bbox": log["bbox"],
                    "timestamp": log["timestamp"],
                    "image_path": log["image_path"],
                    "image_b64": image_b64,
                    "image_filename": image_filename,
                }
            )
            log_id_mapping[index] = log["log_id"]

        url = f"{self.cloud_url}/api/sync/upstream/surveillance-logs"
        try:
            import json
            body = json.dumps({"logs": payload_logs}, separators=(",", ":")).encode()
            response = requests.post(url, data=body, headers={**signed_headers(self.device_secret, self.device_id, "POST", url, body), "Content-Type": "application/json"}, timeout=30.0)
            if response.status_code != 200:
                logger.error("Cloud returned surveillance upstream sync HTTP %s", response.status_code)
                return

            result = response.json()
            successful_indices = result.get("successful_indices", [])
            synced_ids = [log_id_mapping[index] for index in successful_indices if index in log_id_mapping]
            if synced_ids:
                self.db.mark_surveillance_logs_as_synced(synced_ids)
                logger.info("Replay sync completed for %s surveillance logs", len(synced_ids))
        except Exception:
            logger.exception("Upstream transmission timeout during surveillance log replay")

    @staticmethod
    def _read_image_payload(image_path: Optional[str]) -> tuple[Optional[str], Optional[str]]:
        if not image_path:
            return None, None
        path = Path(image_path).expanduser()
        if not path.exists() or not path.is_file():
            return None, path.name
        try:
            return base64.b64encode(path.read_bytes()).decode("ascii"), path.name
        except OSError:
            logger.exception("Failed to read surveillance snapshot %s", path)
            return None, path.name


def _find_available_sync_port(host: str, starting_port: int, max_attempts: int = 20) -> int:
    """Find an open TCP port for the local sync receiver starting from starting_port."""
    import socket

    bind_host = "" if host == "0.0.0.0" else host
    for p in range(starting_port, starting_port + max_attempts):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind((bind_host, p))
                return p
        except OSError:
            continue
    return starting_port


class EdgeWebSocketClient:
    """Maintains an outbound WebSocket control channel to the cloud for instant push behind NAT."""

    def __init__(
        self,
        *,
        cloud_url: str,
        device_id: str,
        device_secret: str,
        on_deactivate,
        on_trigger_sync,
        on_rotate_secret=None,
    ) -> None:
        self.cloud_url = cloud_url.rstrip("/")
        self.device_id = device_id
        self.device_secret = device_secret
        self._on_deactivate = on_deactivate
        self._on_trigger_sync = on_trigger_sync
        self._on_rotate_secret = on_rotate_secret
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._ws_lock = threading.Lock()
        self._active_ws: Any = None
        self._on_surveillance_action = None
        self.connected = False
        self.streaming_active = False
        self.stream_fps: float = 5.0
        self.stream_width: int = 640

    def send_live_frame(self, payload: Dict[str, Any]) -> bool:
        """Push a live JPEG frame + on-screen detections packet over the active WebSocket."""
        with self._ws_lock:
            ws = self._active_ws
            if ws is None or not self.connected:
                return False
            try:
                ws.send(json.dumps(payload))
                return True
            except Exception:
                return False

    def start(self) -> None:
        if not self.device_secret or not self.cloud_url or not self.device_id:
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="edge-ws-client")
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self.connected = False
        if self._thread:
            self._thread.join(timeout=3)

    def _ws_urls(self) -> tuple[str, str]:
        http_url = f"{self.cloud_url}/api/sync/downstream/ws"
        if http_url.startswith("https://"):
            ws_url = "wss://" + http_url[len("https://"):]
        elif http_url.startswith("http://"):
            ws_url = "ws://" + http_url[len("http://"):]
        else:
            ws_url = http_url
        return http_url, ws_url

    def _handle_message(self, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except Exception:
            return
        msg_type = msg.get("type")
        if msg_type == "deactivate" and msg.get("user_id") is not None:
            try:
                self._on_deactivate(int(msg["user_id"]))
            except Exception:
                logger.exception("WebSocket deactivate handler failed")
        elif msg_type == "trigger_sync":
            try:
                threading.Thread(target=self._on_trigger_sync, daemon=True).start()
            except Exception:
                logger.exception("WebSocket trigger_sync handler failed")
        elif msg_type == "rotate_secret" and msg.get("device_secret") and callable(self._on_rotate_secret):
            try:
                new_secret = str(msg["device_secret"]).strip()
                if len(new_secret) >= 32:
                    self._on_rotate_secret(new_secret)
                    self.device_secret = new_secret
            except Exception:
                logger.exception("WebSocket rotate_secret handler failed")
        elif msg_type == "config_update" and isinstance(msg.get("access_config"), dict):
            try:
                from .config import sync_access_config_overrides
                applied, changed = sync_access_config_overrides(msg["access_config"])
                door_mode = msg["access_config"].get("door_mode")
                if door_mode:
                    from .hardware.door_controller import get_door_controller
                    get_door_controller().set_mode(str(door_mode), reason="cloud_config_sync")
                cb = getattr(self, "_on_config_update", None)
                if callable(cb) and changed:
                    cb(applied)
                logger.info("Applied live cloud access_config update via WebSocket (%s keys, changed=%s)", len(applied), changed)
            except Exception:
                logger.exception("WebSocket config_update handler failed")
        elif msg_type == "remote_unlock":
            try:
                from .hardware.door_controller import get_door_controller
                duration = msg.get("duration_seconds")
                force = bool(msg.get("force", False))
                actor = str(msg.get("actor") or "admin")
                reason = str(msg.get("reason") or "remote_unlock")
                unlocked = get_door_controller().unlock(
                    duration=float(duration) if duration is not None else None,
                    force=force,
                )
                logger.warning(
                    "Remote unlock command executed (unlocked=%s, duration=%s, actor=%s, reason=%s)",
                    unlocked,
                    duration,
                    actor,
                    reason,
                )
            except Exception:
                logger.exception("WebSocket remote_unlock handler failed")
        elif msg_type == "set_door_mode" and msg.get("mode"):
            try:
                from .hardware.door_controller import get_door_controller
                mode = str(msg["mode"]).strip().upper()
                reason = str(msg.get("reason") or "")
                actor = str(msg.get("actor") or "admin")
                state = get_door_controller().set_mode(mode, reason=reason)
                logger.warning(
                    "Remote set_door_mode executed (mode=%s, state=%s, actor=%s, reason=%s)",
                    state.get("mode"),
                    state.get("state"),
                    actor,
                    reason,
                )
            except Exception:
                logger.exception("WebSocket set_door_mode handler failed")
        elif msg_type == "device_command" and msg.get("command"):
            try:
                cmd = str(msg["command"]).strip().lower()
                actor = str(msg.get("actor") or "admin")
                logger.warning("Remote device_command received: %s (actor=%s)", cmd, actor)
                if cmd == "force_sync":
                    threading.Thread(target=self._on_trigger_sync, daemon=True).start()
                elif cmd == "restart_service":
                    # Clean exit so systemd Restart=always brings the service back up cleanly
                    threading.Timer(0.5, lambda: os._exit(0)).start()
                elif cmd == "reboot":
                    if os.getenv("EDGE_ALLOW_REMOTE_REBOOT", "false").strip().lower() in {"1", "true", "yes", "on"}:
                        import subprocess
                        threading.Timer(1.0, lambda: subprocess.Popen(["sudo", "reboot"])).start()
                    else:
                        logger.warning("Remote reboot ignored (set EDGE_ALLOW_REMOTE_REBOOT=true to enable)")
            except Exception:
                logger.exception("WebSocket device_command handler failed")
        elif msg_type == "start_stream":
            self.streaming_active = True
            self.stream_fps = max(1.0, min(15.0, float(msg.get("fps") or 5.0)))
            self.stream_width = max(320, min(1280, int(msg.get("width") or 640)))
        elif msg_type == "stop_stream":
            self.streaming_active = False
        elif msg_type in {"manual_record", "take_snapshot"} and callable(self._on_surveillance_action):
            try:
                threading.Thread(target=self._on_surveillance_action, args=(msg_type, msg), daemon=True).start()
            except Exception:
                logger.exception("WebSocket surveillance action handler failed")

    def _run_loop(self) -> None:
        try:
            from websockets.sync.client import connect as ws_connect
        except Exception:
            logger.warning("websockets package unavailable; falling back to polling only")
            return

        backoff = 1.0
        while not self._stop_event.is_set():
            http_url, ws_url = self._ws_urls()
            try:
                headers = signed_headers(self.device_secret, self.device_id, "GET", http_url)
                with ws_connect(ws_url, additional_headers=headers, open_timeout=8, ping_interval=20, ping_timeout=10) as ws:
                    with self._ws_lock:
                        self._active_ws = ws
                    self.connected = True
                    backoff = 1.0
                    logger.info("Edge WebSocket control channel connected to %s", ws_url)
                    while not self._stop_event.is_set():
                        try:
                            raw = ws.recv(timeout=25)
                        except TimeoutError:
                            with self._ws_lock:
                                ws.send(json.dumps({"type": "ping"}))
                            continue
                        if isinstance(raw, bytes):
                            raw = raw.decode("utf-8", errors="ignore")
                        if raw:
                            self._handle_message(raw)
            except Exception as exc:
                if not self._stop_event.is_set():
                    logger.debug("Edge WebSocket disconnected (%s); retrying in %.1fs", type(exc).__name__, backoff)
            finally:
                with self._ws_lock:
                    self._active_ws = None
                self.connected = False
                self.streaming_active = False
            self._stop_event.wait(backoff)
            backoff = min(backoff * 2.0, 30.0)


class SyncEngine:
    """Owns all background sync components for a pipeline process."""

    def __init__(
        self,
        db_path: str | Path,
        cloud_url: str,
        device_id: str,
        device_name: str,
        local_ip: str,
        local_port: int,
        downstream_poll_interval_sec: int,
        log_push_interval_sec: int,
        enabled: bool = True,
        device_secret: str = "",
        allow_insecure_loopback: bool = False,
        remote_api_enabled: bool = False,
        installation_credential: str = "",
        database_encryption_key: str = "",
        ws_poll_interval_sec: int = 120,
    ) -> None:
        self.db_path = Path(db_path)
        self.cloud_url = cloud_url
        self.device_id = device_id
        self.device_name = device_name
        self.local_ip = local_ip
        self.local_port = local_port
        self.downstream_poll_interval_sec = downstream_poll_interval_sec
        self.ws_poll_interval_sec = ws_poll_interval_sec
        self.log_push_interval_sec = log_push_interval_sec
        self.enabled = enabled
        self.device_secret = device_secret
        self.allow_insecure_loopback = allow_insecure_loopback
        self.remote_api_enabled = remote_api_enabled
        self.installation_credential = installation_credential
        self.database_encryption_key = database_encryption_key
        self.db: Optional[SQLiteEdgeDB] = None
        self.downstream: Optional[DownstreamSyncWorker] = None
        self.upstream: Optional[UpstreamSyncClient] = None
        self.ws_client: Optional[EdgeWebSocketClient] = None
        self._server: Optional[uvicorn.Server] = None
        self._server_thread: Optional[threading.Thread] = None
        self._running = False
        self.configured_local_port = local_port
        self.actual_sync_port: Optional[int] = None

    @classmethod
    def from_config(cls, config: Any) -> "SyncEngine":
        return cls(
            db_path=config.database_path,
            cloud_url=config.sync_cloud_url,
            device_id=config.sync_device_id,
            device_name=config.sync_device_name,
            local_ip=config.sync_local_ip,
            local_port=config.sync_local_port,
            downstream_poll_interval_sec=config.sync_downstream_poll_seconds,
            ws_poll_interval_sec=getattr(config, "sync_ws_poll_seconds", 120),
            log_push_interval_sec=config.sync_log_push_interval_seconds,
            enabled=config.sync_enabled,
            device_secret=config.sync_device_secret,
            allow_insecure_loopback=config.allow_insecure_loopback,
            remote_api_enabled=config.remote_api_enabled,
            installation_credential=config.installation_credential,
            database_encryption_key=config.database_encryption_key,
        )

    def start(self) -> None:
        if not self.enabled:
            logger.info("Sync engine disabled by configuration")
            return
        if self._running:
            return

        self.db = SQLiteEdgeDB(self.db_path, encryption_key=self.database_encryption_key)
        self.downstream = DownstreamSyncWorker(
            self.db,
            cloud_url=self.cloud_url,
            poll_interval_sec=self.downstream_poll_interval_sec,
            ws_poll_interval_sec=self.ws_poll_interval_sec,
            device_id=self.device_id,
            device_secret=self.device_secret,
            allow_insecure_loopback=self.allow_insecure_loopback,
        )
        # Reserve/select the listener before constructing the client so the
        # heartbeat advertises the port that the receiver actually binds.
        if self.local_ip not in {"127.0.0.1", "localhost", "::1"} and not getattr(self, "remote_api_enabled", False):
            raise ValueError("Edge sync receiver is loopback-only unless remote mode is explicitly enabled")
        actual_sync_port = _find_available_sync_port(self.local_ip, self.configured_local_port)
        self.actual_sync_port = actual_sync_port
        if actual_sync_port != self.configured_local_port:
            logger.info("Sync receiver port %s in use; using free port %s", self.configured_local_port, actual_sync_port)

        self.upstream = UpstreamSyncClient(
            self.db,
            cloud_url=self.cloud_url,
            device_id=self.device_id,
            device_name=self.device_name,
            local_ip=self.local_ip,
            local_port=actual_sync_port,
            log_push_interval_sec=self.log_push_interval_sec,
            device_secret=self.device_secret,
            allow_insecure_loopback=self.allow_insecure_loopback,
        )

        app = create_edge_app(
            self.db,
            downstream_worker=self.downstream,
            installation_credential=self.installation_credential if self.remote_api_enabled else None,
            device_id=self.device_id,
            device_secret=self.device_secret,
        )
        uvicorn_config = uvicorn.Config(app, host=self.local_ip, port=actual_sync_port, log_level="warning")
        self._server = uvicorn.Server(uvicorn_config)

        def _apply_rotated_secret(new_secret: str) -> None:
            from .config import persist_runtime_configuration
            persist_runtime_configuration(
                cloud_url=self.cloud_url,
                device_id=self.device_id,
                device_secret=new_secret,
                local_ip=self.local_ip,
                remote_api_enabled=self.remote_api_enabled,
            )
            os.environ["EDGE_SYNC_DEVICE_SECRET"] = new_secret
            self.device_secret = new_secret
            if self.downstream:
                self.downstream.device_secret = new_secret
            if self.upstream:
                self.upstream.device_secret = new_secret
            logger.info("Applied remotely rotated device secret over WebSocket for %s", self.device_id)

        self.ws_client = EdgeWebSocketClient(
            cloud_url=self.cloud_url,
            device_id=self.device_id,
            device_secret=self.device_secret,
            on_deactivate=self.db.deactivate_user_instantly,
            on_trigger_sync=self.downstream.perform_sync,
            on_rotate_secret=_apply_rotated_secret,
        )
        self.recorder = None
        self._last_live_push_mono: float = 0.0
        if os.getenv("EDGE_CLIP_RECORDING_ENABLED", "true").strip().lower() in {"1", "true", "yes", "on"}:
            try:
                from .recorder import EdgeClipRecorder
                clip_dir = Path(os.getenv("EDGE_CLIP_DIR", str(Path(self.db_path).parent / "clips"))).expanduser()
                self.recorder = EdgeClipRecorder(
                    clip_dir,
                    segment_seconds=int(os.getenv("EDGE_CLIP_SEGMENT_SECONDS", "60")),
                    target_fps=float(os.getenv("EDGE_CLIP_FPS", "10.0")),
                    on_clip_finalized=self.db.enqueue_clip,
                )
            except Exception:
                logger.debug("EdgeClipRecorder initialization skipped", exc_info=True)

        def _handle_surveillance_action(action: str, msg: Dict[str, Any]) -> None:
            if action == "manual_record" and self.recorder is not None:
                self.recorder.trigger_manual_recording(int(msg.get("duration_seconds") or 30))

        self.ws_client._on_surveillance_action = _handle_surveillance_action
        ws_status_fn = lambda: bool(self.ws_client and self.ws_client.connected)
        self.upstream.ws_status_fn = ws_status_fn
        self.downstream.ws_status_fn = ws_status_fn

        self.upstream.start()
        self.downstream.start()
        self.ws_client.start()

        def _safe_run_server():
            try:
                self._server.run()
            except Exception as exc:
                logger.warning("Sync receiver server stopped: %s", exc)

        self._server_thread = threading.Thread(target=_safe_run_server, daemon=True, name="sync-receiver-server")
        self._server_thread.start()
        self._running = True
        logger.info("Sync engine started for %s using %s on port %s", self.device_id, self.db_path, actual_sync_port)

    def set_config_update_callback(self, callback) -> None:
        if self.downstream is not None:
            self.downstream.on_config_update = callback
        if self.ws_client is not None:
            self.ws_client._on_config_update = callback

    @staticmethod
    def _extract_detections(pipeline_result: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
        if not isinstance(pipeline_result, dict):
            return []
        raw_items = pipeline_result.get("results")
        if not isinstance(raw_items, list):
            if pipeline_result.get("user_id") is not None or pipeline_result.get("bbox") is not None:
                raw_items = [pipeline_result]
            else:
                raw_items = []
        detections: List[Dict[str, Any]] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            uid_raw = item.get("user_id")
            try:
                uid = int(uid_raw) if uid_raw is not None and str(uid_raw).strip() != "" else None
            except (TypeError, ValueError):
                uid = None
            conf = item.get("similarity") if item.get("similarity") is not None else item.get("confidence")
            bbox = item.get("bbox")
            detections.append(
                {
                    "track_id": item.get("track_id"),
                    "user_id": uid,
                    "recognition_status": "RECOGNIZED" if uid is not None else "UNKNOWN",
                    "confidence": round(float(conf), 3) if conf is not None else None,
                    "bbox": list(bbox) if isinstance(bbox, (list, tuple)) else None,
                }
            )
        return detections

    def publish_frame(self, frame: Any, pipeline_result: Optional[Dict[str, Any]] = None, *, fps: Optional[float] = None) -> None:
        """Feed a camera frame into continuous MP4 recording and on-demand Live Wall WS relay."""
        if frame is None or getattr(frame, "size", 0) == 0:
            return
        detections = self._extract_detections(pipeline_result)
        if self.recorder is not None:
            try:
                self.recorder.process_frame(frame, detections)
            except Exception:
                logger.debug("EdgeClipRecorder frame skipped", exc_info=True)

        ws_client = self.ws_client
        if ws_client is None or not ws_client.connected or not ws_client.streaming_active:
            return
        now_mono = time.monotonic()
        max_fps = float(os.getenv("EDGE_LIVE_STREAM_MAX_FPS", "5.0"))
        min_interval = 1.0 / max(1.0, min(max_fps, ws_client.stream_fps))
        if (now_mono - self._last_live_push_mono) < min_interval:
            return
        self._last_live_push_mono = now_mono

        try:
            import cv2 as _cv2

            fh, fw = frame.shape[:2]
            target_w = min(fw, ws_client.stream_width)
            send_frame = (
                _cv2.resize(frame, (target_w, max(1, int(fh * (target_w / max(1, fw))))))
                if target_w < fw
                else frame
            )
            quality = int(os.getenv("EDGE_LIVE_STREAM_JPEG_QUALITY", "70"))
            ok_jpg, buf = _cv2.imencode(".jpg", send_frame, [int(_cv2.IMWRITE_JPEG_QUALITY), quality])
            if ok_jpg:
                ws_client.send_live_frame(
                    {
                        "type": "live_frame",
                        "jpeg_b64": base64.b64encode(buf.tobytes()).decode("ascii"),
                        "on_screen": detections,
                        "person_count": len(detections),
                        "fps": round(float(fps), 1) if fps is not None else round(ws_client.stream_fps, 1),
                        "resolution": f"{fw}x{fh}",
                        "timestamp": datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None).isoformat() + "Z",
                    }
                )
        except Exception:
            logger.debug("Access-control live frame push skipped", exc_info=True)

    def stop(self) -> None:
        if not self._running:
            return
        if self.recorder is not None:
            try:
                self.recorder.flush()
            except Exception:
                pass
        if self.ws_client:
            self.ws_client.stop()
        if self.upstream:
            self.upstream.stop()
        if self.downstream:
            self.downstream.stop()
        if self.db:
            self.db.flush_sync_metadata()
        if self._server:
            self._server.should_exit = True
        if self._server_thread:
            self._server_thread.join(timeout=3)
        self._running = False
        logger.info("Sync engine stopped")
