import io
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import cv2
import jwt
import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings
from app.core.csrf import CSRFMiddleware
from app.core.database import Base, get_db
from app.models.models import BiometricConsentRecord, JWTSession, User, UserFaceEmbedding, UserImage
from app.routers import auth as auth_router
from app.routers import self_enroll as self_enroll_router
from app.services.biometric_consent import CONSENT_POLICY_VERSION, get_policy_sha256
from app.services.live_face_enrollment import clear_live_session, process_live_frame, start_live_session


def _synthetic_face_image() -> np.ndarray:
    """Create a textured 320x320 image with high Laplacian variance so blur check passes."""
    rng = np.random.default_rng(42)
    img = rng.integers(40, 215, size=(320, 320, 3), dtype=np.uint8)
    cv2.rectangle(img, (80, 60), (240, 240), (200, 180, 160), 2)
    return img


def _make_fake_detector(yaw_ratio: float, pitch_ratio: float):
    """Build a stub detector returning 5-point landmarks matching the requested yaw/pitch ratios."""
    left_eye_x, right_eye_x = 120.0, 200.0  # denom_yaw = 80
    eye_y, mouth_y = 120.0, 200.0           # denom_pitch = 80
    nose_x = left_eye_x + yaw_ratio * (right_eye_x - left_eye_x)
    nose_y = eye_y + pitch_ratio * (mouth_y - eye_y)

    class _StubDetector:
        def detect(self, img):
            return [
                {
                    "bbox": [90, 80, 230, 230],
                    "landmarks": [
                        [left_eye_x, eye_y],
                        [right_eye_x, eye_y],
                        [nose_x, nose_y],
                        [135.0, mouth_y],
                        [185.0, mouth_y],
                    ],
                }
            ]

    return _StubDetector()


@pytest.fixture()
def portal_client(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    db = TestingSessionLocal()
    student_user = User(
        given_name="Mei",
        family_name="Ling",
        email="mei.ling@student.qiu.edu.my",
        is_active=True,
    )
    db.add(student_user)
    db.commit()
    db.refresh(student_user)
    user_id = student_user.user_id
    db.close()

    monkeypatch.setattr(settings, "JWT_SECRET", "test-secret-key-with-at-least-32-characters!!")
    monkeypatch.setattr(settings, "JWT_ALGORITHM", "HS256")
    monkeypatch.setattr(settings, "COOKIE_SECURE", False)
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "test-client-id.apps.googleusercontent.com")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setattr(settings, "GOOGLE_REDIRECT_URI", "http://localhost:8000/api/auth/google/callback")
    monkeypatch.setattr(settings, "GOOGLE_ALLOWED_DOMAINS", ("qiu.edu.my",))
    monkeypatch.setattr(settings, "DASHBOARD_ORIGINS", ("http://localhost:5173", "http://localhost:8000"))

    app = FastAPI()
    app.add_middleware(CSRFMiddleware)
    app.include_router(auth_router.router, prefix="/api")
    app.include_router(self_enroll_router.router, prefix="/api")
    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app, base_url="http://localhost:8000") as client:
        yield client, TestingSessionLocal, user_id


def _sign_in_portal_student(client: TestClient, monkeypatch):
    resp = client.get("/api/auth/google/login?flow=portal&origin=http://localhost:5173", follow_redirects=False)
    assert resp.status_code == 302
    qs = parse_qs(urlparse(resp.headers["location"]).query)
    state = qs["state"][0]
    state_cookie = resp.cookies.get(settings.GOOGLE_OAUTH_STATE_COOKIE_NAME)
    payload = jwt.decode(state_cookie, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])
    nonce = payload["nonce"]
    assert payload["flow"] == "portal"

    monkeypatch.setattr(auth_router, "_exchange_google_code", lambda *a, **k: {"id_token": "fake"})
    monkeypatch.setattr(
        auth_router,
        "_verify_google_id_token",
        lambda raw: {
            "iss": "https://accounts.google.com",
            "nonce": nonce,
            "email": "mei.ling@student.qiu.edu.my",
            "email_verified": True,
            "hd": "qiu.edu.my",
        },
    )

    cb = client.get(f"/api/auth/google/callback?code=abc&state={state}", follow_redirects=False)
    assert cb.status_code == 302
    assert cb.headers["location"] == "http://localhost:5173/enroll"
    csrf = cb.cookies.get(settings.CSRF_COOKIE_NAME)
    assert cb.cookies.get(settings.PORTAL_ACCESS_COOKIE_NAME)
    assert csrf
    return csrf


