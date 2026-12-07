"""Tests for Central Surveillance Hub (1:N) cloud API, security isolation, and sync."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta
import json
import os
import sys
import time

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

os.environ.setdefault("JWT_SECRET", "test-jwt-secret-key-for-surveillance-hub-0123456789")
os.environ.setdefault("COOKIE_SECURE", "false")

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app.core.database import Base, get_db
from app.core.device_auth import encrypt_device_secret, sign_request
from app.core.security import verify_super_admin, verify_system_admin
from app.main import app
from app.models.models import (
    Admin,
    Building,
    Department,
    Device,
    Floorplan,
    Node,
    Staff,
    SurveillanceClip,
    SurveillanceLog,
    User,
)


def _sign_device_headers(device_id: str, secret: str, method: str, path: str, query: str, body_bytes: bytes) -> dict:
    ts = str(int(time.time()))
    nonce = "nonce-" + os.urandom(12).hex()
    sig = sign_request(secret, method, path, query, ts, nonce, body_bytes)
    headers = {
        "X-Device-ID": device_id,
        "X-Device-Timestamp": ts,
        "X-Device-Nonce": nonce,
        "X-Device-Signature": sig,
    }
    if body_bytes:
        headers["Content-Type"] = "application/json"
    return headers


def _make_client():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    def _override_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    db = TestingSession()
    bldg = Building(building_id=1, building_name="Main Block")
    fp = Floorplan(floorplan_id=1, building_id=1, floor_level=1, image_path="/static/fp.png")
    node_srv = Node(node_id=1, floorplan_id=1, room_label="Server Room", node_type="ROOM", coord_x=5.0, coord_y=5.0)
    node_lobby = Node(node_id=2, floorplan_id=1, room_label="Main Lobby", node_type="ENTRANCE", coord_x=10.0, coord_y=10.0)
    node_corridor = Node(node_id=3, floorplan_id=1, room_label="Lab Corridor", node_type="CORRIDOR", coord_x=20.0, coord_y=20.0)
    dept = Department(department_id="DEPT-SEC", department_name="Security", manager_id=1)
    u_admin = User(user_id=1, given_name="Super", family_name="Admin", email="admin@campus.edu", is_active=True)
    u_alice = User(user_id=2, given_name="Alice", family_name="Tan", email="alice@campus.edu", is_active=True)
    staff = Staff(staff_id="STF-1", user_id=1, department_id="DEPT-SEC", position="Chief")
    admin = Admin(
        admin_id="ADM-1",
        user_id=1,
        staff_id="STF-1",
        admin_type="SUPER_ADMIN",
        password_hash="x",
        must_change_password=False,
    )
    db.add_all([bldg, fp, node_srv, node_lobby, node_corridor, dept, u_admin, u_alice, staff, admin])
    db.commit()
    db.close()

    class _FakeAdmin:
        user_id = 1
        admin_id = "ADM-1"
        admin_type = "SUPER_ADMIN"

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[verify_system_admin] = lambda: _FakeAdmin()
    app.dependency_overrides[verify_super_admin] = lambda: _FakeAdmin()
    return TestClient(app), TestingSession


def test_hub_provisioning_encrypted_stream_source_and_delta_sync():
    client, Session = _make_client()

    # 1. Create Hub A and Hub B
    hub_a = client.post(
        "/api/infra/devices",
        json={"device_name": "Server Room Hub A", "device_type": "SURVEILLANCE_HUB", "node_id": 1},
    )
    assert hub_a.status_code == 200, hub_a.text
    hub_a_data = hub_a.json()
    assert hub_a_data["device_id"].startswith("HUB-")
    assert hub_a_data["pairing_code"]
    hub_a_secret = hub_a_data["provisioned_secret"]

    hub_b = client.post(
        "/api/infra/devices",
        json={"device_name": "Server Room Hub B", "device_type": "SURVEILLANCE_HUB", "node_id": 1},
    )
    assert hub_b.status_code == 200
    hub_b_data = hub_b.json()

    # 2. Attach two cameras to Hub A with RTSP credentials
    cam1 = client.post(
        "/api/infra/devices",
        json={
            "device_name": "Lobby IP Cam",
            "device_type": "SURVEILLANCE_CAM",
            "node_id": 2,
            "parent_device_id": hub_a_data["device_id"],
            "stream_source": "rtsp://admin:SuperSecretPass@192.168.1.50:554/stream1",
        },
    )
    assert cam1.status_code == 200, cam1.text
    cam1_data = cam1.json()
    assert cam1_data["parent_device_id"] == hub_a_data["device_id"]
    assert cam1_data["has_stream_source"] is True
    assert cam1_data["stream_source_masked"] == "rtsp://***@192.168.1.50:554/stream1"
    assert "SuperSecretPass" not in json.dumps(cam1_data)
    assert cam1_data["pairing_code"] is None  # Hub-managed cameras do not pair separately

    cam2 = client.post(
        "/api/infra/devices",
        json={
            "device_name": "Corridor IP Cam",
            "device_type": "SURVEILLANCE_CAM",
            "node_id": 3,
            "parent_device_id": hub_b_data["device_id"],
            "stream_source": "rtsp://admin:OtherPass@192.168.1.51:554/stream1",
        },
    )
    assert cam2.status_code == 200
    cam2_data = cam2.json()

    # 3. Verify GET /api/surveillance/cameras separates hubs and never leaks raw RTSP password
    fleet = client.get("/api/surveillance/cameras")
    assert fleet.status_code == 200
    fleet_data = fleet.json()
    assert len(fleet_data["surveillance_hubs"]) == 2
    assert len(fleet_data["surveillance_cameras"]) == 2
    assert len(fleet_data["access_control_cameras"]) == 0
    assert "SuperSecretPass" not in json.dumps(fleet_data)
    cam1_row = next(c for c in fleet_data["surveillance_cameras"] if c["device_id"] == cam1_data["device_id"])
    assert cam1_row["processing_mode"] == "HUB"
    assert cam1_row["parent_device_name"] == "Server Room Hub A"

    # 4. Hub A pulls downstream delta -> receives decrypted managed_cameras for Hub A ONLY
    delta_path = "/api/sync/downstream/delta"
    delta_query = "module=surveillance"
    headers = _sign_device_headers(hub_a_data["device_id"], hub_a_secret, "GET", delta_path, delta_query, b"")
    delta_res = client.get(f"{delta_path}?{delta_query}", headers=headers)
    assert delta_res.status_code == 200, delta_res.text
    managed = delta_res.json()["managed_cameras"]
    assert len(managed) == 1
    assert managed[0]["device_id"] == cam1_data["device_id"]
    assert managed[0]["stream_source"] == "rtsp://admin:SuperSecretPass@192.168.1.50:554/stream1"

    # 5. Hub A uploads a surveillance log for its own child camera (cam1) -> 200 & updates Alice's location to Node 2
    log_payload = {
        "logs": [
            {
                "sync_key": "hub-log-1",
                "user_id": 2,
                "device_id": cam1_data["device_id"],
                "recognition_status": "RECOGNIZED",
                "confidence_score": 0.93,
                "timestamp": datetime.utcnow().isoformat() + "Z",
            }
        ]
    }
    log_body = json.dumps(log_payload, separators=(",", ":")).encode("utf-8")
    log_headers = _sign_device_headers(
        hub_a_data["device_id"], hub_a_secret, "POST", "/api/sync/upstream/surveillance-logs", "", log_body
    )
    log_res = client.post("/api/sync/upstream/surveillance-logs", content=log_body, headers=log_headers)
    assert log_res.status_code == 200, log_res.text

    db = Session()
    try:
        alice = db.query(User).filter_by(user_id=2).first()
        assert alice.last_known_location == 2  # Lobby camera's node_id, NOT hub's Server Room node_id (1)
        stored_log = db.query(SurveillanceLog).filter_by(sync_key="hub-log-1").first()
        assert stored_log is not None and stored_log.device_id == cam1_data["device_id"]
    finally:
        db.close()

    # 6. Security isolation: Hub A attempts to upload a log for Hub B's camera (cam2) -> 403 Forbidden
    spoof_payload = {
        "logs": [
            {
                "sync_key": "hub-spoof-1",
                "user_id": 2,
                "device_id": cam2_data["device_id"],
                "recognition_status": "RECOGNIZED",
                "confidence_score": 0.91,
                "timestamp": datetime.utcnow().isoformat() + "Z",
            }
        ]
    }
    spoof_body = json.dumps(spoof_payload, separators=(",", ":")).encode("utf-8")
    spoof_headers = _sign_device_headers(
        hub_a_data["device_id"], hub_a_secret, "POST", "/api/sync/upstream/surveillance-logs", "", spoof_body
    )
    spoof_res = client.post("/api/sync/upstream/surveillance-logs", content=spoof_body, headers=spoof_headers)
    assert spoof_res.status_code == 403

    # 7. Hub A uploads a surveillance clip for cam1 -> stored under cam1's device_id
    clip_payload = {
        "sync_key": "hub-clip-1",
        "device_id": cam1_data["device_id"],
        "start_time": (datetime.utcnow() - timedelta(seconds=30)).isoformat() + "Z",
        "end_time": datetime.utcnow().isoformat() + "Z",
        "duration_seconds": 30.0,
        "fps": 10.0,
        "resolution": "640x480",
        "person_count": 1,
        "recognized_count": 1,
        "video_b64": base64.b64encode(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64).decode("ascii"),
        "appearances": [
            {
                "track_id": 1,
                "user_id": 2,
                "recognition_status": "RECOGNIZED",
                "first_seen_offset_sec": 2.0,
                "last_seen_offset_sec": 8.0,
                "max_confidence": 0.92,
            }
        ],
    }
    clip_body = json.dumps(clip_payload, separators=(",", ":")).encode("utf-8")
    clip_headers = _sign_device_headers(
        hub_a_data["device_id"], hub_a_secret, "POST", "/api/sync/upstream/surveillance-clips", "", clip_body
    )
    clip_res = client.post("/api/sync/upstream/surveillance-clips", content=clip_body, headers=clip_headers)
    assert clip_res.status_code == 200, clip_res.text

    db = Session()
    try:
        stored_clip = db.query(SurveillanceClip).filter_by(sync_key="hub-clip-1").first()
        assert stored_clip is not None and stored_clip.device_id == cam1_data["device_id"]
    finally:
        db.close()

    # 8. Hub A heartbeat propagates liveness to cam1 (online) without touching Hub B's cam2
    hb_payload = {
        "device_id": hub_a_data["device_id"],
        "device_name": "Server Room Hub A",
        "cameras": [
            {"device_id": cam1_data["device_id"], "online": True, "fps": 14.5, "ai_fps": 7.2},
            {"device_id": cam2_data["device_id"], "online": True, "fps": 15.0},  # Not owned by Hub A -> ignored
        ],
    }
    hb_body = json.dumps(hb_payload, separators=(",", ":")).encode("utf-8")
    hb_headers = _sign_device_headers(
        hub_a_data["device_id"], hub_a_secret, "POST", "/api/sync/upstream/heartbeat", "", hb_body
    )
    hb_res = client.post("/api/sync/upstream/heartbeat", content=hb_body, headers=hb_headers)
    assert hb_res.status_code == 200, hb_res.text

    db = Session()
    try:
        c1_row = db.query(Device).filter_by(device_id=cam1_data["device_id"]).first()
        c2_row = db.query(Device).filter_by(device_id=cam2_data["device_id"]).first()
        assert c1_row.last_heartbeat is not None
        assert json.loads(c1_row.telemetry_json)["fps"] == 14.5
        assert c2_row.last_heartbeat is None
    finally:
        db.close()

    # 9. Campus emergency door-mode skips SURVEILLANCE_HUB devices
    em_res = client.post(
        "/api/infra/emergency/door-mode",
        json={"mode": "LOCKDOWN", "reason": "drill"},
    )
    assert em_res.status_code == 200
    assert em_res.json()["total_devices"] == 0
