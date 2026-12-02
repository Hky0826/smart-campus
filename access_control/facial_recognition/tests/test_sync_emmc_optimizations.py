"""Tests for eMMC write-reduction optimizations across cloud and edge sync."""

from __future__ import annotations

import base64
import datetime as dt
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np

from access_control.facial_recognition.setup_sqlite import connect_edge_sqlite
from access_control.facial_recognition.src import config as edge_config
from access_control.facial_recognition.src.access_policy import clear_policy_freshness
from access_control.facial_recognition.src.face.database import DeviceUserRepository
from access_control.facial_recognition.src.sync import DownstreamSyncWorker, SQLiteEdgeDB


class TestSyncEmmcOptimizations(unittest.TestCase):
    def test_cloud_policy_version_is_deterministic_and_supports_policy_unchanged(self):
        project_root = Path(__file__).resolve().parents[3]
        backend_dir = str(project_root / "cloud" / "dashboard" / "backend")
        cloud_dir = str(project_root / "cloud")
        for path_str in (backend_dir, cloud_dir):
            if path_str not in sys.path:
                sys.path.insert(0, path_str)

        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from app.models.models import Base, Node, NodeRBAC, Role, User, UserRole
        from sync.cloud_to_edge.cloud_sync_service import SQLAlchemyDownstreamHandler

        engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        Base.metadata.create_all(bind=engine)
        SessionLocal = sessionmaker(bind=engine)
        db = SessionLocal()
        try:
            role_staff = Role(role_id=2, role_name="STAFF")
            node = Node(
                node_id=10,
                floorplan_id=1,
                coord_x=0.0,
                coord_y=0.0,
                room_label="Main Gate",
                node_type="ENTRANCE",
            )
            user = User(
                user_id=1,
                given_name="Alice",
                family_name="Tan",
                email="alice@example.edu",
                is_active=True,
                enrolled_at=dt.datetime(2026, 1, 1, 0, 0, 0),
                updated_at=dt.datetime(2026, 1, 1, 0, 0, 0),
            )
            db.add_all([role_staff, node, user])
            db.flush()
            db.add(UserRole(user_id=1, role_id=2))
            db.add(NodeRBAC(node_id=10, role_id=2))
            db.commit()

            handler = SQLAlchemyDownstreamHandler()
            first = handler.get_delta_updates(db, None)
            second = handler.get_delta_updates(db, None)

            self.assertTrue(first["policy_version"].startswith("sha256:"))
            self.assertEqual(first["policy_version"], second["policy_version"])
            self.assertFalse(first["policy_unchanged"])
            self.assertEqual(len(first["roles"]), 1)

            # Idle delta with matching known_policy_version omits bulky snapshot arrays
            future_cursor = dt.datetime(2026, 1, 2, 0, 0, 0)
            idle = handler.get_delta_updates(
                db,
                future_cursor,
                known_policy_version=first["policy_version"],
            )
            self.assertTrue(idle["policy_unchanged"])
            self.assertEqual(idle["policy_version"], first["policy_version"])
            self.assertEqual(idle["users"], [])
            self.assertEqual(idle["roles"], [])
            self.assertEqual(idle["user_roles"], [])
            self.assertEqual(idle["node_rbac"], [])
            self.assertEqual(idle["device_rbac"], [])
            self.assertEqual(idle["node_user_access"], [])
            self.assertEqual(idle["device_user_access"], [])

            # Modifying a role changes policy_version and forces full snapshot delivery
            role_staff.role_name = "SENIOR_STAFF"
            db.commit()
            changed = handler.get_delta_updates(
                db,
                future_cursor,
                known_policy_version=first["policy_version"],
            )
            self.assertFalse(changed["policy_unchanged"])
            self.assertNotEqual(changed["policy_version"], first["policy_version"])
            self.assertEqual(len(changed["roles"]), 1)
            self.assertEqual(changed["roles"][0].role_name, "SENIOR_STAFF")
        finally:
            db.close()

    def test_idle_edge_sync_skips_sqlite_writes_preserves_cache_and_keeps_policy_fresh(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            db_path = Path(tmp_dir) / "edge_emmc.db"
            cfg_path = Path(tmp_dir) / "access_config_overrides.json"
            edge_db = SQLiteEdgeDB(db_path)
            worker = DownstreamSyncWorker(
                edge_db,
                cloud_url="http://127.0.0.1:8000",
                poll_interval_sec=30,
                ws_poll_interval_sec=120,
                device_id="gate-01",
                device_secret="secret-key",
                allow_insecure_loopback=True,
            )
            on_config_update = MagicMock()
            worker.on_config_update = on_config_update

            vec = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
            vec_b64 = base64.b64encode(vec.tobytes()).decode("ascii")
            t0 = dt.datetime(2026, 12, 1, 10, 0, 0, tzinfo=dt.timezone.utc)
            t1 = t0 + dt.timedelta(seconds=250)
            policy_hash = "sha256:0123456789abcdef0123456789abcdef"

            initial_payload = {
                "users": [
                    {
                        "user_id": 10,
                        "is_active": 1,
                        "embeddings": [
                            {"template_name": "front", "model_name": "openvc_sface", "embedding": vec_b64}
                        ],
                    }
                ],
                "roles": [{"role_id": 2, "role_name": "STAFF"}],
                "user_roles": [{"user_id": 10, "role_id": 2}],
                "node_rbac": [{"node_id": 100, "role_id": 2}],
                "device_rbac": [],
                "node_user_access": [],
                "device_user_access": [],
                "deleted_user_ids": [],
                "timestamp": t0.isoformat(),
                "node_id": 100,
                "policy_version": policy_hash,
                "policy_synced_at": t0.isoformat(),
                "policy_unchanged": False,
                "access_config": {"recognition_threshold": 0.45},
            }

            idle_payload = {
                "users": [],
                "roles": [],
                "user_roles": [],
                "node_rbac": [],
                "device_rbac": [],
                "node_user_access": [],
                "device_user_access": [],
                "deleted_user_ids": [],
                "timestamp": t1.isoformat(),
                "node_id": 100,
                "policy_version": policy_hash,
                "policy_synced_at": t1.isoformat(),
                "policy_unchanged": True,
                "access_config": {"recognition_threshold": 0.45},
            }

            resp1 = MagicMock(status_code=200)
            resp1.json.return_value = initial_payload
            resp2 = MagicMock(status_code=200)
            resp2.json.return_value = idle_payload

            captured_params = []

            def fake_get(url, params=None, headers=None, timeout=None):
                captured_params.append(dict(params or {}))
                return resp1 if len(captured_params) == 1 else resp2

            with patch.object(edge_config, "ACCESS_CONFIG_OVERRIDES_PATH", cfg_path), patch(
                "access_control.facial_recognition.src.sync.requests.get", side_effect=fake_get
            ):
                # 1. Initial sync writes DB + config once
                worker.perform_sync()
                self.assertEqual(on_config_update.call_count, 1)
                cfg_mtime_after_first = cfg_path.stat().st_mtime_ns

                repo = DeviceUserRepository(db_path)
                templates1 = repo.load_templates()
                self.assertEqual([t.user_id for t in templates1], ["10"])
                stamp_before = repo._current_cache_stamp()

                # 2. Second (idle) sync must NOT write SQLite, must NOT rewrite config, and must NOT invalidate cache
                with patch.object(edge_db, "save_authorization_snapshot", wraps=edge_db.save_authorization_snapshot) as spy_auth, \
                     patch.object(edge_db, "save_policy_metadata", wraps=edge_db.save_policy_metadata) as spy_meta, \
                     patch.object(edge_db, "update_last_sync_timestamp", wraps=edge_db.update_last_sync_timestamp) as spy_ts:
                    worker.perform_sync()

                    spy_auth.assert_not_called()
                    spy_meta.assert_not_called()
                    spy_ts.assert_not_called()

                self.assertEqual(captured_params[1].get("known_policy_version"), policy_hash)
                self.assertEqual(captured_params[1].get("last_synced_at"), t0.isoformat())
                self.assertEqual(repo._current_cache_stamp(), stamp_before)
                self.assertEqual(cfg_path.stat().st_mtime_ns, cfg_mtime_after_first)
                self.assertEqual(on_config_update.call_count, 1)

                # Template cache remains hot (no DB reload triggered)
                with patch.object(repo, "_load_templates_from_db", side_effect=AssertionError("Unexpected DB reload")):
                    templates2 = repo.load_templates()
                self.assertEqual([t.user_id for t in templates2], ["10"])

                # In-memory cursor advanced for telemetry & next poll
                self.assertEqual(edge_db.get_last_sync_timestamp(), t1.isoformat())

                # 3. Policy freshness lease keeps access allowed at t0+350s (only 100s after t1),
                #    but STILL fails closed at t1+301s when cloud stops responding.
                with patch.dict(os.environ, {}, clear=False):
                    os.environ.pop("EDGE_ACCESS_MAX_POLICY_AGE_SECONDS", None)
                    os.environ.pop("EDGE_ACCESS_POLICY_MAX_AGE_SECONDS", None)

                    decision_fresh = repo.evaluate_access(
                        user_id=10,
                        node_id=100,
                        now=t0 + dt.timedelta(seconds=350),
                        device_id="gate-01",
                    )
                    self.assertTrue(decision_fresh.allowed)

                    decision_stale = repo.evaluate_access(
                        user_id=10,
                        node_id=100,
                        now=t1 + dt.timedelta(seconds=301),
                        device_id="gate-01",
                    )
                    self.assertFalse(decision_stale.allowed)
                    self.assertEqual(decision_stale.reason, "stale_policy")

                # 4. Clean shutdown flush persists the latest timestamps once to SQLite
                edge_db.flush_sync_metadata()
                persisted_meta = edge_db.get_policy_metadata()
                self.assertEqual(persisted_meta.get("policy_synced_at"), t1.isoformat())
                clear_policy_freshness(db_path)

    def test_dirty_check_config_overrides_writes_only_on_change(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            cfg_path = Path(tmp_dir) / "access_config_overrides.json"
            with patch.object(edge_config, "ACCESS_CONFIG_OVERRIDES_PATH", cfg_path):
                applied1, changed1 = edge_config.sync_access_config_overrides({"recognition_threshold": 0.42})
                self.assertTrue(changed1)
                self.assertEqual(applied1, {"recognition_threshold": 0.42})
                mtime1 = cfg_path.stat().st_mtime_ns

                applied2, changed2 = edge_config.sync_access_config_overrides({"recognition_threshold": 0.42})
                self.assertFalse(changed2)
                self.assertEqual(applied2, {"recognition_threshold": 0.42})
                self.assertEqual(cfg_path.stat().st_mtime_ns, mtime1)

                applied3, changed3 = edge_config.sync_access_config_overrides({"recognition_threshold": 0.50})
                self.assertTrue(changed3)
                self.assertEqual(applied3, {"recognition_threshold": 0.50})

    def test_sqlite_emmc_pragmas_heartbeat_counts_and_adaptive_ws_polling(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            db_path = Path(tmp_dir) / "pragmas.db"
            edge_db = SQLiteEdgeDB(db_path)
            edge_db.save_users_delta([{"user_id": 1, "is_active": 1, "face_vector_b64": "AAAA"}])
            edge_db.log_authentication_event(1, "SUCCESS", 0.9, dt.datetime.now(dt.timezone.utc))

            conn = connect_edge_sqlite(db_path, wal_mode=True)
            try:
                sync_val = conn.execute("PRAGMA synchronous").fetchone()[0]
                temp_store_val = conn.execute("PRAGMA temp_store").fetchone()[0]
                journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            finally:
                conn.close()

            self.assertEqual(sync_val, 1)  # NORMAL
            self.assertEqual(temp_store_val, 2)  # MEMORY
            self.assertEqual(str(journal_mode).lower(), "wal")

            repo = DeviceUserRepository(db_path)
            stamp_before = repo._current_cache_stamp()
            self.assertEqual(edge_db.count_local_users(), 1)
            self.assertEqual(edge_db.count_unsynced_logs(), 1)
            self.assertEqual(repo._current_cache_stamp(), stamp_before)

            # Adaptive WS polling respects safety cap (max_policy_age // 2)
            worker = DownstreamSyncWorker(
                edge_db,
                cloud_url="http://127.0.0.1:8000",
                poll_interval_sec=30,
                ws_poll_interval_sec=600,
                allow_insecure_loopback=True,
            )
            worker.ws_status_fn = lambda: False
            self.assertEqual(worker._next_poll_interval(), 30)

            worker.ws_status_fn = lambda: True
            with patch.dict(os.environ, {"EDGE_ACCESS_MAX_POLICY_AGE_SECONDS": "300"}):
                self.assertEqual(worker._next_poll_interval(), 150)
            with patch.dict(os.environ, {"EDGE_ACCESS_MAX_POLICY_AGE_SECONDS": "1200"}):
                self.assertEqual(worker._next_poll_interval(), 600)


if __name__ == "__main__":
    unittest.main()
