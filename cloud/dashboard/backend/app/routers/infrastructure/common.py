"""Shared imports, helpers, and constants for the Infrastructure router package."""

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status, BackgroundTasks
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy.orm import joinedload, selectinload
from sqlalchemy.exc import IntegrityError
from sqlalchemy import func, or_, exists
from typing import List, Optional
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse
import base64
import csv
import hashlib
import io
import json
import os
import secrets
import threading
import time
import requests

from app.core.database import get_db
from app.core.config import settings
from app.core.audit import record_audit
from app.core.device_auth import (
    generate_device_secret,
    encrypt_device_secret,
    decrypt_device_secret,
    mask_stream_source,
    require_signed_device_request,
    bind_device_id,
)
from app.core.private_storage import safe_existing_path
from app.core.security import verify_super_admin, verify_system_admin, get_current_admin
from app.models.models import (
    Device, DeviceRBAC, NodeRBAC, EdgeRBAC, JWTSession, AuthenticationLog, SurveillanceLog,
    Node, Role, Edge, User, UserRole, Admin, Floorplan, Building, Course, UploadedDocument,
    UserFaceEmbedding, AdministratorAuditEvent, Visitor,
    AccessGroup, AccessGroupRole, AccessGroupUser, NodeAccessGroup, DeviceAccessGroup,
    NodeUserAccess, DeviceUserAccess,
)
from app.schemas import schemas
from app.services.rbac_resolver import (
    _load_group_memberships_detailed,
    build_rule_summaries,
    parse_membership_rules,
    resolve_all_device_policies,
    resolve_all_node_policies,
)

from app.core.time_utils import parse_campus_date_range
from app.services.edge_sync import (
    is_device_ws_connected,
    push_access_config_to_edge,
    push_device_command_to_edge,
    push_door_mode_to_edge,
    push_hub_cameras_update,
    push_remote_unlock_to_edge,
    push_rotate_secret_to_edge,
    push_sync_to_all_edges,
)

def _user_full_name_expressions(db: Session):
    bind = db.get_bind()
    is_sqlite = bool(bind is not None and bind.dialect.name == "sqlite")
    if is_sqlite:
        full_name_expr = func.coalesce(User.given_name, "").op("||")(" ").op("||")(func.coalesce(User.family_name, ""))
        rev_name_expr = func.coalesce(User.family_name, "").op("||")(" ").op("||")(func.coalesce(User.given_name, ""))
    else:
        full_name_expr = func.concat(func.coalesce(User.given_name, ""), " ", func.coalesce(User.family_name, ""))
        rev_name_expr = func.concat(func.coalesce(User.family_name, ""), " ", func.coalesce(User.given_name, ""))
    return full_name_expr, rev_name_expr


PAIRING_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
PAIRING_CODE_TTL_MINUTES = 15
_CLAIM_RATE_LIMIT_WINDOW_SEC = 60
_CLAIM_RATE_LIMIT_MAX_ATTEMPTS = 12


def _normalize_pairing_code(raw: str) -> str:
    cleaned = "".join(ch for ch in (raw or "").upper().strip() if ch.isalnum())
    return cleaned


def _generate_pairing_code() -> str:
    chars = "".join(secrets.choice(PAIRING_CODE_ALPHABET) for _ in range(8))
    return f"{chars[:4]}-{chars[4:]}"


def _hash_pairing_code(code: str) -> str:
    return hashlib.sha256(_normalize_pairing_code(code).encode("utf-8")).hexdigest()


def _public_cloud_url(request: Optional[Request]) -> str:
    configured = (os.getenv("PUBLIC_CLOUD_URL") or "").strip().rstrip("/")
    if configured:
        return configured
    if request is None:
        return ""
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "https").split(",")[0].strip()
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc).split(",")[0].strip()
    if host:
        return f"{proto}://{host}".rstrip("/")
    return str(request.base_url).rstrip("/")


def _render_qr_svg_data_uri(payload_str: str) -> Optional[str]:
    """Encode payload_str as a crisp QR SVG data URI using OpenCV's built-in QRCodeEncoder."""
    try:
        import cv2
        encoder = cv2.QRCodeEncoder_create()
        matrix = encoder.encode(payload_str)
        if matrix is None or matrix.size == 0:
            return None
        rows, cols = matrix.shape[:2]
        quiet = 4
        total_w = cols + quiet * 2
        total_h = rows + quiet * 2
        rects = []
        for r in range(rows):
            for c in range(cols):
                if int(matrix[r, c]) == 0:
                    rects.append(f'<rect x="{c + quiet}" y="{r + quiet}" width="1" height="1"/>')
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total_w} {total_h}" shape-rendering="crispEdges">'
            f'<rect width="{total_w}" height="{total_h}" fill="#ffffff"/>'
            f'<g fill="#0f172a">{"".join(rects)}</g>'
            f"</svg>"
        )
        encoded = base64.b64encode(svg.encode("utf-8")).decode("ascii")
        return f"data:image/svg+xml;base64,{encoded}"
    except Exception:
        return None