def test_portal_sso_authenticates_non_admin_user_and_enforces_consent(portal_client, monkeypatch):
    client, SessionLocal, user_id = portal_client
    csrf = _sign_in_portal_student(client, monkeypatch)

    # Portal session works on /api/self-enroll/me, NOT on admin /api/auth/me
    me = client.get("/api/self-enroll/me")
    assert me.status_code == 200
    assert me.json()["email"] == "mei.ling@student.qiu.edu.my"
    assert me.json()["consent"]["has_consented"] is False

    admin_me = client.get("/api/auth/me")
    assert admin_me.status_code == 401

    # Fail-closed: cannot start live enrollment without explicit consent
    blocked = client.post("/api/self-enroll/live/start", headers={"X-CSRF-Token": csrf})
    assert blocked.status_code == 403

    # Rejects incomplete consent checkboxes
    bad_consent = client.post(
        "/api/self-enroll/consent",
        json={
            "policy_version": CONSENT_POLICY_VERSION,
            "acknowledgements": {"capture_and_store_images": True},
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert bad_consent.status_code == 400

    # Accept all explicit acknowledgements
    ok_consent = client.post(
        "/api/self-enroll/consent",
        json={
            "policy_version": CONSENT_POLICY_VERSION,
            "acknowledgements": {
                "capture_and_store_images": True,
                "extract_biometric_templates": True,
                "understand_retention_and_withdrawal": True,
            },
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert ok_consent.status_code == 200
    assert ok_consent.json()["consent"]["has_consented"] is True
    assert ok_consent.json()["consent"]["policy_sha256"] == get_policy_sha256()

    # Now live enrollment start succeeds
    started = client.post("/api/self-enroll/live/start", headers={"X-CSRF-Token": csrf})
    assert started.status_code == 200

    # Seed a dummy image + embedding to verify withdrawal erases them
    db = SessionLocal()
    try:
        db.add(UserImage(user_id=user_id, template_name="front", image_path="nonexistent/front.jpg"))
        db.add(UserFaceEmbedding(user_id=user_id, template_name="front", model_name="openvc_sface", embedding=b"\x00" * 16))
        db.commit()
    finally:
        db.close()

    # Withdraw consent -> erases images & embeddings, blocks live enrollment again
    withdrawn = client.post("/api/self-enroll/consent/withdraw", headers={"X-CSRF-Token": csrf})
    assert withdrawn.status_code == 200
    assert withdrawn.json()["consent"]["status"] == "WITHDRAWN"
    assert withdrawn.json()["face_enrolled"] is False

    blocked_again = client.post("/api/self-enroll/live/start", headers={"X-CSRF-Token": csrf})
    assert blocked_again.status_code == 403

    db = SessionLocal()
    try:
        assert db.query(UserImage).filter_by(user_id=user_id).count() == 0
        assert db.query(UserFaceEmbedding).filter_by(user_id=user_id).count() == 0
        records = db.query(BiometricConsentRecord).filter_by(user_id=user_id).all()
        assert [r.status for r in records] == ["GRANTED", "WITHDRAWN"]
        assert db.query(JWTSession).filter_by(principal_type="USER_PORTAL").count() == 1
    finally:
        db.close()


def test_baseline_calibrated_pose_engine_handles_all_five_directions():
    from app.services.live_face_enrollment import REQUIRED_HOLD_FRAMES

    uid = 99991
    clear_live_session(uid)
    start_live_session(uid)
    img = _synthetic_face_image()

    def _hold(target_pose: str, yaw_ratio: float, pitch_ratio: float):
        det = _make_fake_detector(yaw_ratio=yaw_ratio, pitch_ratio=pitch_ratio)
        last = None
        for i in range(REQUIRED_HOLD_FRAMES):
            last = process_live_frame(user_id=uid, target_pose=target_pose, img=img, detector=det)
            if i < REQUIRED_HOLD_FRAMES - 1:
                assert last["success"] is False
                assert last["holding"] is True
        assert last["success"] is True
        return last

    # 1. Front capture (requires 3 consecutive hold frames — single twitch won't snap)
    res_front = _hold("front", yaw_ratio=0.50, pitch_ratio=0.45)
    assert "front" in res_front["captured_poses"]

    # 2. Cross-axis isolation: turning LEFT while target is `slightly_up` must NOT capture!
    for _ in range(REQUIRED_HOLD_FRAMES + 1):
        res_cross = process_live_frame(
            user_id=uid,
            target_pose="slightly_up",
            img=img,
            detector=_make_fake_detector(yaw_ratio=0.72, pitch_ratio=0.35),
        )
        assert res_cross["success"] is False
        assert "Face forward" in res_cross["guidance"]

    # 3. Left turn
    _hold("left_30", yaw_ratio=0.72, pitch_ratio=0.45)

    # 4. Right turn
    _hold("right_30", yaw_ratio=0.28, pitch_ratio=0.45)

    # 5. Slightly up (facing forward)
    _hold("slightly_up", yaw_ratio=0.50, pitch_ratio=0.28)

    # 6. Neutral forward face must NOT falsely trigger slightly_down
    for _ in range(REQUIRED_HOLD_FRAMES + 1):
        res_neutral = process_live_frame(
            user_id=uid,
            target_pose="slightly_down",
            img=img,
            detector=_make_fake_detector(yaw_ratio=0.50, pitch_ratio=0.47),
        )
        assert res_neutral["success"] is False

    # 7. Slightly down (facing forward)
    res_down = _hold("slightly_down", yaw_ratio=0.50, pitch_ratio=0.64)
    assert set(res_down["captured_poses"]) == {"front", "left_30", "right_30", "slightly_up", "slightly_down"}

    clear_live_session(uid)


def test_google_login_uses_devtunnel_callback_when_accessed_via_allowed_tunnel(portal_client, monkeypatch):
    client, _, _ = portal_client
    tunnel_origin = "https://4rt0p88q-8000.asse.devtunnels.ms"
    monkeypatch.setattr(
        settings,
        "DASHBOARD_ORIGINS",
        ("http://localhost:5173", "http://localhost:8000", tunnel_origin),
    )

    resp = client.get(
        f"/api/auth/google/login?flow=portal&origin={tunnel_origin}",
        headers={
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": "4rt0p88q-8000.asse.devtunnels.ms",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    qs = parse_qs(urlparse(resp.headers["location"]).query)
    assert qs["redirect_uri"] == [f"{tunnel_origin}/api/auth/google/callback"]
