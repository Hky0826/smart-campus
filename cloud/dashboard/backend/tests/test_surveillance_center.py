from __future__ import annotations

import base64
from datetime import datetime, timedelta
import hashlib
import hmac
import json
import os
import sys
import time

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

os.environ.setdefault("JWT_SECRET", "test-jwt-secret-key-for-surveillance-center-0123456789")
os.environ.setdefault("COOKIE_SECURE", "false")

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app.core.config import settings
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
    User,
)


def _sign_device_headers(device_id: str, secret: str, method: str, path: str, body_bytes: bytes) -> dict:
    ts = str(int(time.time()))
    nonce = "nonce-" + os.urandom(12).hex()
    sig = sign_request(secret, method, path, "", ts, nonce, body_bytes)
    return {
        "X-Device-ID": device_id,
        "X-Device-Timestamp": ts,
        "X-Device-Nonce": nonce,
        "X-Device-Signature": sig,
        "Content-Type": "application/json",
    }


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
    node1 = Node(node_id=1, floorplan_id=1, room_label="Main Lobby", node_type="ENTRANCE", coord_x=10.0, coord_y=10.0)
    node2 = Node(node_id=2, floorplan_id=1, room_label="Lab Corridor", node_type="CORRIDOR", coord_x=20.0, coord_y=20.0)
    dept = Department(department_id="DEPT-SEC", department_name="Security", manager_id=1)
    u_admin = User(user_id=1, given_name="Super", family_name="Admin", email="admin@campus.edu", is_active=True)
    u_alice = User(user_id=2, given_name="Alice", family_name="Tan", email="alice@campus.edu", is_active=True)
    u_bob = User(user_id=3, given_name="Bob", family_name="Lim", email="bob@campus.edu", is_active=True)
    staff = Staff(staff_id="STF-1", user_id=1, department_id="DEPT-SEC", position="Chief")
    admin = Admin(
        admin_id="ADM-1",
        user_id=1,
        staff_id="STF-1",
        admin_type="SUPER_ADMIN",
        password_hash="x",
        must_change_password=False,
    )
    surv_cam = Device(
        device_id="SURV-LOBBY-01",
        device_name="Lobby Ceiling Cam",
        device_type="SURVEILLANCE_CAM",
        node_id=1,
        device_secret_ciphertext=encrypt_device_secret("sec-surv-0123456789abcdef0123456789abcdef"),
        last_heartbeat=datetime.utcnow(),
    )
    gate_cam = Device(
        device_id="ENTRY-PI5-01",
        device_name="Raspberry pi 5",
        device_type="ENTRY_GATE",
        node_id=2,
        device_secret_ciphertext=encrypt_device_secret("sec-gate-0123456789abcdef0123456789abcdef"),
        last_heartbeat=datetime.utcnow(),
    )
    db.add_all([bldg, fp, node1, node2, dept, u_admin, u_alice, u_bob, staff, admin, surv_cam, gate_cam])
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


