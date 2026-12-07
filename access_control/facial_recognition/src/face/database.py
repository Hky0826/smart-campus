"""SQLite loader for already-enrolled device user embeddings."""

from __future__ import annotations

import base64
import json
import logging
import os
import sqlite3
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import numpy as np

from .matching import FaceTemplate, count_templates_by_user
from ...setup_sqlite import connect_edge_sqlite
from shared.edge_common.sqlite_connection import EdgeSQLiteConnectionPool
from ..utils.sync_key import generate_sync_key
from ..access_policy import (
    AccessDecision,
    _utc,
    configured_max_policy_age_seconds,
    evaluate_access,
    get_policy_freshness,
)


logger = logging.getLogger(__name__)


class DeviceUserDatabaseError(RuntimeError):
    pass


class DeviceUserRepository:
    """Reads registered user embeddings from the local SQLite edge database.

    The updated schema stores one or more embeddings per user in
    `device_user_face_embeddings`. Legacy `device_users.face_vector` layouts are
    still read so existing persisted edge databases can be migrated safely.
    """

    EMBEDDING_COLUMNS = (
        "face_vector",
        "face_vectors",
        "embedding",
        "embeddings",
        "face_embedding",
        "embedding_blob",
        "templates_json",
    )
    TEMPLATE_COLUMNS = ("template_name", "template", "pose", "pose_name", "view", "image_name")
    IDENTITY_COLUMNS = ("identity", "person_id", "email", "name", "display_name")

    def __init__(self, db_path: str | Path, encryption_key: str = "") -> None:
        self.db_path = Path(db_path)
        self.encryption_key = encryption_key
        self._cached_templates: List[FaceTemplate] | None = None
        self._cache_stamp: tuple[int, int, int, int] | None = None
        self._cache_lock = threading.Lock()
        self._pool = EdgeSQLiteConnectionPool(
            self.db_path,
            encryption_key=self.encryption_key,
            foreign_keys=False,
            wal_mode=False,
            row_factory=sqlite3.Row,
            create_parent=False,
            require_exists=True,
        )

    def invalidate_cache(self) -> None:
        with self._cache_lock:
            self._cached_templates = None
            self._cache_stamp = None

    def _connect(self) -> sqlite3.Connection:
        return self._pool.acquire()

    def close(self) -> None:
        """Close all pooled SQLite/SQLCipher handles."""
        self._pool.close()

    def __enter__(self) -> "DeviceUserRepository":
        return self

    def __exit__(self, _exc_type, _exc_val, _exc_tb) -> None:
        self.close()

    def get_status(self) -> Dict[str, object]:
        conn = self._connect()
        try:
            self._require_device_users(conn)
            templates = self.load_templates()
            counts = count_templates_by_user(templates)
            return {
                "ok": True,
                "path": str(self.db_path),
                "registered_users": len(counts),
                "templates": len(templates),
                "templates_per_user": counts,
            }
        finally:
            conn.close()

    def _current_cache_stamp(self) -> tuple[int, int, int, int] | None:
        if not self.db_path.exists():
            return None
        try:
            db_stat = self.db_path.stat()
            wal_path = self.db_path.with_name(f"{self.db_path.name}-wal")
            if wal_path.exists():
                wal_stat = wal_path.stat()
                return (db_stat.st_mtime_ns, db_stat.st_size, wal_stat.st_mtime_ns, wal_stat.st_size)
            return (db_stat.st_mtime_ns, db_stat.st_size, 0, 0)
        except OSError:
            return None

    def load_templates(self, force_reload: bool = False) -> List[FaceTemplate]:
        with self._cache_lock:
            current_stamp = self._current_cache_stamp()
            if (
                not force_reload
                and self._cached_templates is not None
                and current_stamp is not None
                and current_stamp == self._cache_stamp
            ):
                return list(self._cached_templates)

            templates = self._load_templates_from_db()
            self._cached_templates = list(templates)
            self._cache_stamp = current_stamp
            return list(self._cached_templates)

    def _load_templates_from_db(self) -> List[FaceTemplate]:
        conn = self._connect()
        try:
            columns = self._require_device_users(conn)
            tables = self._table_names(conn)
            if "device_user_face_embeddings" in tables:
                rows = conn.execute(
                    """
                    SELECT
                        u.user_id,
                        u.is_active,
                        e.template_name,
                        e.embedding
                    FROM device_user_face_embeddings e
                    INNER JOIN device_users u ON u.user_id = e.user_id
                    WHERE e.embedding IS NOT NULL AND length(e.embedding) > 0
                    ORDER BY u.user_id, e.template_name, e.model_name
                    """
                ).fetchall()
                templates = self._templates_from_embedding_rows(rows)
                if templates or "face_vector" not in columns:
                    return self._log_templates(templates)

            rows = conn.execute("SELECT * FROM device_users").fetchall()
        finally:
            conn.close()

        templates: List[FaceTemplate] = []
        embedding_columns = [c for c in self.EMBEDDING_COLUMNS if c in columns]
        if not embedding_columns:
            raise DeviceUserDatabaseError("device_users has no supported embedding column")

        for row in rows:
            row_templates = self._templates_from_row(row, columns, embedding_columns)
            templates.extend(row_templates)

        return self._log_templates(templates)

    def _log_templates(self, templates: List[FaceTemplate]) -> List[FaceTemplate]:
        counts = count_templates_by_user(templates)
        logger.info("Loaded %s registered users and %s face templates", len(counts), len(templates))
        for user_id, count in counts.items():
            logger.info("Loaded %s templates for user %s", count, user_id)
        return templates

    def evaluate_access(self, user_id: int | str, node_id: int | None = None, now=None, device_id: Optional[str] = None) -> AccessDecision:
        """Evaluate the complete, locally cached authorization snapshot."""
        try:
            conn = self._connect()
            row = conn.execute(
                "SELECT is_active, visitor_start, visitor_expiry FROM device_users WHERE user_id = ?",
                (int(user_id),),
            ).fetchone()
            if row is None:
                return AccessDecision(False, "unknown_user", node_id, None)
            user_roles = [r[0] for r in conn.execute(
                "SELECT role_id FROM device_user_roles WHERE user_id = ?", (int(user_id),)
            ).fetchall()]
            meta = {r[0]: r[1] for r in conn.execute("SELECT key, val FROM sync_metadata").fetchall()}
            configured_node = meta.get("cloud_node_id")
            effective_node = int(configured_node) if configured_node is not None else node_id

            # Device RBAC / Direct User Access check (primary)
            configured_device = meta.get("cloud_device_id") or meta.get("device_id")
            effective_device = device_id or configured_device or os.getenv("EDGE_SYNC_DEVICE_ID") or os.getenv("ACCESS_DEVICE_ID")
            allowed_roles = None
            allowed_users: list[int] | None = None

            try:
                rbac_count = conn.execute("SELECT COUNT(*) FROM device_rbac").fetchone()[0]
            except (sqlite3.OperationalError, sqlite3.DatabaseError):
                rbac_count = 0

            try:
                dev_user_count = conn.execute("SELECT COUNT(*) FROM device_user_access").fetchone()[0]
            except (sqlite3.OperationalError, sqlite3.DatabaseError):
                dev_user_count = 0

            if rbac_count > 0 or dev_user_count > 0:
                resolved_device_id = str(effective_device) if effective_device else None
                if not resolved_device_id:
                    dev_ids: set[str] = set()
                    if rbac_count > 0:
                        dev_ids.update(r[0] for r in conn.execute("SELECT DISTINCT device_id FROM device_rbac").fetchall())
                    if dev_user_count > 0:
                        dev_ids.update(r[0] for r in conn.execute("SELECT DISTINCT device_id FROM device_user_access").fetchall())
                    if len(dev_ids) == 1:
                        resolved_device_id = next(iter(dev_ids))

                if resolved_device_id:
                    dev_roles = (
                        [r[0] for r in conn.execute("SELECT role_id FROM device_rbac WHERE device_id = ?", (resolved_device_id,)).fetchall()]
                        if rbac_count > 0 else []
                    )
                    dev_users = (
                        [r[0] for r in conn.execute("SELECT user_id FROM device_user_access WHERE device_id = ?", (resolved_device_id,)).fetchall()]
                        if dev_user_count > 0 else []
                    )
                    if dev_roles or dev_users:
                        allowed_roles = dev_roles
                        allowed_users = dev_users
                else:
                    allowed_roles = []
                    allowed_users = []

            # Fallback to node_rbac + node_user_access if no device-level override is set
            if allowed_roles is None:
                allowed_roles = [r[0] for r in conn.execute(
                    "SELECT role_id FROM device_node_rbac WHERE node_id = ?", (effective_node,)
                ).fetchall()]
                try:
                    allowed_users = [r[0] for r in conn.execute(
                        "SELECT user_id FROM device_node_user_access WHERE node_id = ?", (effective_node,)
                    ).fetchall()]
                except (sqlite3.OperationalError, sqlite3.DatabaseError):
                    allowed_users = []

            policy_version = meta.get("policy_version")
            synced_at = meta.get("policy_synced_at")
            def parse(value):
                if not value:
                    return None
                from datetime import datetime
                return datetime.fromisoformat(str(value).replace("Z", "+00:00"))

            parsed_synced_at = parse(synced_at)
            lease = get_policy_freshness(self.db_path)
            if (
                lease is not None
                and policy_version
                and lease.policy_version == policy_version
                and (lease.node_id is None or lease.node_id == effective_node)
            ):
                try:
                    lease_synced_at = parse(lease.synced_at)
                except ValueError:
                    lease_synced_at = None
                if lease_synced_at is not None and (
                    parsed_synced_at is None or _utc(lease_synced_at) > _utc(parsed_synced_at)
                ):
                    parsed_synced_at = lease_synced_at

            from ..config import load_access_config_overrides
            config_overrides = load_access_config_overrides()

            has_env_max_age = (
                os.getenv("EDGE_ACCESS_MAX_POLICY_AGE_SECONDS") is not None
                or os.getenv("EDGE_ACCESS_POLICY_MAX_AGE_SECONDS") is not None
            )
            if has_env_max_age:
                max_age = configured_max_policy_age_seconds()
            else:
                override_max_age = config_overrides.get("policy_max_age_seconds")
                if override_max_age is not None:
                    try:
                        parsed_override = int(override_max_age)
                        max_age = parsed_override if parsed_override > 0 else None
                    except (TypeError, ValueError):
                        max_age = None
                else:
                    max_age = configured_max_policy_age_seconds()

            schedule_config = (
                {
                    "schedule_enabled": bool(config_overrides.get("schedule_enabled", False)),
                    "schedule_timezone": config_overrides.get("schedule_timezone", "Asia/Kuala_Lumpur"),
                    "schedule_days": config_overrides.get("schedule_days", [0, 1, 2, 3, 4]),
                    "schedule_start_time": config_overrides.get("schedule_start_time", "08:00"),
                    "schedule_end_time": config_overrides.get("schedule_end_time", "18:00"),
                    "schedule_holidays": config_overrides.get("schedule_holidays", []),
                    "schedule_exempt_role_ids": config_overrides.get("schedule_exempt_role_ids", [1]),
                }
                if config_overrides.get("schedule_enabled")
                else None
            )

            return evaluate_access(
                user_id=user_id, is_active=bool(row[0]), user_role_ids=user_roles,
                allowed_role_ids=allowed_roles, allowed_user_ids=allowed_users,
                node_id=effective_node,
                policy_version=policy_version, policy_synced_at=parsed_synced_at,
                now=now, visitor_start=parse(row[1]), visitor_expiry=parse(row[2]),
                max_age_seconds=max_age,
                schedule_config=schedule_config,
            )
        except (OSError, ValueError, TypeError, sqlite3.Error) as exc:
            logger.warning("Local authorization snapshot unavailable: %s", type(exc).__name__)
            return AccessDecision(False, "malformed_policy", node_id, None)
        finally:
            try:
                conn.close()
            except UnboundLocalError:
                pass

    def log_auth_event(self, user_id: Optional[str], auth_status: str, confidence_score: Optional[float], image_path: Optional[str] = None, *, node_id: int | None = None, policy_version: str | None = None, decision_reason: str | None = None, correlation_id: str | None = None) -> None:
        try:
            conn = self._connect()
        except FileNotFoundError:
            logger.warning("Cannot log auth event because database is missing: %s", self.db_path)
            return

        try:
            tables = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "device_auth_logs" not in tables:
                logger.warning("Cannot log auth event because device_auth_logs table is missing")
                return
            columns = self._table_columns(conn, "device_auth_logs")
            normalized_user_id: Optional[int]
            try:
                normalized_user_id = None if user_id is None else int(user_id)
            except (TypeError, ValueError):
                normalized_user_id = None
            fields = ["user_id", "auth_status", "confidence_score", "image_path", "sync_status"]
            values: List[Any] = [normalized_user_id, auth_status.upper(), confidence_score, image_path, 0]
            for name, value in (("node_id", node_id), ("policy_version", policy_version), ("decision_reason", decision_reason), ("correlation_id", correlation_id)):
                if name in columns:
                    fields.insert(-1, name)
                    values.insert(-1, value)
            if "sync_key" in columns:
                fields.insert(0, "sync_key")
                values.insert(0, generate_sync_key())
            conn.execute(
                f"INSERT INTO device_auth_logs ({', '.join(fields)}) VALUES ({', '.join('?' for _ in fields)})",
                values,
            )
            conn.commit()
        except sqlite3.Error as exc:
            logger.warning("Failed to log auth event: %s", exc)
        finally:
            conn.close()

    def log_surveillance_event(
        self,
        user_id: Optional[str],
        recognition_status: str,
        confidence_score: Optional[float],
        matched_template: Optional[str] = None,
        face_count: int = 1,
        bbox: Optional[List[int]] = None,
        image_path: Optional[str] = None,
        timestamp: Optional[str] = None,
    ) -> None:
        try:
            conn = self._connect()
        except FileNotFoundError:
            logger.warning("Cannot log surveillance event because database is missing: %s", self.db_path)
            return

        try:
            tables = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "device_surveillance_logs" not in tables:
                logger.warning("Cannot log surveillance event because device_surveillance_logs table is missing")
                return

            columns = self._table_columns(conn, "device_surveillance_logs")
            try:
                normalized_user_id = None if user_id is None else int(user_id)
            except (TypeError, ValueError):
                normalized_user_id = None

            fields = [
                "user_id",
                "recognition_status",
                "confidence_score",
                "matched_template",
                "face_count",
                "bbox",
                "image_path",
                "sync_status",
            ]
            values: List[Any] = [
                normalized_user_id,
                recognition_status.upper(),
                confidence_score,
                matched_template,
                int(face_count),
                json.dumps(bbox) if bbox is not None else None,
                image_path,
                0,
            ]
            if "sync_key" in columns:
                fields.insert(0, "sync_key")
                values.insert(0, generate_sync_key())
            if timestamp is not None and "timestamp" in columns:
                fields.insert(-1, "timestamp")
                values.insert(-1, timestamp)

            conn.execute(
                f"INSERT INTO device_surveillance_logs ({', '.join(fields)}) VALUES ({', '.join('?' for _ in fields)})",
                values,
            )
            conn.commit()
        except sqlite3.Error as exc:
            logger.warning("Failed to log surveillance event: %s", exc)
        finally:
            conn.close()

    @staticmethod
    def _table_names(conn: sqlite3.Connection) -> set[str]:
        return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}

    @staticmethod
    def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table_name})").fetchall()}

    @staticmethod
    def _require_device_users(conn: sqlite3.Connection) -> set[str]:
        table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='device_users'"
        ).fetchone()
        if table is None:
            raise DeviceUserDatabaseError("SQLite database is missing required table: device_users")
        columns = DeviceUserRepository._table_columns(conn, "device_users")
        if "user_id" not in columns:
            raise DeviceUserDatabaseError("device_users is missing required column: user_id")
        return columns

    def _templates_from_embedding_rows(self, rows: Iterable[sqlite3.Row]) -> List[FaceTemplate]:
        templates: List[FaceTemplate] = []
        for row in rows:
            embedding = self._vector_from_blob(row["embedding"])
            if embedding.size == 0:
                logger.warning("Skipping empty embedding for user %s", row["user_id"])
                continue
            user_id = str(row["user_id"])
            is_active = bool(int(row["is_active"])) if row["is_active"] is not None else True
            templates.append(
                FaceTemplate(
                    user_id=user_id,
                    identity=user_id,
                    template_name=str(row["template_name"]),
                    embedding=embedding,
                    is_active=is_active,
                )
            )
        return templates

    def _templates_from_row(
        self,
        row: sqlite3.Row,
        columns: set[str],
        embedding_columns: Iterable[str],
    ) -> List[FaceTemplate]:
        user_id = str(row["user_id"])
        identity = self._row_identity(row, columns, user_id)
        is_active = bool(int(row["is_active"])) if "is_active" in columns and row["is_active"] is not None else True
        default_template = self._row_template_name(row, columns)
        out: List[FaceTemplate] = []

        for column in embedding_columns:
            value = row[column]
            if value is None:
                continue
            parsed = self._parse_embedding_value(value, default_template)
            for template_name, embedding in parsed:
                if embedding.size == 0:
                    logger.warning("Skipping empty embedding for user %s", user_id)
                    continue
                out.append(
                    FaceTemplate(
                        user_id=user_id,
                        identity=identity,
                        template_name=template_name,
                        embedding=embedding,
                        is_active=is_active,
                    )
                )

        if not out:
            logger.warning("User %s has no readable embeddings", user_id)
        return out

    def _row_identity(self, row: sqlite3.Row, columns: set[str], fallback: str) -> str:
        for column in self.IDENTITY_COLUMNS:
            if column in columns and row[column] not in (None, ""):
                return str(row[column])
        return fallback

    def _row_template_name(self, row: sqlite3.Row, columns: set[str]) -> str:
        for column in self.TEMPLATE_COLUMNS:
            if column in columns and row[column] not in (None, ""):
                name = str(row[column])
                return Path(name).stem if "." in name else name
        return "front"

    def _parse_embedding_value(self, value: Any, default_template: str) -> List[Tuple[str, np.ndarray]]:
        if isinstance(value, memoryview):
            value = value.tobytes()
        if isinstance(value, bytes):
            return [(default_template, self._vector_from_blob(value))]
        if isinstance(value, (list, tuple)):
            return self._vectors_from_json(value, default_template)
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return []
            try:
                decoded = json.loads(stripped)
                return self._vectors_from_json(decoded, default_template)
            except json.JSONDecodeError:
                pass
            try:
                raw = base64.b64decode(stripped, validate=True)
                return [(default_template, self._vector_from_blob(raw))]
            except Exception:
                pass
            try:
                vec = np.fromstring(stripped, sep=",", dtype=np.float32)
                return [(default_template, self._normalize(vec))]
            except Exception:
                logger.warning("Skipping corrupted embedding text")
                return []
        logger.warning("Skipping unsupported embedding value type: %s", type(value).__name__)
        return []

    def _vectors_from_json(self, value: Any, default_template: str) -> List[Tuple[str, np.ndarray]]:
        if isinstance(value, dict):
            if "embedding" in value:
                name = str(value.get("template_name") or value.get("template") or default_template)
                parsed = self._safe_json_vector(name, value["embedding"])
                return [] if parsed is None else [parsed]

            out: List[Tuple[str, np.ndarray]] = []
            for template_name, vector in value.items():
                if isinstance(vector, dict) and "embedding" in vector:
                    vector = vector["embedding"]
                parsed = self._safe_json_vector(str(template_name), vector)
                if parsed is not None:
                    out.append(parsed)
            return out

        if isinstance(value, list):
            if not value:
                return []
            if all(isinstance(item, (int, float)) for item in value):
                parsed = self._safe_json_vector(default_template, value)
                return [] if parsed is None else [parsed]

            out = []
            for index, item in enumerate(value):
                if isinstance(item, dict):
                    name = str(item.get("template_name") or item.get("template") or item.get("pose") or f"template_{index}")
                    vector = item.get("embedding") or item.get("vector") or item.get("face_vector")
                    if vector is None:
                        continue
                    parsed = self._safe_json_vector(name, vector)
                else:
                    parsed = self._safe_json_vector(f"template_{index}", item)
                if parsed is not None:
                    out.append(parsed)
            return out

        return []

    def _safe_json_vector(self, template_name: str, value: Any) -> Optional[Tuple[str, np.ndarray]]:
        try:
            vector = self._normalize(np.asarray(value, dtype=np.float32))
        except Exception as exc:
            logger.warning("Skipping corrupted embedding for template %s: %s", template_name, exc)
            return None
        if vector.size == 0:
            logger.warning("Skipping empty embedding for template %s", template_name)
            return None
        return template_name, vector

    def _vector_from_blob(self, blob: bytes) -> np.ndarray:
        if len(blob) == 0 or len(blob) % 4 != 0:
            logger.warning("Skipping corrupted embedding BLOB of %s bytes", len(blob))
            return np.empty((0,), dtype=np.float32)
        return self._normalize(np.frombuffer(blob, dtype=np.float32).copy())

    @staticmethod
    def _normalize(vector: np.ndarray) -> np.ndarray:
        vec = np.asarray(vector, dtype=np.float32).reshape(-1)
        norm = float(np.linalg.norm(vec))
        if norm <= 1e-12:
            return vec
        return vec / norm
