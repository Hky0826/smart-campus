import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings
from app.core.database import Base, get_db
from app.core.security import get_password_hash
from app.models.models import Admin, Department, JWTSession, Staff, User
from app.routers import auth as auth_router


@pytest.fixture()
def sso_client(monkeypatch):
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

    # Seed an active admin and a deactivated admin with university emails
    db = TestingSessionLocal()
    active_user = User(
        given_name="Alice",
        family_name="Tan",
        email="alice@qiu.edu.my",
        is_active=True,
    )
    inactive_user = User(
        given_name="Bob",
        family_name="Lim",
        email="bob@qiu.edu.my",
        is_active=False,
    )
    db.add_all([active_user, inactive_user])
    db.flush()

    dept = Department(
        department_id="DEPT-IT",
        department_name="Information Technology",
        manager_id="STF-001",
    )
    staff1 = Staff(
        staff_id="STF-001",
        user_id=active_user.user_id,
        department_id="DEPT-IT",
        position="Admin",
    )
    staff2 = Staff(
        staff_id="STF-002",
        user_id=inactive_user.user_id,
        department_id="DEPT-IT",
        position="Admin",
    )
    db.add_all([dept, staff1, staff2])
    db.flush()

    admin1 = Admin(
        admin_id="ADM-001",
        user_id=active_user.user_id,
        staff_id="STF-001",
        admin_type="SUPER_ADMIN",
        password_hash=get_password_hash("VeryStrongPass1234!"),
        must_change_password=False,
    )
    admin2 = Admin(
        admin_id="ADM-002",
        user_id=inactive_user.user_id,
        staff_id="STF-002",
        admin_type="SYSTEM_ADMIN",
        password_hash=get_password_hash("VeryStrongPass1234!"),
        must_change_password=False,
    )
    db.add_all([admin1, admin2])
    db.commit()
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
    app.include_router(auth_router.router, prefix="/api")
    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app, base_url="http://localhost:8000") as client:
        yield client, TestingSessionLocal


def _start_login(client: TestClient, origin: str = "http://localhost:5173"):
    resp = client.get(f"/api/auth/google/login?origin={origin}", follow_redirects=False)
    assert resp.status_code == 302
    parsed = urlparse(resp.headers["location"])
    qs = parse_qs(parsed.query)
    state_cookie = resp.cookies.get(settings.GOOGLE_OAUTH_STATE_COOKIE_NAME)
    assert state_cookie
    payload = jwt.decode(state_cookie, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])
    return qs["state"][0], payload["nonce"], qs


def test_google_config_returns_enabled_and_domains(sso_client):
    client, _ = sso_client
    resp = client.get("/api/auth/google/config")
    assert resp.status_code == 200
    assert resp.json() == {"enabled": True, "allowed_domains": ["qiu.edu.my"]}


def test_google_login_sets_pkce_state_and_hd_hint(sso_client):
    client, _ = sso_client
    state, nonce, qs = _start_login(client)
    assert state
    assert nonce
    assert qs["client_id"] == ["test-client-id.apps.googleusercontent.com"]
    assert qs["redirect_uri"] == ["http://localhost:8000/api/auth/google/callback"]
    assert qs["code_challenge_method"] == ["S256"]
    assert qs["hd"] == ["qiu.edu.my"]


def test_google_callback_rejects_missing_or_mismatched_state(sso_client):
    client, _ = sso_client
    resp = client.get("/api/auth/google/callback?code=abc&state=wrong", follow_redirects=False)
    assert resp.status_code == 302
    assert "sso_error=invalid_state" in resp.headers["location"]


def test_google_callback_rejects_personal_gmail(sso_client, monkeypatch):
    client, _ = sso_client
    state, nonce, _ = _start_login(client)

    monkeypatch.setattr(auth_router, "_exchange_google_code", lambda *a, **k: {"id_token": "fake"})
    monkeypatch.setattr(
        auth_router,
        "_verify_google_id_token",
        lambda raw: {
            "iss": "https://accounts.google.com",
            "nonce": nonce,
            "email": "someone@gmail.com",
            "email_verified": True,
        },
    )

    resp = client.get(f"/api/auth/google/callback?code=abc&state={state}", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"] == "http://localhost:5173/?sso_error=domain_not_allowed"


def test_google_callback_rejects_unregistered_university_user(sso_client, monkeypatch):
    client, _ = sso_client
    state, nonce, _ = _start_login(client)

    monkeypatch.setattr(auth_router, "_exchange_google_code", lambda *a, **k: {"id_token": "fake"})
    monkeypatch.setattr(
        auth_router,
        "_verify_google_id_token",
        lambda raw: {
            "iss": "https://accounts.google.com",
            "nonce": nonce,
            "email": "student@student.qiu.edu.my",
            "email_verified": True,
            "hd": "qiu.edu.my",
        },
    )

    resp = client.get(f"/api/auth/google/callback?code=abc&state={state}", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"] == "http://localhost:5173/?sso_error=not_registered"


def test_google_callback_rejects_inactive_admin(sso_client, monkeypatch):
    client, _ = sso_client
    state, nonce, _ = _start_login(client)

    monkeypatch.setattr(auth_router, "_exchange_google_code", lambda *a, **k: {"id_token": "fake"})
    monkeypatch.setattr(
        auth_router,
        "_verify_google_id_token",
        lambda raw: {
            "iss": "https://accounts.google.com",
            "nonce": nonce,
            "email": "bob@qiu.edu.my",
            "email_verified": True,
            "hd": "qiu.edu.my",
        },
    )

    resp = client.get(f"/api/auth/google/callback?code=abc&state={state}", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"] == "http://localhost:5173/?sso_error=account_inactive"


def test_google_callback_authenticates_active_university_admin(sso_client, monkeypatch):
    client, SessionLocal = sso_client
    state, nonce, _ = _start_login(client)

    monkeypatch.setattr(auth_router, "_exchange_google_code", lambda *a, **k: {"id_token": "fake"})
    monkeypatch.setattr(
        auth_router,
        "_verify_google_id_token",
        lambda raw: {
            "iss": "https://accounts.google.com",
            "nonce": nonce,
            "email": "Alice@QIU.EDU.MY",
            "email_verified": True,
            "hd": "qiu.edu.my",
        },
    )

    resp = client.get(f"/api/auth/google/callback?code=abc&state={state}", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"] == "http://localhost:5173/dashboard/overview"
    assert resp.cookies.get(settings.ACCESS_COOKIE_NAME)
    assert resp.cookies.get(settings.CSRF_COOKIE_NAME)

    # Verify session cookie authenticates /api/auth/me
    me = client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["admin_id"] == "ADM-001"
    assert me.json()["admin_type"] == "SUPER_ADMIN"

    db = SessionLocal()
    try:
        assert db.query(JWTSession).count() == 1
    finally:
        db.close()
