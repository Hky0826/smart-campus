from datetime import datetime, timedelta, timezone

from access_control.facial_recognition.src.access_policy import evaluate_access


def test_policy_requires_explicit_role_and_fresh_snapshot(monkeypatch):
    monkeypatch.delenv("EDGE_ACCESS_MAX_POLICY_AGE_SECONDS", raising=False)
    now = datetime.now(timezone.utc)
    allowed = evaluate_access(
        user_id=7, is_active=True, user_role_ids=[2], allowed_role_ids=[2],
        node_id=11, policy_version="v3", policy_synced_at=now, now=now,
    )
    assert allowed.allowed
    assert not evaluate_access(
        user_id=7, is_active=True, user_role_ids=[3], allowed_role_ids=[2],
        node_id=11, policy_version="v3", policy_synced_at=now, now=now,
    ).allowed
    stale = evaluate_access(
        user_id=7, is_active=True, user_role_ids=[2], allowed_role_ids=[2],
        node_id=11, policy_version="v3", policy_synced_at=now - timedelta(seconds=301), now=now,
    )
    assert not stale.allowed
    assert stale.reason == "stale_policy"

    monkeypatch.setenv("EDGE_ACCESS_MAX_POLICY_AGE_SECONDS", "600")
    assert evaluate_access(
        user_id=7, is_active=True, user_role_ids=[2], allowed_role_ids=[2],
        node_id=11, policy_version="v3", policy_synced_at=now - timedelta(seconds=301), now=now,
    ).allowed

    for invalid_limit in ("not-a-number", "0", "-1"):
        monkeypatch.setenv("EDGE_ACCESS_MAX_POLICY_AGE_SECONDS", invalid_limit)
        invalid = evaluate_access(
            user_id=7, is_active=True, user_role_ids=[2], allowed_role_ids=[2],
            node_id=11, policy_version="v3", policy_synced_at=now, now=now,
        )
        assert not invalid.allowed
        assert invalid.reason == "invalid_policy_age_limit"


def test_policy_enforces_visitor_window():
    now = datetime.now(timezone.utc)
    decision = evaluate_access(
        user_id=7, is_active=True, user_role_ids=[2], allowed_role_ids=[2],
        node_id=11, policy_version="v3", policy_synced_at=now, now=now,
        visitor_start=now + timedelta(minutes=1), visitor_expiry=now + timedelta(hours=1),
    )
    assert decision.reason == "visitor_window_not_started"


