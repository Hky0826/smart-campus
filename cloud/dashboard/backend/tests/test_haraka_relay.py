"""Unit tests for the self-hosted Haraka SMTP relay notification dispatcher."""

from __future__ import annotations

import smtplib
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[4]
BACKEND_DIR = PROJECT_ROOT / "cloud" / "dashboard" / "backend"
for p in (str(PROJECT_ROOT), str(BACKEND_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from app.services.mapping import notification_service as ns
from app.services.notification_broker import Broker, build_notification


class _FakeSMTP:
    sent: list[dict] = []

    def __init__(self, host, port, timeout=10):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.logged_in = None
        self.started_tls = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def starttls(self):
        self.started_tls = True

    def login(self, user, password):
        self.logged_in = (user, password)

    def sendmail(self, sender, recipients, msg_bytes):
        self.__class__.sent.append(
            {
                "host": self.host,
                "port": self.port,
                "sender": sender,
                "recipients": recipients,
                "raw": msg_bytes.decode("utf-8", errors="replace"),
                "logged_in": self.logged_in,
                "started_tls": self.started_tls,
            }
        )

    def mail(self, sender):
        self._sender = sender
        return 250, b"2.1.0 OK"

    def rcpt(self, to_email):
        self._to = to_email
        return 250, b"2.1.5 OK"

    def data(self, msg_bytes):
        self.__class__.sent.append(
            {
                "host": self.host,
                "port": self.port,
                "sender": self._sender,
                "recipients": [self._to],
                "raw": msg_bytes.decode("utf-8", errors="replace"),
                "logged_in": self.logged_in,
                "started_tls": self.started_tls,
            }
        )
        return 250, b"2.0.0 Queued by Haraka"


def test_broker_publishes_to_haraka_without_auth_or_tls_by_default(monkeypatch):
    _FakeSMTP.sent.clear()
    monkeypatch.setenv("HARAKA_HOST", "haraka")
    monkeypatch.setenv("HARAKA_PORT", "2525")
    monkeypatch.delenv("HARAKA_AUTH_USER", raising=False)
    monkeypatch.delenv("HARAKA_AUTH_PASS", raising=False)
    monkeypatch.delenv("SMTP_USER", raising=False)
    monkeypatch.delenv("SMTP_PASSWORD", raising=False)
    monkeypatch.setattr(smtplib, "SMTP", _FakeSMTP)

    payload = build_notification(
        recipient_user_id=42,
        recipient_email="host@campus.edu",
        title="Appointment Confirmed",
        body="Visitor Alice will arrive at 10:00 AM.",
        event_type="appointment_routing",
        message_id="MSG-HARAKA-001",
    )

    assert Broker().publish(payload.as_dict()) is True
    assert len(_FakeSMTP.sent) == 1
    entry = _FakeSMTP.sent[0]
    assert entry["host"] == "haraka"
    assert entry["port"] == 2525
    assert entry["recipients"] == ["host@campus.edu"]
    assert entry["logged_in"] is None
    assert entry["started_tls"] is False
    assert "X-Smart-Campus-Message-ID: MSG-HARAKA-001" in entry["raw"]
    assert "Appointment Confirmed" in entry["raw"]


def test_mapping_notification_service_uses_haraka_when_configured(monkeypatch):
    _FakeSMTP.sent.clear()
    monkeypatch.delenv("EMAIL_MODE", raising=False)
    monkeypatch.setenv("HARAKA_HOST", "haraka")
    monkeypatch.setenv("HARAKA_PORT", "2525")
    monkeypatch.setenv("HARAKA_AUTH_USER", "relay-user")
    monkeypatch.setenv("HARAKA_AUTH_PASS", "relay-pass")
    monkeypatch.setattr(smtplib, "SMTP", _FakeSMTP)

    assert ns._default_email_mode() == "haraka"
    res = ns._send_email_smtp(
        to_email="visitor@campus.edu",
        subject="Your Route Guide",
        html_content="<p>Head to Room B204</p>",
        message_id="MSG-VISITOR-99",
    )
    assert res["success"] is True
    assert len(_FakeSMTP.sent) == 1
    entry = _FakeSMTP.sent[0]
    assert entry["host"] == "haraka"
    assert entry["port"] == 2525
    assert entry["logged_in"] == ("relay-user", "relay-pass")
    assert "X-Smart-Campus-Message-ID: MSG-VISITOR-99" in entry["raw"]
