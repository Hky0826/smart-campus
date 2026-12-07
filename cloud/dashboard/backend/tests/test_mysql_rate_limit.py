"""Unit tests for MySQL/SQLAlchemy-backed rate limiting and login lockouts (replaces Redis)."""

from __future__ import annotations

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.rate_limit import RateLimiter
from app.models.models import Base, LoginLockout, RateLimitBucket


def _make_session_factory():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine, tables=[RateLimitBucket.__table__, LoginLockout.__table__])
    return sessionmaker(autocommit=False, autoflush=False, bind=engine)


def test_database_rate_limiter_enforces_limit_and_resets_after_window(monkeypatch):
    session_factory = _make_session_factory()
    rl = RateLimiter(backend="database", session_factory=session_factory)

    now = [1_700_000_000]
    monkeypatch.setattr("app.core.rate_limit.time.time", lambda: now[0])

    assert rl.allow("login:10.0.0.1", limit=3, window_seconds=60) is True
    assert rl.allow("login:10.0.0.1", limit=3, window_seconds=60) is True
    assert rl.allow("login:10.0.0.1", limit=3, window_seconds=60) is True
    assert rl.allow("login:10.0.0.1", limit=3, window_seconds=60) is False

    # Different key is unaffected
    assert rl.allow("login:10.0.0.2", limit=3, window_seconds=60) is True

    # Advance past window -> resets cleanly
    now[0] += 61
    assert rl.allow("login:10.0.0.1", limit=3, window_seconds=60) is True


def test_database_login_lockout_locks_and_clears(monkeypatch):
    session_factory = _make_session_factory()
    rl = RateLimiter(backend="database", session_factory=session_factory)

    now = [1_700_000_000]
    monkeypatch.setattr("app.core.rate_limit.time.time", lambda: now[0])

    rl.ensure_login_allowed("admin@campus.edu")
    rl.record_failed_login("admin@campus.edu", lockout_seconds=60, threshold=3)
    rl.record_failed_login("admin@campus.edu", lockout_seconds=60, threshold=3)

    # 3rd failure hits threshold and locks
    with pytest.raises(HTTPException) as exc:
        rl.record_failed_login("admin@campus.edu", lockout_seconds=60, threshold=3)
    assert exc.value.status_code == 429

    # Subsequent login check is blocked
    with pytest.raises(HTTPException) as exc2:
        rl.ensure_login_allowed("admin@campus.edu")
    assert exc2.value.status_code == 429

    # Clearing resets lockout immediately
    rl.clear_failed_logins("admin@campus.edu")
    rl.ensure_login_allowed("admin@campus.edu")


def test_production_validate_security_requires_database_backend_not_redis():
    s = Settings()
    s.APP_ENV = "production"
    s.JWT_SECRET = "0123456789abcdef0123456789abcdef"
    s.JWT_ALGORITHM = "HS256"
    s.DEVICE_CREDENTIAL_KEY = "dummy-fernet-key"
    s.DB_USER = "smart_campus_app"
    s.DB_PASSWORD = "strong-db-password"
    s.COOKIE_SECURE = True

    s.RATE_LIMIT_BACKEND = "memory"
    with pytest.raises(RuntimeError, match="RATE_LIMIT_BACKEND"):
        s.validate_security()

    s.RATE_LIMIT_BACKEND = "database"
    s.validate_security()
