"""Cloud-side wrapper for issuing signed, offline-verifiable QR access passes."""

from __future__ import annotations

import base64
import io
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional

from access_control.facial_recognition.src.qr_pass import (
    derive_qr_pass_signing_key,
    issue_qr_access_pass,
)
from app.core.config import settings


def get_qr_pass_signing_key() -> str:
    explicit = os.getenv("QR_PASS_SIGNING_KEY", "").strip()
    if len(explicit) >= 16:
        return explicit
    return derive_qr_pass_signing_key(settings.JWT_SECRET or "development-qr-pass-fallback-key-32")


def render_qr_svg_data_uri(payload: str) -> str:
    try:
        import qrcode
        import qrcode.image.svg

        qr = qrcode.QRCode(
            version=None,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=8,
            border=2,
        )
        qr.add_data(payload)
        qr.make(fit=True)
        img = qr.make_image(image_factory=qrcode.image.svg.SvgPathImage)
        buf = io.BytesIO()
        img.save(buf)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/svg+xml;base64,{b64}"
    except Exception:
        return ""


def create_user_qr_pass(
    *,
    user_id: int,
    display_name: str,
    valid_hours: int = 24,
    valid_from: Optional[datetime] = None,
    valid_until: Optional[datetime] = None,
    allowed_node_ids: Optional[Iterable[int]] = None,
) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    start = valid_from or now
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    end = valid_until or (start + timedelta(hours=max(1, int(valid_hours))))
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)

    token, pass_id = issue_qr_access_pass(
        signing_key=get_qr_pass_signing_key(),
        user_id=user_id,
        display_name=display_name,
        valid_from_epoch=int(start.timestamp()),
        valid_until_epoch=int(end.timestamp()),
        allowed_node_ids=allowed_node_ids,
    )
    return {
        "pass_id": pass_id,
        "user_id": user_id,
        "display_name": display_name,
        "pass_token": token,
        "qr_svg_data_uri": render_qr_svg_data_uri(token),
        "valid_from": start.isoformat(),
        "valid_until": end.isoformat(),
        "allowed_node_ids": sorted({int(n) for n in (allowed_node_ids or ())}),
    }