def test_device_rbac_repository_evaluation(monkeypatch):
    import tempfile
    from pathlib import Path
    from access_control.facial_recognition.src.face.database import DeviceUserRepository
    from access_control.facial_recognition.src.sync import SQLiteEdgeDB

    with tempfile.TemporaryDirectory() as tmp_dir:
        db_path = Path(tmp_dir) / "test_edge.db"
        edge_db = SQLiteEdgeDB(db_path=db_path)

        # 1. Setup user 10 (Role 2) and user 20 (Role 3)
        now = datetime.now(timezone.utc)
        now_iso = now.isoformat()
        edge_db.save_users_delta([
            {"user_id": 10, "is_active": 1, "face_vector_b64": "AAAA"},
            {"user_id": 20, "is_active": 1, "face_vector_b64": "BBBB"},
        ])
        edge_db.save_authorization_snapshot(
            roles=[{"role_id": 1, "role_name": "ADMIN"}, {"role_id": 2, "role_name": "STAFF"}, {"role_id": 3, "role_name": "STUDENT"}],
            user_roles=[{"user_id": 10, "role_id": 2}, {"user_id": 20, "role_id": 3}],
        )
        edge_db.save_policy_metadata(node_id=100, policy_version="v1", synced_at=now_iso, device_id="gate-01")

        # 2. Test fallback to device_node_rbac when device_rbac is empty
        edge_db.save_rbac_delta([{"node_id": 100, "role_id": 2}])
        repo = DeviceUserRepository(db_path)
        
        # User 10 (STAFF) should be allowed at node 100
        decision = repo.evaluate_access(user_id=10, node_id=100, now=now, device_id="gate-01")
        assert decision.allowed

        # The repository uses the same secure 300-second default as the evaluator.
        edge_db.save_policy_metadata(
            node_id=100, policy_version="v1",
            synced_at=(now - timedelta(seconds=301)).isoformat(), device_id="gate-01",
        )
        stale = repo.evaluate_access(user_id=10, node_id=100, now=now, device_id="gate-01")
        assert not stale.allowed
        assert stale.reason == "stale_policy"

        # Deployments can deliberately choose a longer positive limit.
        monkeypatch.setenv("EDGE_ACCESS_MAX_POLICY_AGE_SECONDS", "600")
        assert repo.evaluate_access(user_id=10, node_id=100, now=now, device_id="gate-01").allowed

        # Invalid or nonpositive overrides fail closed rather than disabling the age check.
        for invalid_limit in ("not-a-number", "0", "-1"):
            monkeypatch.setenv("EDGE_ACCESS_MAX_POLICY_AGE_SECONDS", invalid_limit)
            invalid = repo.evaluate_access(user_id=10, node_id=100, now=now, device_id="gate-01")
            assert not invalid.allowed
            assert invalid.reason == "invalid_policy_age_limit"

        monkeypatch.delenv("EDGE_ACCESS_MAX_POLICY_AGE_SECONDS")
        edge_db.save_policy_metadata(node_id=100, policy_version="v1", synced_at=now_iso, device_id="gate-01")

        # User 20 (STUDENT) should be denied at node 100
        decision = repo.evaluate_access(user_id=20, node_id=100, now=now, device_id="gate-01")
        assert not decision.allowed

        # 3. Now set device_rbac explicitly for gate-01 to only allow Role 3 (STUDENT)
        edge_db.save_device_rbac_delta([{"device_id": "gate-01", "role_id": 3}])

        # User 10 (STAFF) was allowed by node_rbac, but gate-01 only allows STUDENT -> DENIED
        decision_staff = repo.evaluate_access(user_id=10, node_id=100, now=now, device_id="gate-01")
        assert not decision_staff.allowed
        assert decision_staff.reason == "no_explicit_node_permission"

        # User 20 (STUDENT) is allowed on gate-01
        decision_student = repo.evaluate_access(user_id=20, node_id=100, now=now, device_id="gate-01")
        assert decision_student.allowed

        # Gate-02 has NO roles in device_rbac -> fail-closed DENIED
        decision_gate2 = repo.evaluate_access(user_id=20, node_id=100, now=now, device_id="gate-02")
        assert not decision_gate2.allowed