def _check_claim_rate_limit(client_key: str) -> None:
    from app.core.rate_limit import enforce_limit

    enforce_limit(
        f"device-claim:{client_key}",
        _CLAIM_RATE_LIMIT_MAX_ATTEMPTS,
        _CLAIM_RATE_LIMIT_WINDOW_SEC,
    )


def _serialize_device_response(d: Device) -> schemas.DeviceResponse:
    resp = schemas.DeviceResponse.model_validate(d)
    resp.allowed_role_ids = [r.role_id for r in d.device_rbac]
    resp.ws_connected = bool(is_device_ws_connected(d.device_id)) if callable(is_device_ws_connected) else False
    resp.parent_device_id = getattr(d, "parent_device_id", None)
    parent = getattr(d, "parent_device", None)
    resp.parent_device_name = parent.device_name if parent is not None else None
    raw_cipher = getattr(d, "stream_source_ciphertext", None)
    resp.has_stream_source = bool(raw_cipher)
    if raw_cipher:
        try:
            resp.stream_source_masked = mask_stream_source(decrypt_device_secret(raw_cipher))
        except Exception:
            resp.stream_source_masked = "***"
    else:
        resp.stream_source_masked = None
    managed = getattr(d, "managed_cameras", None) or []
    resp.managed_camera_count = sum(1 for c in managed if getattr(c, "is_active", True))
    if d.telemetry_json:
        try:
            resp.telemetry = json.loads(d.telemetry_json)
        except Exception:
            resp.telemetry = None
    return resp


def _notify_hub_cameras_changed(db: Session, hub_device_id: Optional[str]) -> None:
    """Push the refreshed managed-cameras list to an online Surveillance Hub over WebSocket."""
    if not hub_device_id or not callable(push_hub_cameras_update):
        return
    children = (
        db.query(Device)
        .filter(
            Device.parent_device_id == hub_device_id,
            Device.device_type == "SURVEILLANCE_CAM",
        )
        .order_by(Device.device_name.asc())
        .all()
    )
    payload_list = []
    for child in children:
        decrypted_src = None
        if child.stream_source_ciphertext:
            try:
                decrypted_src = decrypt_device_secret(child.stream_source_ciphertext)
            except Exception:
                decrypted_src = None
        payload_list.append(
            {
                "device_id": child.device_id,
                "device_name": child.device_name,
                "node_id": child.node_id,
                "stream_source": decrypted_src,
                "is_active": bool(child.is_active),
            }
        )
    try:
        push_hub_cameras_update(hub_device_id, payload_list)
    except Exception:
        pass


def _attach_pairing_bundle(resp: schemas.DeviceResponse, pairing_code: str, expires_at: datetime, request: Optional[Request]) -> None:
    cloud_url = _public_cloud_url(request)
    qr_payload = json.dumps({"cloud_url": cloud_url, "code": pairing_code}, separators=(",", ":"))
    resp.pairing_code = pairing_code
    resp.pairing_expires_at = expires_at
    resp.pairing_qr_payload = qr_payload
    resp.pairing_qr_svg_data_uri = _render_qr_svg_data_uri(qr_payload)

def _device_base_url(ip_address: str) -> str:
    target = (ip_address or "").strip()
    if not target:
        raise HTTPException(status_code=400, detail="Device has no IP address configured")
    if "://" not in target:
        target = f"https://{target}"

    parsed = urlparse(target)
    if not parsed.hostname:
        raise HTTPException(status_code=400, detail="Device IP address is invalid")

    host = parsed.hostname
    if parsed.scheme != "https":
        loopback = host in {"127.0.0.1", "localhost", "::1"}
        allow = settings.APP_ENV != "production" and os.getenv("ALLOW_INSECURE_LOOPBACK", "false").lower() == "true"
        if not (loopback and allow):
            raise HTTPException(status_code=400, detail="Device control URLs must use HTTPS")
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = parsed.port or 8001
    return f"{parsed.scheme}://{host}:{port}"

def _probe_device(base_url: str) -> dict:
    probes = [
        ("GET", f"{base_url}/health"),
        ("POST", f"{base_url}/api/edge/trigger-sync"),
    ]
    last_error = "No response from device"
    for method, url in probes:
        try:
            if method == "GET":
                response = requests.get(url, timeout=3.0)
            else:
                response = requests.post(url, timeout=3.0)
            if 200 <= response.status_code < 300:
                return {"ok": True, "url": url, "status_code": response.status_code}
            last_error = f"{url} returned HTTP {response.status_code}"
        except requests.RequestException as exc:
            last_error = str(exc)
    return {"ok": False, "error": last_error}


__all__ = [name for name in list(globals()) if not name.startswith("__")]
