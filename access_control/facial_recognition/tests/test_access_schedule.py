"""Tests for offline per-door access schedules and holiday calendars."""

from __future__ import annotations

import tempfile
from datetime import datetime, timezone
from pathlib import Path

from access_control.facial_recognition.src import config as edge_config
from access_control.facial_recognition.src.access_policy import (
    evaluate_access,
    is_within_access_schedule,
)
from access_control.facial_recognition.src.face.database import DeviceUserRepository
from access_control.facial_recognition.src.sync import SQLiteEdgeDB


def test_access_schedule_window_weekend_holiday_and_exempt_roles() -> None:
    schedule = {
        "schedule_enabled": True,
        "schedule_timezone": "UTC",
        "schedule_days": [0, 1, 2, 3, 4],  # Mon-Fri
        "schedule_start_time": "08:00",
        "schedule_end_time": "18:00",
        "schedule_holidays": ["2026-12-25"],
        "schedule_exempt_role_ids": [1],  # ADMIN
    }

    # Wednesday 10:00 UTC -> allowed for STUDENT (role 4)
    wed_10 = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
    assert is_within_access_schedule(wed_10, schedule, user_role_ids=[4]) == (True, None)

    # Wednesday 20:30 UTC -> denied for STUDENT, allowed for exempt ADMIN (role 1)
    wed_2030 = datetime(2026, 12, 2, 20, 30, tzinfo=timezone.utc)
    assert is_within_access_schedule(wed_2030, schedule, user_role_ids=[4]) == (False, "outside_access_schedule")
    assert is_within_access_schedule(wed_2030, schedule, user_role_ids=[1]) == (True, None)

    # Saturday 10:00 UTC -> denied for STUDENT
    sat_10 = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
    assert is_within_access_schedule(sat_10, schedule, user_role_ids=[4]) == (False, "outside_access_schedule")

    # Friday 2026-12-25 10:00 UTC (Holiday) -> denied for STUDENT, allowed for ADMIN
    holiday_10 = datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc)
    assert is_within_access_schedule(holiday_10, schedule, user_role_ids=[4]) == (False, "outside_schedule_holiday")
    assert is_within_access_schedule(holiday_10, schedule, user_role_ids=[1]) == (True, None)


def test_evaluate_access_enforces_cloud_synced_schedule_offline(monkeypatch) -> None:
    monkeypatch.delenv("EDGE_ACCESS_MAX_POLICY_AGE_SECONDS", raising=False)
    monkeypatch.delenv("EDGE_ACCESS_POLICY_MAX_AGE_SECONDS", raising=False)

    # Wednesday 2026-12-02 21:00 UTC (outside 08:00-18:00 UTC)
    after_hours = datetime(2026, 12, 2, 21, 0, tzinfo=timezone.utc)

    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "edge.db"
        overrides_path = Path(tmp) / "access_config_overrides.json"
        monkeypatch.setattr(edge_config, "ACCESS_CONFIG_OVERRIDES_PATH", overrides_path)

        edge_db = SQLiteEdgeDB(db_path=db_path)
        edge_db.save_users_delta([
            {"user_id": 1, "is_active": 1, "face_vector_b64": "AAAA"},
            {"user_id": 4, "is_active": 1, "face_vector_b64": "BBBB"},
        ])
        edge_db.save_authorization_snapshot(
            roles=[{"role_id": 1, "role_name": "ADMIN"}, {"role_id": 4, "role_name": "STUDENT"}],
            user_roles=[{"user_id": 1, "role_id": 1}, {"user_id": 4, "role_id": 4}],
            rbac=[{"node_id": 100, "role_id": 1}, {"node_id": 100, "role_id": 4}],
            device_rbac=[{"device_id": "lab-01", "role_id": 1}, {"device_id": "lab-01", "role_id": 4}],
        )
        edge_db.save_policy_metadata(
            node_id=100,
            policy_version="v6",
            synced_at=after_hours.isoformat(),
            device_id="lab-01",
        )

        edge_config.sync_access_config_overrides(
            {
                "policy_max_age_seconds": 86400,
                "schedule_enabled": True,
                "schedule_timezone": "UTC",
                "schedule_days": [0, 1, 2, 3, 4],
                "schedule_start_time": "08:00",
                "schedule_end_time": "18:00",
                "schedule_holidays": ["2026-12-25"],
                "schedule_exempt_role_ids": [1],
            }
        )

        repo = DeviceUserRepository(db_path)
        denied_student = repo.evaluate_access(user_id=4, node_id=100, now=after_hours, device_id="lab-01")
        assert not denied_student.allowed
        assert denied_student.reason == "outside_access_schedule"

        allowed_admin = repo.evaluate_access(user_id=1, node_id=100, now=after_hours, device_id="lab-01")
        assert allowed_admin.allowed
