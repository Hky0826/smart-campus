"""Unit tests for SecurityAlertManager cooldowns, burst detection, and acknowledgement."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[4]
BACKEND_DIR = REPO_ROOT / "cloud" / "dashboard" / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.security_alerts import SecurityAlertManager  # noqa: E402


def test_spoofing_alert_and_cooldown_deduplication() -> None:
    mgr = SecurityAlertManager()
    logs = [
        SimpleNamespace(auth_status="SPOOFING", confidence_score=0.12),
        SimpleNamespace(auth_status="SPOOFING", confidence_score=0.15),
    ]
    emitted = mgr.process_auth_logs(device_id="gate-01", device_name="Main Gate", logs=logs)
    # Second spoof frame within 15s cooldown is deduplicated
    assert len(emitted) == 1
    assert emitted[0].event_type == "SPOOFING_DETECTED"
    assert emitted[0].severity == "CRITICAL"

    # Acknowledge removes from default unacknowledged list
    acked = mgr.acknowledge(emitted[0].alert_id, actor="sec_admin")
    assert acked is not None and acked["acknowledged"] is True
    assert mgr.list_alerts(include_acknowledged=False) == []
    assert len(mgr.list_alerts(include_acknowledged=True)) == 1


def test_repeated_failed_attempts_burst_triggers_alert() -> None:
    mgr = SecurityAlertManager()
    four_fails = [SimpleNamespace(auth_status="FAILED") for _ in range(4)]
    assert mgr.process_auth_logs(device_id="lab-02", device_name="Lab 2", logs=four_fails) == []

    # 5th failure within 5 minutes triggers REPEATED_ACCESS_DENIED
    fifth_fail = [SimpleNamespace(auth_status="FAILED")]
    emitted = mgr.process_auth_logs(device_id="lab-02", device_name="Lab 2", logs=fifth_fail)
    assert len(emitted) == 1
    assert emitted[0].event_type == "REPEATED_ACCESS_DENIED"
    assert emitted[0].severity == "HIGH"
