"""Regression tests for strict date_from / date_to validation and campus timezone parsing."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

os.environ.setdefault("JWT_SECRET", "test-jwt-secret-key-for-date-filter-0123456789")
os.environ.setdefault("COOKIE_SECURE", "false")

from app.core.database import Base, get_db
from app.core.security import create_access_token, get_password_hash, get_sha256_hash
from app.main import app
from app.models.models import Admin, Department, JWTSession, Staff, User


def _build_client():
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
        db.add(Department(department_id="DEPT-DF", department_name="IT", manager_id=201))
        db.add(
            User(
                user_id=201,
                given_name="Date",
                family_name="Tester",
                email="date.tester@campus.edu",
                is_active=True,
            )
        )
        db.add(Staff(staff_id="STF-201", user_id=201, department_id="DEPT-DF", position="Admin"))
        db.add(
            Admin(
                admin_id="ADM-201",
                user_id=201,
                staff_id="STF-201",
                admin_type="SUPER_ADMIN",
                password_hash=get_password_hash("StrongPassword12345"),
                must_change_password=False,
            )
        )
        jti = "jti-df-201"
        suid = "suid-df-201"
        token = create_access_token(
            data={
                "sub": "ADM-201",
                "user_id": 201,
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
                user_id=201,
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
    return TestClient(app), token


def test_malformed_date_filters_return_400_instead_of_silently_ignoring():
    client, token = _build_client()
    headers = {"Authorization": f"Bearer {token}"}
    try:
        for path in (
            "/api/infra/auth-logs/paginated?date_from=not-a-date",
            "/api/infra/auth-logs/paginated?date_to=2026-99-99",
            "/api/infra/surveillance-logs/paginated?date_from=invalid",
            "/api/infra/auth-logs/export.csv?date_from=bad-date",
        ):
            resp = client.get(path, headers=headers)
            assert resp.status_code == 400, f"Expected 400 for {path}, got {resp.status_code}: {resp.text}"
            assert "ISO-8601" in resp.json().get("detail", "")

        # Valid ISO date-only filters still return 200
        ok = client.get("/api/infra/auth-logs/paginated?date_from=2026-12-01&date_to=2026-12-04", headers=headers)
        assert ok.status_code == 200
    finally:
        app.dependency_overrides.clear()
