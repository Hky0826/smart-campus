"""Signed, offline-verifiable temporary QR Access Pass codec (SCQR1).

Used as a secondary/fallback physical access credential for visitors,
biometric opt-out users, or temporary access without requiring cloud
round-trips at the door.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from typing import Iterable, Optional

QR_PASS_PREFIX = "SCQR1."


def derive_qr_pass_signing_key(master_secret: str) -> str:
    """Derive a dedicated QR pass signing key so JWT_SECRET is never shared with edge devices."""
    digest = hmac.new(
        master_secret.encode("utf-8"),
        b"smart-campus-qr-access-pass-v1",
        hashlib.sha256,
    ).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64url_decode(text: str) -> bytes:
    pad = "=" * ((4 - len(text) % 4) % 4)
    return base64.urlsafe_b64decode((text + pad).encode("ascii"))


@dataclass(frozen=True)
class QrPassVerificationResult:
    valid: bool
    reason: str
    user_id: Optional[int] = None
    display_name: str = ""
    pass_id: str = ""
    expires_at: Optional[int] = None
    allowed_node_ids: tuple[int, ...] = ()


def issue_qr_access_pass(
    *,
    signing_key: str,
    user_id: int,
    display_name: str,
    valid_from_epoch: int,
    valid_until_epoch: int,
    allowed_node_ids: Optional[Iterable[int]] = None,
    pass_id: Optional[str] = None,
) -> tuple[str, str]:
    """Create a compact HMAC-SHA256 signed QR pass token. Returns ``(token, pass_id)``."""
    if not signing_key or len(signing_key) < 16:
        raise ValueError("QR pass signing key must be at least 16 characters")
    if valid_until_epoch <= valid_from_epoch:
        raise ValueError("valid_until_epoch must be greater than valid_from_epoch")

    jti = pass_id or secrets.token_hex(8)
    nodes = sorted({int(n) for n in (allowed_node_ids or ())})
    payload = {
        "v": 1,
        "uid": int(user_id),
        "name": str(display_name or "")[:80],
        "nbf": int(valid_from_epoch),
        "exp": int(valid_until_epoch),
        "nodes": nodes,
        "jti": jti,
    }
    payload_bytes = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    payload_b64 = _b64url_encode(payload_bytes)
    sig = hmac.new(signing_key.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).digest()
    token = f"{QR_PASS_PREFIX}{payload_b64}.{_b64url_encode(sig)}"
    return token, jti


def verify_qr_access_pass(
    token: str,
    signing_key: str,
    *,
    current_node_id: Optional[int] = None,
    now_epoch: Optional[int] = None,
) -> QrPassVerificationResult:
    """Verify a scanned SCQR1 access pass completely offline."""
    raw = str(token or "").strip()
    if not raw.startswith(QR_PASS_PREFIX):
        return QrPassVerificationResult(False, "invalid_pass_format")
    if not signing_key or len(signing_key) < 16:
        return QrPassVerificationResult(False, "missing_signing_key")

    body = raw[len(QR_PASS_PREFIX):]
    parts = body.split(".")
    if len(parts) != 2:
        return QrPassVerificationResult(False, "malformed_pass_token")

    payload_b64, sig_b64 = parts
    expected_sig = _b64url_encode(
        hmac.new(signing_key.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).digest()
    )
    if not hmac.compare_digest(sig_b64, expected_sig):
        return QrPassVerificationResult(False, "invalid_signature")

    try:
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        if not isinstance(payload, dict) or payload.get("v") != 1:
            return QrPassVerificationResult(False, "unsupported_pass_version")
        user_id = int(payload["uid"])
        nbf = int(payload["nbf"])
        exp = int(payload["exp"])
        nodes = tuple(int(n) for n in (payload.get("nodes") or []))
        display_name = str(payload.get("name") or "")
        pass_id = str(payload.get("jti") or "")
    except Exception:
        return QrPassVerificationResult(False, "malformed_pass_payload")

    now = int(time.time()) if now_epoch is None else int(now_epoch)
    if now < nbf:
        return QrPassVerificationResult(False, "pass_not_yet_valid", user_id=user_id, display_name=display_name, pass_id=pass_id, expires_at=exp, allowed_node_ids=nodes)
    if now >= exp:
        return QrPassVerificationResult(False, "pass_expired", user_id=user_id, display_name=display_name, pass_id=pass_id, expires_at=exp, allowed_node_ids=nodes)

    if nodes and current_node_id is not None and int(current_node_id) not in nodes:
        return QrPassVerificationResult(False, "node_not_authorized", user_id=user_id, display_name=display_name, pass_id=pass_id, expires_at=exp, allowed_node_ids=nodes)

    return QrPassVerificationResult(
        True,
        "valid_qr_pass",
        user_id=user_id,
        display_name=display_name,
        pass_id=pass_id,
        expires_at=exp,
        allowed_node_ids=nodes,
    )