def test_direct_user_access_and_device_user_override(monkeypatch):
    import tempfile
    from pathlib import Path
    from access_control.facial_recognition.src.face.database import DeviceUserRepository
    from access_control.facial_recognition.src.sync import SQLiteEdgeDB

    monkeypatch.delenv("EDGE_ACCESS_MAX_POLICY_AGE_SECONDS", raising=False)
    now = datetime.now(timezone.utc)

    # Pure evaluator allows direct user grant even when role does not match
    allowed = evaluate_access(
        user_id=20,
        is_active=True,
        user_role_ids=[3],
        allowed_role_ids=[2],
        allowed_user_ids=[20],
        node_id=100,
        policy_version="v4",
        policy_synced_at=now,
        now=now,
    )
    assert allowed.allowed

    # Inactive user is still denied even if listed in allowed_user_ids
    inactive = evaluate_access(
        user_id=20,
        is_active=False,
        user_role_ids=[3],
        allowed_role_ids=[2],
        allowed_user_ids=[20],
        node_id=100,
        policy_version="v4",
        policy_synced_at=now,
        now=now,
    )
    assert not inactive.allowed
    assert inactive.reason == "inactive_or_unknown_user"

    # End-to-end SQLite snapshot with node_user_access and device_user_access override
    with tempfile.TemporaryDirectory() as tmp_dir:
        db_path = Path(tmp_dir) / "test_edge_users.db"
        edge_db = SQLiteEdgeDB(db_path=db_path)
        edge_db.save_users_delta([
            {"user_id": 10, "is_active": 1, "face_vector_b64": "AAAA"},
            {"user_id": 20, "is_active": 1, "face_vector_b64": "BBBB"},
        ])
        edge_db.save_authorization_snapshot(
            roles=[{"role_id": 2, "role_name": "STAFF"}, {"role_id": 3, "role_name": "STUDENT"}],
            user_roles=[{"user_id": 10, "role_id": 2}, {"user_id": 20, "role_id": 3}],
            rbac=[{"node_id": 100, "role_id": 2}],
            device_rbac=[],
            node_user_access=[{"node_id": 100, "user_id": 20}],
            device_user_access=[],
        )
        edge_db.save_policy_metadata(node_id=100, policy_version="v4", synced_at=now.isoformat(), device_id="gate-01")
        repo = DeviceUserRepository(db_path)

        # Inherited mode: User 10 allowed via node role, User 20 allowed via node_user_access
        assert repo.evaluate_access(user_id=10, node_id=100, now=now, device_id="gate-01").allowed
        assert repo.evaluate_access(user_id=20, node_id=100, now=now, device_id="gate-01").allowed

        # Device override with ONLY device_user_access=[20] (no device_rbac roles):
        # User 20 is allowed; User 10 (STAFF on node) must NOT fall back to node_rbac!
        edge_db.save_authorization_snapshot(
            roles=[{"role_id": 2, "role_name": "STAFF"}, {"role_id": 3, "role_name": "STUDENT"}],
            user_roles=[{"user_id": 10, "role_id": 2}, {"user_id": 20, "role_id": 3}],
            rbac=[{"node_id": 100, "role_id": 2}],
            device_rbac=[],
            node_user_access=[],
            device_user_access=[{"device_id": "gate-01", "user_id": 20}],
        )
        assert repo.evaluate_access(user_id=20, node_id=100, now=now, device_id="gate-01").allowed
        denied_staff = repo.evaluate_access(user_id=10, node_id=100, now=now, device_id="gate-01")
        assert not denied_staff.allowed
        assert denied_staff.reason == "no_explicit_node_permission"


def test_per_device_cloud_override_offline_grace_period(monkeypatch):
    """Cloud-synced policy_max_age_seconds prevents 5-minute LAN outages from locking doors."""
    import tempfile
    from pathlib import Path
    from access_control.facial_recognition.src import config as edge_config
    from access_control.facial_recognition.src.face.database import DeviceUserRepository
    from access_control.facial_recognition.src.sync import SQLiteEdgeDB

    monkeypatch.delenv("EDGE_ACCESS_MAX_POLICY_AGE_SECONDS", raising=False)
    monkeypatch.delenv("EDGE_ACCESS_POLICY_MAX_AGE_SECONDS", raising=False)

    now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
    six_hours_ago = now - timedelta(hours=6)

    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "edge.db"
        overrides_path = Path(tmp) / "access_config_overrides.json"
        monkeypatch.setattr(edge_config, "ACCESS_CONFIG_OVERRIDES_PATH", overrides_path)

        edge_db = SQLiteEdgeDB(db_path=db_path)
        edge_db.save_users_delta([{"user_id": 10, "is_active": 1, "face_vector_b64": "AAAA"}])
        edge_db.save_authorization_snapshot(
            roles=[{"role_id": 2, "role_name": "STAFF"}],
            user_roles=[{"user_id": 10, "role_id": 2}],
            rbac=[{"node_id": 100, "role_id": 2}],
            device_rbac=[{"device_id": "gate-01", "role_id": 2}],
        )
        edge_db.save_policy_metadata(
            node_id=100,
            policy_version="v5",
            synced_at=six_hours_ago.isoformat(),
            device_id="gate-01",
        )
        repo = DeviceUserRepository(db_path)

        # Without override, 6h > 300s default -> fail closed
        assert not repo.evaluate_access(user_id=10, node_id=100, now=now, device_id="gate-01").allowed

        # With cloud-synced 24h (86400s) offline grace period -> allowed during 6h outage
        edge_config.sync_access_config_overrides({"policy_max_age_seconds": 86400})
        assert repo.evaluate_access(user_id=10, node_id=100, now=now, device_id="gate-01").allowed

        # Beyond 24h -> still fails closed
        after_25h = six_hours_ago + timedelta(hours=25)
        expired = repo.evaluate_access(user_id=10, node_id=100, now=after_25h, device_id="gate-01")
        assert not expired.allowed
        assert expired.reason == "stale_policy"


