"""Real-time security alerting service with Webhook & Telegram dispatch.

Monitors critical physical security events:
  - ``SPOOFING_DETECTED`` (CRITICAL): anti-spoofing (PAD) attack at a door
  - ``REPEATED_ACCESS_DENIED`` (HIGH): >= 5 failed attempts at one door within 5 min
  - ``EMERGENCY_OVERRIDE`` (CRITICAL): Lockdown or Evacuation Unlock activated
  - ``DEVICE_OFFLINE`` (HIGH): active paired device missed heartbeats > threshold

External delivery (optional, configured via environment variables):
  - ``SECURITY_ALERT_WEBHOOK_URL``: JSON POST (Slack/Discord/Teams/SOC webhook)
  - ``SECURITY_ALERT_TELEGRAM_BOT_TOKEN`` + ``SECURITY_ALERT_TELEGRAM_CHAT_ID``
"""

from __future__ import annotations

import logging
import os
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional

import requests

logger = logging.getLogger("smart-campus.security-alerts")

_DEFAULT_COOLDOWNS_SEC: dict[str, float] = {
    "SPOOFING_DETECTED": 15.0,
    "REPEATED_ACCESS_DENIED": 60.0,
    "EMERGENCY_OVERRIDE": 0.0,
    "DEVICE_OFFLINE": 300.0,
    "WATCHLIST_SIGHTING": 60.0,
    "DOOR_FORCED_OPEN": 15.0,
    "DOOR_HELD_OPEN": 60.0,
    "ENCLOSURE_TAMPER": 30.0,
}

_BURST_WINDOW_SEC = 300.0
_BURST_THRESHOLD = 5


@dataclass
class SecurityAlert:
    alert_id: str
    event_type: str
    severity: str  # CRITICAL | HIGH | MEDIUM | INFO
    title: str
    message: str
    device_id: Optional[str] = None
    device_name: Optional[str] = None
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    acknowledged: bool = False
    acknowledged_by: Optional[str] = None
    acknowledged_at: Optional[str] = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "alert_id": self.alert_id,
            "event_type": self.event_type,
            "severity": self.severity,
            "title": self.title,
            "message": self.message,
            "device_id": self.device_id,
            "device_name": self.device_name,
            "created_at": self.created_at,
            "acknowledged": self.acknowledged,
            "acknowledged_by": self.acknowledged_by,
            "acknowledged_at": self.acknowledged_at,
            "metadata": self.metadata,
        }


