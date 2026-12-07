"""Regression tests for Phase 1 auth, JWT validation, and eager-loading optimizations."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

os.environ.setdefault("JWT_SECRET", "test-jwt-secret-key-for-security-perf-0123456789")
os.environ.setdefault("COOKIE_SECURE", "false")

from app.core.database import Base, get_db
from app.core.security import create_access_token, get_password_hash, get_sha256_hash, resolve_admin_session
from app.main import app
from app.models.models import Admin, Department, JWTSession, Staff, User


def _build_test_app():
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
    try:
        db.add(Department(department_id="DEPT-PERF", department_name="IT", manager_id=101))
        db.add(
            User(
                user_id=101,
                given_name="Perf",
                family_name="Admin",
                email="perf.admin@campus.edu",
                is_active=True,
            )
        )
        db.add(
            Staff(
                staff_id="STF-101",
                user_id=101,
                department_id="DEPT-PERF",
                position="Admin",
            )
        )
        db.add(
            Admin(
                admin_id="ADM-101",
                user_id=101,
                staff_id="STF-101",
                admin_type="SUPER_ADMIN",
                password_hash=get_password_hash("StrongPassword12345"),
                must_change_password=False,
            )
        )
        jti = "jti-perf-101"
        suid = "suid-perf-101"
        token = create_access_token(
            data={
                "sub": "ADM-101",
                "user_id": 101,
                "admin_type": "SUPER_ADMIN",
                "principal_type": "ADMIN",
            },
            expires_delta=timedelta(minutes=30),
            session_uuid=suid,
            jti=jti,
        )
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        db.add(
            JWTSession(
                user_id=101,
                token_hash=get_sha256_hash(token),
                issued_at=now,
                expires_at=now + timedelta(minutes=30),
                is_revoked=False,
                session_uuid=suid,
                jti=jti,
                principal_type="ADMIN",
            )
        )
        db.commit()
    finally:
        db.close()

    return TestClient(app), engine, token


def test_get_current_admin_does_not_call_mkdir_and_eager_loads_user():
    client, engine, token = _build_test_app()
    queries: list[str] = []

    def _capture_sql(_conn, _cursor, statement, _parameters, _context, _executemany):
        queries.append(statement)

    event.listen(engine, "before_cursor_execute", _capture_sql)
    try:
        with patch.object(Path, "mkdir", side_effect=AssertionError("mkdir must not run on auth requests")):
            resp = client.get(
                "/api/auth/session",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert resp.status_code == 200
            assert resp.json()["expired"] is False

            me_resp = client.get(
                "/api/auth/me",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert me_resp.status_code == 200

            # Measure resolve_admin_session directly: 1 JWTSession query + 1 joined Admin+User query.
            queries.clear()
            TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
            with TestingSession() as db:
                _aid, _sess, admin = resolve_admin_session(token, db, verify_exp=True, load_admin=True)
                assert admin is not None and admin.user.is_active is True
            assert len(queries) == 2, f"Expected 2 SQL queries for resolve_admin_session, got {len(queries)}: {queries}"
            assert "LEFT OUTER JOIN users" in queries[1] or "JOIN users" in queries[1]
    finally:
        event.remove(engine, "before_cursor_execute", _capture_sql)
        app.dependency_overrides.clear()
