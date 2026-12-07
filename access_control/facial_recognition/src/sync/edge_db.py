"""SQLiteEdgeDB local storage for access-control downstream/upstream sync."""

from __future__ import annotations

from .common import *  # noqa: F401,F403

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
                        conn.executescript((Path(__file__).resolve().parents[2] / "setup_sqlite.sql").read_text(encoding="utf-8"))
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