def test_surveillance_cameras_separated_and_clip_search_range_stream_and_purge():
    client, SessionMaker = _make_client()
    try:
        # 1. Camera listing cleanly separates Surveillance vs Access Control
        r_cams = client.get("/api/surveillance/cameras")
        assert r_cams.status_code == 200
        cams_body = r_cams.json()
        assert len(cams_body["surveillance_cameras"]) == 1
        assert cams_body["surveillance_cameras"][0]["device_id"] == "SURV-LOBBY-01"
        assert len(cams_body["access_control_cameras"]) == 1
        assert cams_body["access_control_cameras"][0]["device_id"] == "ENTRY-PI5-01"

        # 2. Add Bob to Surveillance Watchlist
        r_wl = client.post(
            "/api/surveillance/watchlist",
            json={"user_id": 3, "severity": "CRITICAL", "reason": "Restricted lab access watch"},
        )
        assert r_wl.status_code == 201
        wl_id = r_wl.json()["watchlist_id"]

        # 3. Upload a clip from SURV-LOBBY-01 containing Alice (offset 12.5s) and Bob (watchlist!)
        fake_mp4 = b"\x00\x00\x00\x18ftypmp42" + (b"A" * 2048)
        now = datetime.utcnow()
        clip_payload = {
            "sync_key": "clip-sync-key-001",
            "device_id": "SURV-LOBBY-01",
            "start_time": (now - timedelta(minutes=10)).isoformat(),
            "end_time": (now - timedelta(minutes=9)).isoformat(),
            "duration_seconds": 60.0,
            "fps": 10.0,
            "resolution": "640x480",
            "person_count": 2,
            "recognized_count": 2,
            "has_unknown": False,
            "trigger_type": "CONTINUOUS",
            "appearances": [
                {
                    "track_id": 1,
                    "user_id": 2,
                    "recognition_status": "RECOGNIZED",
                    "first_seen_offset_sec": 12.5,
                    "last_seen_offset_sec": 28.0,
                    "max_confidence": 0.91,
                },
                {
                    "track_id": 2,
                    "user_id": 3,
                    "recognition_status": "RECOGNIZED",
                    "first_seen_offset_sec": 35.0,
                    "last_seen_offset_sec": 42.0,
                    "max_confidence": 0.87,
                },
            ],
            "video_b64": base64.b64encode(fake_mp4).decode("ascii"),
            "video_filename": "clip_001.mp4",
        }
        raw_body = json.dumps(clip_payload).encode("utf-8")
        headers = _sign_device_headers(
            "SURV-LOBBY-01",
            "sec-surv-0123456789abcdef0123456789abcdef",
            "POST",
            "/api/sync/upstream/surveillance-clips",
            raw_body,
        )
        r_up = client.post("/api/sync/upstream/surveillance-clips", content=raw_body, headers=headers)
        assert r_up.status_code == 200
        up_body = r_up.json()
        assert up_body["status"] == "stored"
        assert up_body["has_watchlist_hit"] is True
        clip_id = up_body["clip_id"]

        # Duplicate sync_key is idempotent
        headers_dup = _sign_device_headers(
            "SURV-LOBBY-01",
            "sec-surv-0123456789abcdef0123456789abcdef",
            "POST",
            "/api/sync/upstream/surveillance-clips",
            raw_body,
        )
        r_dup = client.post("/api/sync/upstream/surveillance-clips", content=raw_body, headers=headers_dup)
        assert r_dup.status_code == 200
        assert r_dup.json()["status"] == "duplicate"

        # 4. Search footage for Alice (user_id=2) within last 1h -> returns exact offset 12.5s & journey
        r_search = client.get(
            "/api/surveillance/search/footage",
            params={
                "user_id": 2,
                "start_time": (now - timedelta(hours=1)).isoformat(),
                "end_time": (now + timedelta(minutes=5)).isoformat(),
            },
        )
        assert r_search.status_code == 200
        s_body = r_search.json()
        assert s_body["total"] == 1
        assert s_body["items"][0]["matched_offset_sec"] == 12.5
        assert len(s_body["journey"]) == 1
        assert s_body["journey"][0]["device_name"] == "Lobby Ceiling Cam"

        # 5. HTTP Range (206 Partial Content) video streaming works
        r_stream = client.get(
            f"/api/surveillance/clips/{clip_id}/stream",
            headers={"Range": "bytes=0-127"},
        )
        assert r_stream.status_code == 206
        assert len(r_stream.content) == 128
        assert r_stream.headers["content-range"].startswith("bytes 0-127/")

        # 6. Camera 24h timeline endpoint works
        r_tl = client.get(
            "/api/surveillance/cameras/SURV-LOBBY-01/timeline",
            params={"date": (now - timedelta(minutes=10)).strftime("%Y-%m-%d")},
        )
        assert r_tl.status_code == 200
        assert len(r_tl.json()["hours"]) == 24
        assert len(r_tl.json()["clips"]) == 1

        # 7. Retention stats default to 90 days; bookmarked clips are protected from purge
        r_stats = client.get("/api/surveillance/storage/stats")
        assert r_stats.status_code == 200
        assert r_stats.json()["retention_days"] == settings.SURVEILLANCE_RETENTION_DAYS

        # Bookmark the clip, then backdate retention_expires_at to past -> must NOT be purged
        r_bm = client.patch(
            f"/api/surveillance/clips/{clip_id}/bookmark",
            json={"is_bookmarked": True, "bookmark_note": "Evidence Case #1"},
        )
        assert r_bm.status_code == 200
        assert r_bm.json()["is_bookmarked"] is True

        db = SessionMaker()
        c_row = db.query(SurveillanceClip).filter_by(clip_id=clip_id).first()
        c_row.retention_expires_at = datetime.utcnow() - timedelta(days=1)
        db.commit()
        db.close()

        r_purge_protected = client.post("/api/surveillance/storage/purge", json={"dry_run": False})
        assert r_purge_protected.status_code == 200
        assert r_purge_protected.json()["deleted_count"] == 0

        # Unbookmark -> now eligible and purged cleanly
        client.patch(f"/api/surveillance/clips/{clip_id}/bookmark", json={"is_bookmarked": False})
        r_purge = client.post("/api/surveillance/storage/purge", json={"dry_run": False})
        assert r_purge.status_code == 200
        assert r_purge.json()["deleted_count"] == 1

        # Cleanup watchlist entry
        r_del_wl = client.delete(f"/api/surveillance/watchlist/{wl_id}")
        assert r_del_wl.status_code == 200
    finally:
        app.dependency_overrides.clear()
