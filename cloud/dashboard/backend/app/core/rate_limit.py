"""Rate limiting and login lockout backed by MySQL (SQLAlchemy) in production, with bounded in-memory dev fallback."""

from __future__ import annotations

import time
from collections import defaultdict, deque
from dataclasses import dataclass
from threading import Lock
from typing import Callable, Optional

from fastapi import HTTPException, Request

from app.core.config import settings


@dataclass
class _Bucket:
    hits: deque[float]


_MAX_MEMORY_BUCKETS = 10_000
_PRUNE_INTERVAL_SECONDS = 300


class RateLimiter:
    """Persistent MySQL/SQLAlchemy rate limiter (production) with bounded in-memory fallback (dev/test)."""

    def __init__(self, *, backend: Optional[str] = None, session_factory: Optional[Callable] = None) -> None:
        self._buckets: dict[str, _Bucket] = defaultdict(lambda: _Bucket(deque()))
        self._lock = Lock()
        self._last_prune_ts: float = 0.0
        self._session_factory = session_factory
        resolved = (backend or settings.RATE_LIMIT_BACKEND or "memory").strip().lower()
        self.use_database = resolved in {"database", "mysql"} or settings.APP_ENV == "production"

    def _get_session(self):
        if self._session_factory is not None:
            return self._session_factory()
        from app.core.database import SessionLocal
        return SessionLocal()

    def _maybe_prune_db(self, db, now_epoch: int) -> None:
        now_mono = time.monotonic()
        if now_mono - self._last_prune_ts < _PRUNE_INTERVAL_SECONDS:
            return
        self._last_prune_ts = now_mono
        try:
            from app.models.models import LoginLockout, RateLimitBucket
            db.query(RateLimitBucket).filter(RateLimitBucket.expires_at <= now_epoch).delete(synchronize_session=False)
            db.query(LoginLockout).filter(
                LoginLockout.window_expires_at <= now_epoch,
                LoginLockout.locked_until <= now_epoch,
            ).delete(synchronize_session=False)
        except Exception:
            pass

    def allow(self, key: str, limit: int, window_seconds: int) -> bool:
        if self.use_database:
            return self._allow_db(key, limit, window_seconds)
        return self._allow_memory(key, limit, window_seconds)

    def _allow_memory(self, key: str, limit: int, window_seconds: int) -> bool:
        now = time.monotonic()
        with self._lock:
            if len(self._buckets) > _MAX_MEMORY_BUCKETS:
                expired_keys = [
                    k for k, b in self._buckets.items()
                    if not b.hits or b.hits[-1] <= now - window_seconds
                ]
                for k in expired_keys:
                    self._buckets.pop(k, None)
            bucket = self._buckets[key]
            while bucket.hits and bucket.hits[0] <= now - window_seconds:
                bucket.hits.popleft()
            if len(bucket.hits) >= limit:
                return False
            bucket.hits.append(now)
            return True

    def _allow_db(self, key: str, limit: int, window_seconds: int) -> bool:
        from sqlalchemy.exc import IntegrityError
        from app.models.models import RateLimitBucket

        now_epoch = int(time.time())
        db = self._get_session()
        try:
            is_sqlite = db.bind is not None and db.bind.dialect.name == "sqlite"
            q = db.query(RateLimitBucket).filter(RateLimitBucket.bucket_key == key)
            if not is_sqlite:
                q = q.with_for_update()
            row = q.first()
            if row is None:
                row = RateLimitBucket(
                    bucket_key=key,
                    hit_count=1,
                    expires_at=now_epoch + int(window_seconds),
                )
                db.add(row)
                try:
                    self._maybe_prune_db(db, now_epoch)
                    db.commit()
                    return 1 <= limit
                except IntegrityError:
                    db.rollback()
                    q2 = db.query(RateLimitBucket).filter(RateLimitBucket.bucket_key == key)
                    if not is_sqlite:
                        q2 = q2.with_for_update()
                    row = q2.first()
                    if row is None:
                        return True
            if row.expires_at <= now_epoch:
                row.hit_count = 1
                row.expires_at = now_epoch + int(window_seconds)
            else:
                row.hit_count = int(row.hit_count) + 1
            allowed = row.hit_count <= limit
            self._maybe_prune_db(db, now_epoch)
            db.commit()
            return allowed
        except HTTPException:
            db.rollback()
            raise
        except Exception as exc:
            db.rollback()
            raise HTTPException(status_code=503, detail="Rate limiting service unavailable") from exc
        finally:
            db.close()

    def record_failed_login(self, key: str, lockout_seconds: int = 300, threshold: int = 5) -> None:
        if not self.use_database:
            now = time.monotonic()
            with self._lock:
                count, locked_until = _failed_logins.get(key, (0, 0.0))
                if locked_until > now:
                    raise HTTPException(status_code=429, detail="Account temporarily locked")
                count += 1
                _failed_logins[key] = (count, now + lockout_seconds if count >= threshold else 0.0)
                if count >= threshold:
                    raise HTTPException(status_code=429, detail="Account temporarily locked")
            return

        from sqlalchemy.exc import IntegrityError
        from app.models.models import LoginLockout

        now_epoch = int(time.time())
        db = self._get_session()
        try:
            is_sqlite = db.bind is not None and db.bind.dialect.name == "sqlite"
            q = db.query(LoginLockout).filter(LoginLockout.lock_key == key)
            if not is_sqlite:
                q = q.with_for_update()
            row = q.first()
            if row is None:
                row = LoginLockout(
                    lock_key=key,
                    failure_count=1,
                    window_expires_at=now_epoch + int(lockout_seconds),
                    locked_until=0,
                )
                db.add(row)
                try:
                    db.commit()
                except IntegrityError:
                    db.rollback()
                    row = db.query(LoginLockout).filter(LoginLockout.lock_key == key).first()
                    if row is None:
                        return
                else:
                    if row.failure_count >= threshold:
                        row.locked_until = now_epoch + int(lockout_seconds)
                        db.commit()
                        raise HTTPException(status_code=429, detail="Account temporarily locked")
                    return

            if row.locked_until > now_epoch:
                raise HTTPException(status_code=429, detail="Account temporarily locked")

            if row.window_expires_at <= now_epoch:
                row.failure_count = 1
            else:
                row.failure_count = int(row.failure_count) + 1
            row.window_expires_at = now_epoch + int(lockout_seconds)

            locked_now = False
            if row.failure_count >= threshold:
                backoff = int(lockout_seconds) * min(8, 2 ** max(0, row.failure_count - threshold))
                row.locked_until = now_epoch + backoff
                locked_now = True
            db.commit()
            if locked_now:
                raise HTTPException(status_code=429, detail="Account temporarily locked")
        except HTTPException:
            raise
        except Exception as exc:
            db.rollback()
            raise HTTPException(status_code=503, detail="Rate limiting service unavailable") from exc
        finally:
            db.close()

    def ensure_login_allowed(self, key: str) -> None:
        if not self.use_database:
            with self._lock:
                value = _failed_logins.get(key)
                if value and value[1] > time.monotonic():
                    raise HTTPException(status_code=429, detail="Account temporarily locked")
            return

        from app.models.models import LoginLockout

        now_epoch = int(time.time())
        db = self._get_session()
        try:
            row = db.query(LoginLockout).filter(LoginLockout.lock_key == key).first()
            if row is not None and row.locked_until > now_epoch:
                raise HTTPException(status_code=429, detail="Account temporarily locked")
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=503, detail="Rate limiting service unavailable") from exc
        finally:
            db.close()

    def clear_failed_logins(self, key: str) -> None:
        if not self.use_database:
            with self._lock:
                _failed_logins.pop(key, None)
            return

        from app.models.models import LoginLockout

        db = self._get_session()
        try:
            db.query(LoginLockout).filter(LoginLockout.lock_key == key).delete(synchronize_session=False)
            db.commit()
        except Exception as exc:
            db.rollback()
            raise HTTPException(status_code=503, detail="Rate limiting service unavailable") from exc
        finally:
            db.close()


limiter = RateLimiter()

_failed_logins: dict[str, tuple[int, float]] = {}


def record_failed_login(key: str, lockout_seconds: int = 300, threshold: int = 5) -> None:
    limiter.record_failed_login(key, lockout_seconds=lockout_seconds, threshold=threshold)


def ensure_login_allowed(key: str) -> None:
    limiter.ensure_login_allowed(key)


def clear_failed_logins(key: str) -> None:
    limiter.clear_failed_logins(key)


def client_ip(request: Request, trusted_proxy_ips: tuple[str, ...] = ()) -> str:
    peer = request.client.host if request.client else "unknown"
    # Forwarded headers are attacker-controlled unless the direct peer is a
    # configured reverse proxy.
    if peer in trusted_proxy_ips:
        forwarded = request.headers.get("x-forwarded-for", "").split(",", 1)[0].strip()
        if forwarded:
            return forwarded
    return peer


def enforce_limit(key: str, limit: int, window_seconds: int, detail: str = "Too many requests") -> None:
    if not limiter.allow(key, limit, window_seconds):
        raise HTTPException(status_code=429, detail=detail)
