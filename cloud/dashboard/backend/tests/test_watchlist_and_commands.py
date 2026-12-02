"""Unit tests for surveillance watchlist sighting alerts and edge device_command WS handling."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

REPO_ROOT = Path(__file__).resolve().parents[4]
BACKEND_DIR = REPO_ROOT / "cloud" / "dashboard" / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from access_control.facial_recognition.src.sync import EdgeWebSocketClient  # noqa: E402
from app.core.database import Base  # noqa: E402
from app.models.models import User  # noqa: E402
from app.services.security_alerts import SecurityAlertManager  # noqa: E402


def test_surveillance_watchlist_and_deactivated_user_sighting_alert(monkeypatch) -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    db = sessionmaker(bind=engine)()

    db.add_all(
        [
            User(user_id=1, email="ok@campus.edu", given_name="Normal", family_name="User", is_active=True),
            User(user_id=2, email="suspended@campus.edu", given_name="Suspended", family_name="Person", is_active=False),
            User(user_id=3, email="watched@campus.edu", given_name="Watch", family_name="Target", is_active=True),
        ]
    )
    db.commit()

    monkeypatch.setenv("SECURITY_WATCHLIST_USER_IDS", "3")
    mgr = SecurityAlertManager()
    logs = [
        SimpleNamespace(recognition_status="RECOGNIZED", user_id=1),
        SimpleNamespace(recognition_status="RECOGNIZED", user_id=2),
        SimpleNamespace(recognition_status="RECOGNIZED", user_id=3),
    ]
    emitted = mgr.process_surveillance_logs(
        db,
        device_id="cam-lobby-01",
        device_name="Lobby Camera",
        logs=logs,
    )
    assert len(emitted) == 2
    alerted_uids = {a.metadata["user_id"] for a in emitted}
    assert alerted_uids == {2, 3}
    assert all(a.event_type == "WATCHLIST_SIGHTING" and a.severity == "CRITICAL" for a in emitted)


def test_edge_ws_force_sync_device_command() -> None:
    triggered = []
    ws_client = EdgeWebSocketClient(
        cloud_url="https://campus.internal",
        device_id="gate-01",
        device_secret="a" * 32,
        on_deactivate=lambda _uid: None,
        on_trigger_sync=lambda: triggered.append(True),
    )
    ws_client._handle_message(
        json.dumps({"type": "device_command", "command": "force_sync", "actor": "super_admin"})
    )
    import time
    time.sleep(0.1)
    assert len(triggered) == 1
