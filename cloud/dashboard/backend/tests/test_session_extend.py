from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

os.environ.setdefault("JWT_SECRET", "test-jwt-secret-key-for-session-extend-0123456789")
os.environ.setdefault("COOKIE_SECURE", "false")

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app.core.config import settings
from app.core.database import Base, get_db
from app.core.security import create_access_token, get_password_hash, get_sha256_hash
from app.main import app
from app.models.models import Admin, Department, JWTSession, Staff, User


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

    app.dependency_overrides[get_db] = _override_db
    db = TestingSession()
    dept = Department(department_id="DEPT-IT", department_name="IT", manager_id=10)
    db.add(dept)
    user = User(
        user_id=10,
        given_name="Alice",
        family_name="Admin",
        email="alice.admin@campus.edu",
        is_active=True,
    )
    db.add(user)
    staff = Staff(
        staff_id="STF-10",
        user_id=10,
        department_id="DEPT-IT",
        position="System Admin",
    )
    db.add(staff)
    admin = Admin(
        admin_id="ADM-10",
        user_id=10,
        staff_id="STF-10",
        admin_type="SUPER_ADMIN",
        password_hash=get_password_hash("StrongPassword12345"),
        must_change_password=False,
    )
    db.add(admin)
    db.commit()
    db.close()

    client = TestClient(app)
    return client, TestingSession


def _seed_session(SessionMaker, *, expires_delta: timedelta, is_revoked: bool = False):
    db = SessionMaker()
    try:
        jti = "jti-" + os.urandom(8).hex()
        suid = "suid-" + os.urandom(8).hex()
        token = create_access_token(
            data={
                "sub": "ADM-10",
                "user_id": 10,
                "admin_type": "SUPER_ADMIN",
                "principal_type": "ADMIN",
            },
            expires_delta=expires_delta,
            session_uuid=suid,
            jti=jti,
        )
        sess = JWTSession(
            user_id=10,
            token_hash=get_sha256_hash(token),
            issued_at=datetime.utcnow() - timedelta(hours=2),
            expires_at=datetime.utcnow() + expires_delta,
            is_revoked=is_revoked,
            session_uuid=suid,
            jti=jti,
            principal_type="ADMIN",
        )
        db.add(sess)
        db.commit()
        return token, jti
    finally:
        db.close()


def test_expired_session_within_grace_can_be_extended_and_rotates():
    client, SessionMaker = _make_client()
    try:
        expired_token, old_jti = _seed_session(SessionMaker, expires_delta=timedelta(minutes=-15))
        csrf = "test-csrf-token-123"
        client.cookies.set(settings.ACCESS_COOKIE_NAME, expired_token)
        client.cookies.set(settings.CSRF_COOKIE_NAME, csrf)

        # Normal protected endpoint must still reject expired token
        r_me = client.get("/api/auth/me")
        assert r_me.status_code == 401

        # Session status reports expired=True, can_extend=True
        r_status = client.get("/api/auth/session")
        assert r_status.status_code == 200
        body = r_status.json()
        assert body["expired"] is True
        assert body["can_extend"] is True

        # Extend rotates the session and issues fresh cookies
        r_ext = client.post("/api/auth/extend", headers={"X-CSRF-Token": csrf})
        assert r_ext.status_code == 200
        ext_body = r_ext.json()
        assert ext_body["extended"] is True
        assert ext_body["email"] == "alice.admin@campus.edu"

        # Protected endpoint now works immediately with the rotated cookie
        r_me_after = client.get("/api/auth/me")
        assert r_me_after.status_code == 200
        assert r_me_after.json()["admin_id"] == "ADM-10"

        # Old session was revoked (cannot be replayed)
        db = SessionMaker()
        old_sess = db.query(JWTSession).filter_by(jti=old_jti).first()
        assert old_sess is not None and old_sess.is_revoked is True
        db.close()
    finally:
        app.dependency_overrides.clear()


def test_revoked_and_past_grace_sessions_cannot_be_extended():
    client, SessionMaker = _make_client()
    try:
        csrf = "test-csrf-token-456"

        # 1. Revoked session cannot be extended
        revoked_token, _ = _seed_session(
            SessionMaker, expires_delta=timedelta(minutes=-5), is_revoked=True
        )
        client.cookies.set(settings.ACCESS_COOKIE_NAME, revoked_token)
        client.cookies.set(settings.CSRF_COOKIE_NAME, csrf)
        r_revoked = client.post("/api/auth/extend", headers={"X-CSRF-Token": csrf})
        assert r_revoked.status_code == 401

        # 2. Session expired beyond SESSION_EXTEND_GRACE_MINUTES cannot be extended
        ancient_token, _ = _seed_session(
            SessionMaker,
            expires_delta=timedelta(minutes=-(settings.SESSION_EXTEND_GRACE_MINUTES + 30)),
        )
        client.cookies.set(settings.ACCESS_COOKIE_NAME, ancient_token)
        client.cookies.set(settings.CSRF_COOKIE_NAME, csrf)
        r_ancient = client.post("/api/auth/extend", headers={"X-CSRF-Token": csrf})
        assert r_ancient.status_code == 401
    finally:
        app.dependency_overrides.clear()