class SecurityAlertManager:
    """Thread-safe in-memory security alert store with async external dispatch."""

    def __init__(self, max_alerts: int = 200) -> None:
        self._lock = threading.Lock()
        self._alerts: deque[SecurityAlert] = deque(maxlen=max_alerts)
        self._cooldowns: dict[tuple[str, str], float] = {}
        self._failure_windows: dict[str, deque[float]] = {}

    def reset(self) -> None:
        """Clear alert state (intended for unit tests)."""
        with self._lock:
            self._alerts.clear()
            self._cooldowns.clear()
            self._failure_windows.clear()

    def emit(
        self,
        *,
        event_type: str,
        severity: str,
        title: str,
        message: str,
        device_id: Optional[str] = None,
        device_name: Optional[str] = None,
        metadata: Optional[dict[str, Any]] = None,
        cooldown_seconds: Optional[float] = None,
        dispatch_external: bool = True,
    ) -> Optional[SecurityAlert]:
        """Record a security alert (deduplicated by cooldown) and dispatch asynchronously."""
        event_key = (event_type, str(device_id or "campus"))
        cd = _DEFAULT_COOLDOWNS_SEC.get(event_type, 30.0) if cooldown_seconds is None else float(cooldown_seconds)
        now_mono = time.monotonic()

        with self._lock:
            last_sent = self._cooldowns.get(event_key)
            if cd > 0 and last_sent is not None and (now_mono - last_sent) < cd:
                return None
            self._cooldowns[event_key] = now_mono

            alert = SecurityAlert(
                alert_id=uuid.uuid4().hex[:12],
                event_type=event_type,
                severity=severity.upper(),
                title=title,
                message=message,
                device_id=device_id,
                device_name=device_name,
                metadata=dict(metadata or {}),
            )
            self._alerts.appendleft(alert)

        logger.warning(
            "SECURITY ALERT [%s] %s (%s): %s",
            alert.severity,
            alert.event_type,
            alert.device_id or "campus",
            alert.message,
        )

        if dispatch_external:
            self._dispatch_async(alert)
        return alert

    def process_auth_logs(
        self,
        *,
        device_id: str,
        device_name: str,
        logs: Iterable[Any],
    ) -> list[SecurityAlert]:
        """Inspect newly ingested auth logs for spoofing attacks and repeated-denial bursts."""
        emitted: list[SecurityAlert] = []
        now_mono = time.monotonic()

        for log in logs:
            status = str(getattr(log, "auth_status", "") or "").upper()
            if status == "SPOOFING":
                alert = self.emit(
                    event_type="SPOOFING_DETECTED",
                    severity="CRITICAL",
                    title=f"Spoofing Attack Detected at {device_name}",
                    message=f"Anti-spoofing (PAD) rejected a presentation attack at {device_name} ({device_id}).",
                    device_id=device_id,
                    device_name=device_name,
                    metadata={"confidence": getattr(log, "confidence_score", None)},
                )
                if alert is not None:
                    emitted.append(alert)
            elif status == "FAILED":
                should_alert = False
                fail_count = 0
                with self._lock:
                    dq = self._failure_windows.setdefault(device_id, deque())
                    dq.append(now_mono)
                    cutoff = now_mono - _BURST_WINDOW_SEC
                    while dq and dq[0] < cutoff:
                        dq.popleft()
                    fail_count = len(dq)
                    if fail_count >= _BURST_THRESHOLD:
                        should_alert = True

                if should_alert:
                    alert = self.emit(
                        event_type="REPEATED_ACCESS_DENIED",
                        severity="HIGH",
                        title=f"Repeated Access Denials at {device_name}",
                        message=f"{fail_count} failed access attempts within 5 minutes at {device_name} ({device_id}).",
                        device_id=device_id,
                        device_name=device_name,
                        metadata={"failed_count_5m": fail_count},
                    )
                    if alert is not None:
                        emitted.append(alert)

        return emitted

    def process_surveillance_logs(
        self,
        db: Any,
        *,
        device_id: str,
        device_name: str,
        logs: Iterable[Any],
    ) -> list[SecurityAlert]:
        """Emit CRITICAL WATCHLIST_SIGHTING alerts if surveillance spots an inactive or watchlisted user."""
        from app.models.models import User

        raw_watchlist = os.getenv("SECURITY_WATCHLIST_USER_IDS", "")
        watchlist_ids: set[int] = set()
        for part in raw_watchlist.split(","):
            part = part.strip()
            if part.isdigit():
                watchlist_ids.add(int(part))

        recognized_user_ids = {
            int(getattr(log, "user_id"))
            for log in logs
            if str(getattr(log, "recognition_status", "") or "").upper() == "RECOGNIZED"
            and getattr(log, "user_id", None) is not None
        }
        if not recognized_user_ids:
            return []

        users = db.query(User).filter(User.user_id.in_(recognized_user_ids)).all()
        emitted: list[SecurityAlert] = []
        for u in users:
            is_watchlisted = u.user_id in watchlist_ids
            is_inactive = not bool(u.is_active)
            if not (is_watchlisted or is_inactive):
                continue
            reason = "watchlisted user" if is_watchlisted else "deactivated/suspended account"
            alert = self.emit(
                event_type="WATCHLIST_SIGHTING",
                severity="CRITICAL",
                title=f"Watchlist Sighting at {device_name}: {u.full_name}",
                message=f"Surveillance camera {device_name} ({device_id}) recognized {u.full_name} (#{u.user_id}, {reason}).",
                device_id=f"{device_id}:user:{u.user_id}",
                device_name=device_name,
                metadata={"user_id": u.user_id, "reason": reason},
            )
            if alert is not None:
                emitted.append(alert)
        return emitted

    def check_offline_devices(self, db: Any, offline_threshold_seconds: int = 180) -> list[SecurityAlert]:
        """Emit DEVICE_OFFLINE alerts for active paired devices whose heartbeat is stale."""
        from app.models.models import Device

        emitted: list[SecurityAlert] = []
        cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=offline_threshold_seconds)
        stale_devices = (
            db.query(Device)
            .filter(
                Device.is_active == True,  # noqa: E712
                Device.last_heartbeat.isnot(None),
                Device.last_heartbeat < cutoff,
            )
            .all()
        )
        for dev in stale_devices:
            alert = self.emit(
                event_type="DEVICE_OFFLINE",
                severity="HIGH",
                title=f"Device Offline: {dev.device_name}",
                message=f"{dev.device_name} ({dev.device_id}) has not sent a heartbeat since {dev.last_heartbeat.isoformat()} UTC.",
                device_id=dev.device_id,
                device_name=dev.device_name,
                metadata={"last_heartbeat": dev.last_heartbeat.isoformat()},
            )
            if alert is not None:
                emitted.append(alert)
        return emitted

    def list_alerts(self, *, include_acknowledged: bool = False, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            items = [
                a.to_dict()
                for a in self._alerts
                if include_acknowledged or not a.acknowledged
            ]
        return items[:limit]

    def acknowledge(self, alert_id: str, actor: str = "admin") -> Optional[dict[str, Any]]:
        with self._lock:
            for alert in self._alerts:
                if alert.alert_id == alert_id:
                    alert.acknowledged = True
                    alert.acknowledged_by = actor
                    alert.acknowledged_at = datetime.now(timezone.utc).isoformat()
                    return alert.to_dict()
        return None

    def _dispatch_async(self, alert: SecurityAlert) -> None:
        webhook_url = os.getenv("SECURITY_ALERT_WEBHOOK_URL", "").strip()
        tg_token = os.getenv("SECURITY_ALERT_TELEGRAM_BOT_TOKEN", "").strip()
        tg_chat_id = os.getenv("SECURITY_ALERT_TELEGRAM_CHAT_ID", "").strip()
        if not webhook_url and not (tg_token and tg_chat_id):
            return

        def _worker() -> None:
            if webhook_url:
                try:
                    payload = {
                        "text": f"[{alert.severity}] {alert.title}: {alert.message}",
                        "alert": alert.to_dict(),
                    }
                    requests.post(webhook_url, json=payload, timeout=5.0)
                except Exception as exc:
                    logger.warning("Security webhook delivery failed: %s", type(exc).__name__)

            if tg_token and tg_chat_id:
                try:
                    tg_url = f"https://api.telegram.org/bot{tg_token}/sendMessage"
                    text = f"[{alert.severity}] {alert.title}\n{alert.message}"
                    requests.post(
                        tg_url,
                        json={"chat_id": tg_chat_id, "text": text},
                        timeout=5.0,
                    )
                except Exception as exc:
                    logger.warning("Telegram security alert delivery failed: %s", type(exc).__name__)

        threading.Thread(target=_worker, daemon=True).start()


security_alert_manager = SecurityAlertManager()
