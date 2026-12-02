"""Fail-closed local authorization for physical access decisions.

The edge must be able to decide access without asking the cloud.  This module
keeps that decision deliberately small and deterministic so it can also be
tested without camera/model dependencies.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import threading
from typing import Dict, Iterable, Optional


import os

DEFAULT_MAX_POLICY_AGE_SECONDS = 300
# Keep this name for callers that import the default directly.
MAX_POLICY_AGE_SECONDS = DEFAULT_MAX_POLICY_AGE_SECONDS


def configured_max_policy_age_seconds() -> int | None:
    """Return the supported override, or None when it is malformed/unsafe."""
    value = os.getenv("EDGE_ACCESS_MAX_POLICY_AGE_SECONDS")
    if value is None:
        value = os.getenv("EDGE_ACCESS_POLICY_MAX_AGE_SECONDS")
    if value is None:
        return DEFAULT_MAX_POLICY_AGE_SECONDS
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        return None
    return seconds if seconds > 0 else None


@dataclass(frozen=True)
class AccessDecision:
    allowed: bool
    reason: str
    node_id: Optional[int]
    policy_version: Optional[str]


@dataclass(frozen=True)
class PolicyFreshnessLease:
    """In-memory verification lease so idle cloud syncs do not rewrite SQLite."""

    policy_version: str
    synced_at: str
    node_id: Optional[int] = None
    device_id: Optional[str] = None


_FRESHNESS_LOCK = threading.Lock()
_POLICY_FRESHNESS_LEASES: Dict[str, PolicyFreshnessLease] = {}


def _lease_key(db_path: str | Path | None) -> Optional[str]:
    if db_path is None:
        return None
    raw = str(db_path).strip()
    if not raw or raw == ":memory:":
        return None
    try:
        return str(Path(raw).expanduser().resolve())
    except OSError:
        return raw


def record_policy_freshness(
    db_path: str | Path | None,
    *,
    policy_version: str | None,
    synced_at: str | None,
    node_id: int | None = None,
    device_id: str | None = None,
) -> None:
    """Record the latest cloud-verified policy freshness timestamp in RAM."""
    key = _lease_key(db_path)
    if key is None:
        return
    if not policy_version or not synced_at:
        clear_policy_freshness(db_path)
        return
    lease = PolicyFreshnessLease(
        policy_version=str(policy_version),
        synced_at=str(synced_at),
        node_id=int(node_id) if node_id is not None else None,
        device_id=str(device_id) if device_id else None,
    )
    with _FRESHNESS_LOCK:
        _POLICY_FRESHNESS_LEASES[key] = lease


def get_policy_freshness(db_path: str | Path | None) -> Optional[PolicyFreshnessLease]:
    """Return the latest in-memory freshness lease for ``db_path``, if any."""
    key = _lease_key(db_path)
    if key is None:
        return None
    with _FRESHNESS_LOCK:
        return _POLICY_FRESHNESS_LEASES.get(key)


def clear_policy_freshness(db_path: str | Path | None) -> None:
    """Remove any cached in-memory freshness lease for ``db_path``."""
    key = _lease_key(db_path)
    if key is None:
        return
    with _FRESHNESS_LOCK:
        _POLICY_FRESHNESS_LEASES.pop(key, None)


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _parse_hhmm(value: str) -> Optional[tuple[int, int]]:
    parts = str(value or "").strip().split(":")
    if len(parts) != 2:
        return None
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return (hour, minute)
    return None


def is_within_access_schedule(
    now: datetime,
    schedule_config: dict | None,
    user_role_ids: Iterable[int | str] | None = None,
) -> tuple[bool, Optional[str]]:
    """Evaluate per-door time schedule and holiday calendar offline.

    Returns ``(True, None)`` when access is permitted by schedule, or
    ``(False, reason)`` when blocked (``outside_schedule_holiday`` or
    ``outside_access_schedule``).
    """
    if not schedule_config or not schedule_config.get("schedule_enabled"):
        return True, None

    # Exempt roles (e.g. ADMIN / SECURITY) retain 24/7 access even after hours or on holidays.
    exempt_raw = schedule_config.get("schedule_exempt_role_ids") or []
    try:
        exempt_roles = {int(r) for r in exempt_raw}
        user_roles = {int(r) for r in (user_role_ids or ())}
    except (TypeError, ValueError):
        exempt_roles, user_roles = set(), set()
    if exempt_roles and user_roles.intersection(exempt_roles):
        return True, None

    tz_name = str(schedule_config.get("schedule_timezone") or "Asia/Kuala_Lumpur").strip()
    local_now = _utc(now)
    try:
        from zoneinfo import ZoneInfo
        local_now = local_now.astimezone(ZoneInfo(tz_name))
    except Exception:
        pass

    holidays = {str(d).strip() for d in (schedule_config.get("schedule_holidays") or []) if str(d).strip()}
    if local_now.date().isoformat() in holidays:
        return False, "outside_schedule_holiday"

    raw_days = schedule_config.get("schedule_days")
    allowed_days = {int(d) for d in raw_days} if raw_days is not None else {0, 1, 2, 3, 4}
    if local_now.weekday() not in allowed_days:
        return False, "outside_access_schedule"

    start_hm = _parse_hhmm(str(schedule_config.get("schedule_start_time") or "08:00"))
    end_hm = _parse_hhmm(str(schedule_config.get("schedule_end_time") or "18:00"))
    if start_hm is None or end_hm is None:
        return False, "malformed_access_schedule"

    now_minutes = local_now.hour * 60 + local_now.minute
    start_minutes = start_hm[0] * 60 + start_hm[1]
    end_minutes = end_hm[0] * 60 + end_hm[1]

    if start_minutes <= end_minutes:
        in_window = start_minutes <= now_minutes < end_minutes
    else:
        # Overnight window (e.g. 22:00 -> 06:00)
        in_window = now_minutes >= start_minutes or now_minutes < end_minutes

    if not in_window:
        return False, "outside_access_schedule"

    return True, None


def evaluate_access(
    *,
    user_id: int | str | None,
    is_active: bool,
    user_role_ids: Iterable[int | str] | None,
    allowed_role_ids: Iterable[int | str] | None,
    node_id: int | None,
    policy_version: str | None,
    policy_synced_at: datetime | None,
    now: datetime | None = None,
    visitor_start: datetime | None = None,
    visitor_expiry: datetime | None = None,
    max_age_seconds: int | None = None,
    allowed_user_ids: Iterable[int | str] | None = None,
    schedule_config: dict | None = None,
) -> AccessDecision:
    """Evaluate a local policy snapshot and return an auditable decision.

    Missing or malformed policy data is never interpreted as an allow.  A
    visitor window is optional for ordinary users, but if either boundary is
    present both must be valid and the current time must be inside the window.
    """

    if user_id is None or not is_active:
        return AccessDecision(False, "inactive_or_unknown_user", node_id, policy_version)
    if node_id is None or not policy_version or not policy_version.strip():
        return AccessDecision(False, "missing_policy_identity", node_id, policy_version)
    if policy_synced_at is None:
        return AccessDecision(False, "missing_policy_timestamp", node_id, policy_version)
    try:
        current = _utc(now or datetime.now(timezone.utc))
        synced = _utc(policy_synced_at)
        age = (current - synced).total_seconds()
    except (AttributeError, TypeError, ValueError, OverflowError):
        return AccessDecision(False, "malformed_policy_timestamp", node_id, policy_version)
    try:
        max_age_val = configured_max_policy_age_seconds() if max_age_seconds is None else int(max_age_seconds)
    except (TypeError, ValueError, OverflowError):
        max_age_val = None
    if max_age_val is None or max_age_val <= 0:
        return AccessDecision(False, "invalid_policy_age_limit", node_id, policy_version)
    if age < 0 or age > max_age_val:
        return AccessDecision(False, "stale_policy", node_id, policy_version)

    try:
        normalized_user_id = int(user_id)
        user_roles = {int(role) for role in (user_role_ids or ())}
        allowed_roles = {int(role) for role in (allowed_role_ids or ())}
        allowed_users = {int(uid) for uid in (allowed_user_ids or ())}
    except (TypeError, ValueError):
        return AccessDecision(False, "malformed_role_assignment", node_id, policy_version)
    has_direct_user_grant = normalized_user_id in allowed_users
    has_role_grant = bool(user_roles and allowed_roles and user_roles.intersection(allowed_roles))
    if not has_direct_user_grant and not has_role_grant:
        return AccessDecision(False, "no_explicit_node_permission", node_id, policy_version)

    if visitor_start is not None or visitor_expiry is not None:
        if visitor_start is None or visitor_expiry is None:
            return AccessDecision(False, "malformed_visitor_window", node_id, policy_version)
        try:
            start = _utc(visitor_start)
            expiry = _utc(visitor_expiry)
        except (AttributeError, TypeError, ValueError, OverflowError):
            return AccessDecision(False, "malformed_visitor_window", node_id, policy_version)
        if expiry <= start:
            return AccessDecision(False, "malformed_visitor_window", node_id, policy_version)
        if current < start:
            return AccessDecision(False, "visitor_window_not_started", node_id, policy_version)
        if current >= expiry:
            return AccessDecision(False, "visitor_window_expired", node_id, policy_version)

    schedule_ok, schedule_reason = is_within_access_schedule(
        now=current,
        schedule_config=schedule_config,
        user_role_ids=user_roles,
    )
    if not schedule_ok:
        return AccessDecision(False, schedule_reason or "outside_access_schedule", node_id, policy_version)

    return AccessDecision(True, "explicit_node_permission", node_id, policy_version)


class AccessPolicyEvaluator:
    """Compatibility wrapper for callers that prefer an object evaluator."""

    def __init__(self, max_age_seconds: int | None = None):
        self.max_age_seconds = max_age_seconds

    def evaluate(self, **kwargs) -> AccessDecision:
        kwargs.setdefault("max_age_seconds", self.max_age_seconds)
        return evaluate_access(**kwargs)
