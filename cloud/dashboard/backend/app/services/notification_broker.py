from __future__ import annotations

import html
import logging
import os
import smtplib
from dataclasses import dataclass
from datetime import datetime, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from uuid import uuid4

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class NotificationPayload:
    message_id: str
    recipient_user_id: int
    event_type: str
    title: str
    body: str
    appointment_id: int | None = None
    correlation_id: str | None = None
    email_delivery_mode: str | None = None
    route_context: dict | None = None
    recipient_email: str | None = None
    created_at: str = ""

    def as_dict(self) -> dict:
        return self.__dict__.copy()


def build_notification(
    *,
    recipient_user_id: int,
    title: str,
    body: str,
    event_type: str = "appointment_routing",
    appointment_id: int | None = None,
    correlation_id: str | None = None,
    message_id: str | None = None,
    email_delivery_mode: str | None = None,
    route_context: dict | None = None,
    recipient_email: str | None = None,
) -> NotificationPayload:
    if recipient_user_id is None:
        raise ValueError("recipient_user_id is required")
    return NotificationPayload(
        message_id=message_id or f"MSG-{uuid4().hex}",
        recipient_user_id=int(recipient_user_id),
        event_type=event_type,
        title=title,
        body=body,
        appointment_id=appointment_id,
        correlation_id=correlation_id,
        email_delivery_mode=email_delivery_mode,
        route_context=route_context,
        recipient_email=recipient_email,
        created_at=datetime.now(timezone.utc).isoformat(),
    )


def _resolve_recipient_email(payload: dict) -> str | None:
    direct = (payload.get("recipient_email") or "").strip()
    if direct:
        return direct
    recipient_user_id = payload.get("recipient_user_id")
    if recipient_user_id is None:
        return None
    try:
        from app.core.database import SessionLocal
        from app.models.models import User

        db = SessionLocal()
        try:
            user = db.query(User).filter(User.user_id == int(recipient_user_id)).first()
            if user and user.email and user.email.strip():
                return user.email.strip()
        finally:
            db.close()
    except Exception as exc:
        logger.warning("Unable to resolve recipient email for user_id=%s: %s", recipient_user_id, type(exc).__name__)
    return None


def _haraka_connection_config() -> tuple[str, int, str, str, bool, bool]:
    host = (os.getenv("HARAKA_HOST") or os.getenv("SMTP_HOST") or "127.0.0.1").strip()
    port_raw = os.getenv("HARAKA_PORT") or os.getenv("SMTP_PORT") or "2525"
    port = int(port_raw)
    user = (os.getenv("HARAKA_AUTH_USER") or os.getenv("SMTP_USER") or "").strip()
    password = (os.getenv("HARAKA_AUTH_PASS") or os.getenv("SMTP_PASSWORD") or "").strip()
    use_ssl = os.getenv("SMTP_SECURE", "").lower() == "true" or port == 465
    use_starttls = os.getenv("HARAKA_STARTTLS", os.getenv("SMTP_STARTTLS", "false")).lower() == "true"
    return host, port, user, password, use_ssl, use_starttls


class Broker:
    """Haraka SMTP relay dispatcher for campus notifications.

    Replaces the legacy RabbitMQ/pika publisher by handing off structured emails
    directly to the self-hosted Haraka MTA, which manages durable disk queueing,
    retries, and outbound/upstream SMTP delivery.
    """

    def publish(self, payload: dict) -> bool:
        """Queue a notification email via the self-hosted Haraka SMTP relay."""
        to_email = _resolve_recipient_email(payload)
        if not to_email:
            logger.warning(
                "Haraka relay skipped: no email address for recipient_user_id=%s",
                payload.get("recipient_user_id"),
            )
            return False

        host, port, user, password, use_ssl, use_starttls = _haraka_connection_config()
        sender = (
            os.getenv("SMTP_FROM")
            or os.getenv("HARAKA_FROM")
            or user
            or "noreply@smart-campus.local"
        )
        title = str(payload.get("title") or "Smart Campus Notification")
        body_text = str(payload.get("body") or "")
        message_id = str(payload.get("message_id") or "")
        event_type = str(payload.get("event_type") or "notification")

        msg = MIMEMultipart("alternative")
        msg["From"] = f'"Smart Campus Hub" <{sender}>'
        msg["To"] = to_email
        msg["Subject"] = title
        if message_id:
            msg["X-Smart-Campus-Message-ID"] = message_id
        msg["X-Smart-Campus-Event-Type"] = event_type

        msg.attach(MIMEText(body_text, "plain", "utf-8"))
        escaped_title = html.escape(title)
        escaped_body = html.escape(body_text).replace("\n", "<br/>")
        html_doc = (
            '<div style="font-family:Inter,Arial,sans-serif;max-width:600px;margin:0 auto;'
            'border:1px solid #e2e8f0;border-radius:10px;overflow:hidden;">'
            '<div style="background:#0f172a;color:#f8fafc;padding:16px 20px;">'
            f'<h2 style="margin:0;font-size:16px;">{escaped_title}</h2>'
            "</div>"
            '<div style="padding:20px;color:#1e293b;font-size:14px;line-height:1.6;">'
            f"<p style=\"margin:0;\">{escaped_body}</p>"
            "</div>"
            "</div>"
        )
        msg.attach(MIMEText(html_doc, "html", "utf-8"))

        try:
            if use_ssl:
                server: smtplib.SMTP = smtplib.SMTP_SSL(host, port, timeout=10)
            else:
                server = smtplib.SMTP(host, port, timeout=10)
                if use_starttls:
                    server.starttls()
            with server:
                if user and password:
                    server.login(user, password)
                server.sendmail(sender, [to_email], msg.as_bytes())
            return True
        except Exception as exc:
            logger.warning("Haraka SMTP relay publish failed (%s:%s): %s", host, port, type(exc).__name__)
            return False
