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
from app.core.device_auth import generate_device_secret, encrypt_device_secret, require_signed_device_request, bind_device_id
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

try:
    import sys as _sys, os as _os
    _cloud_root = _os.path.abspath(_os.path.join(_os.path.dirname(__file__), "..", "..", "..", ".."))
    if _cloud_root not in _sys.path:
        _sys.path.insert(0, _cloud_root)
    from sync.cloud_to_edge.cloud_sync_service import (
        push_sync_to_all_edges,
        is_device_ws_connected,
        push_rotate_secret_to_edge,
        push_access_config_to_edge,
        push_remote_unlock_to_edge,
        push_door_mode_to_edge,
        push_device_command_to_edge,
    )
except Exception:
    try:
        from cloud_sync_service import (
            push_sync_to_all_edges,
            is_device_ws_connected,
            push_rotate_secret_to_edge,
            push_access_config_to_edge,
            push_remote_unlock_to_edge,
            push_door_mode_to_edge,
            push_device_command_to_edge,
        )
    except Exception:
        push_sync_to_all_edges = None
        is_device_ws_connected = None
        push_rotate_secret_to_edge = None
        push_access_config_to_edge = None
        push_remote_unlock_to_edge = None
        push_door_mode_to_edge = None
        push_device_command_to_edge = None

router = APIRouter(prefix="/infra", tags=["Infrastructure & Access Control"])

PAIRING_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
PAIRING_CODE_TTL_MINUTES = 15
_CLAIM_RATE_LIMIT_LOCK = threading.Lock()
_CLAIM_RATE_LIMIT_BUCKETS: dict[str, list[float]] = {}
_CLAIM_RATE_LIMIT_WINDOW_SEC = 60.0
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
    now = time.monotonic()
    with _CLAIM_RATE_LIMIT_LOCK:
        bucket = [ts for ts in _CLAIM_RATE_LIMIT_BUCKETS.get(client_key, []) if now - ts < _CLAIM_RATE_LIMIT_WINDOW_SEC]
        if len(bucket) >= _CLAIM_RATE_LIMIT_MAX_ATTEMPTS:
            raise HTTPException(status_code=429, detail="Too many pairing attempts; please wait a minute and try again.")
        bucket.append(now)
        _CLAIM_RATE_LIMIT_BUCKETS[client_key] = bucket


def _serialize_device_response(d: Device) -> schemas.DeviceResponse:
    resp = schemas.DeviceResponse.model_validate(d)
    resp.allowed_role_ids = [r.role_id for r in d.device_rbac]
    resp.ws_connected = bool(is_device_ws_connected(d.device_id)) if callable(is_device_ws_connected) else False
    if d.telemetry_json:
        try:
            resp.telemetry = json.loads(d.telemetry_json)
        except Exception:
            resp.telemetry = None
    return resp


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

@router.get("/dashboard-stats")
def get_dashboard_stats(db: Session = Depends(get_db), current_admin=Depends(get_current_admin)):
    started = time.perf_counter()
    admin_type = current_admin.admin_type
    now = datetime.utcnow()
    online_cutoff = now - timedelta(minutes=5)
    since_24h = now - timedelta(hours=24)

    stats = {
        "users": 0,
        "active_users": 0,
        "inactive_users": 0,
        "face_enrolled_users": 0,
        "devices": 0,
        "online_devices": 0,
        "offline_devices": 0,
        "documents": 0,
        "courses": 0,
        "active_sessions": 0,
        "auth_attempts_24h": 0,
        "auth_failures_24h": 0,
        "db_latency_ms": 0.0,
    }
    if admin_type != "CONTENT_ADMIN":
        total_users = db.query(func.count(User.user_id)).scalar() or 0
        active_users = db.query(func.count(User.user_id)).filter(User.is_active.is_(True)).scalar() or 0
        face_enrolled_users = db.query(func.count(func.distinct(UserFaceEmbedding.user_id))).scalar() or 0
        total_devices = db.query(func.count(Device.device_id)).scalar() or 0
        online_devices = (
            db.query(func.count(Device.device_id))
            .filter(Device.is_active.is_(True), Device.last_heartbeat.isnot(None), Device.last_heartbeat >= online_cutoff)
            .scalar()
            or 0
        )
        stats["users"] = total_users
        stats["active_users"] = active_users
        stats["inactive_users"] = max(0, total_users - active_users)
        stats["face_enrolled_users"] = face_enrolled_users
        stats["devices"] = total_devices
        stats["online_devices"] = online_devices
        stats["offline_devices"] = max(0, total_devices - online_devices)
        stats["courses"] = db.query(func.count(Course.course_id)).scalar() or 0
        stats["active_sessions"] = (
            db.query(func.count(JWTSession.session_id))
            .filter(JWTSession.is_revoked.is_(False), JWTSession.expires_at > now)
            .scalar()
            or 0
        )
        stats["auth_attempts_24h"] = (
            db.query(func.count(AuthenticationLog.log_id))
            .filter(AuthenticationLog.timestamp >= since_24h)
            .scalar()
            or 0
        )
        stats["auth_failures_24h"] = (
            db.query(func.count(AuthenticationLog.log_id))
            .filter(AuthenticationLog.timestamp >= since_24h, AuthenticationLog.auth_status != "SUCCESS")
            .scalar()
            or 0
        )
    if admin_type != "SYSTEM_ADMIN":
        stats["documents"] = db.query(func.count(UploadedDocument.document_id)).scalar() or 0
    stats["db_latency_ms"] = round((time.perf_counter() - started) * 1000.0, 1)
    return stats

# ==========================================
# DEVICES CRUD (SYSTEM_ADMIN or SUPER_ADMIN)
# ==========================================
def _generate_device_id(db: Session, device_type: schemas.DeviceTypeEnum) -> str:
    prefixes = {
        "ENTRY_GATE": "ENTRY",
        "KIOSK": "KIOSK",
        "CLASSROOM": "CLASS",
        "OFFICE": "OFFICE",
        "SURVEILLANCE_CAM": "SURV",
        "OTHER": "EDGE",
    }
    type_name = getattr(device_type, "value", str(device_type))
    prefix = prefixes.get(type_name, "EDGE")
    for _ in range(20):
        candidate = f"{prefix}-{secrets.token_hex(4).upper()}"
        if not db.query(Device).filter_by(device_id=candidate).first():
            return candidate
    raise HTTPException(status_code=500, detail="Unable to allocate a unique device ID")


@router.get("/devices", response_model=List[schemas.DeviceResponse])
def list_devices(db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    devices = db.query(Device).options(joinedload(Device.device_rbac)).all()
    return [_serialize_device_response(d) for d in devices]


@router.post("/devices/claim", response_model=schemas.DeviceClaimResponse)
def claim_device(
    payload: schemas.DeviceClaimRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    """Unauthenticated one-time pairing-code exchange for edge devices (Access Control & Surveillance)."""
    client_ip = (request.client.host if request.client else "unknown") or "unknown"
    _check_claim_rate_limit(client_ip)

    normalized = _normalize_pairing_code(payload.pairing_code)
    if len(normalized) < 6:
        raise HTTPException(status_code=400, detail="Invalid pairing code format")

    code_hash = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    now = datetime.utcnow()
    device = (
        db.query(Device)
        .filter(
            Device.pairing_code_hash == code_hash,
            Device.is_active.is_(True),
        )
        .first()
    )
    if not device:
        raise HTTPException(status_code=404, detail="Invalid or already used pairing code")
    if device.pairing_expires_at is None or device.pairing_expires_at < now:
        device.pairing_code_hash = None
        db.commit()
        raise HTTPException(status_code=410, detail="Pairing code has expired; generate a new code in the dashboard")

    fresh_secret = generate_device_secret()
    device.device_secret_ciphertext = encrypt_device_secret(fresh_secret)
    device.credential_rotated_at = now
    device.pairing_code_hash = None
    device.pairing_expires_at = None
    device.pairing_claimed_at = now
    device.last_heartbeat = now
    if payload.device_name and payload.device_name.strip() and not device.device_name:
        device.device_name = payload.device_name.strip()
    if payload.embedding_model or payload.app_version:
        telemetry = {}
        if device.telemetry_json:
            try:
                telemetry = json.loads(device.telemetry_json)
            except Exception:
                telemetry = {}
        if payload.embedding_model:
            telemetry["embedding_model"] = payload.embedding_model
        if payload.app_version:
            telemetry["app_version"] = payload.app_version
        telemetry["claimed_at"] = now.replace(tzinfo=timezone.utc).isoformat()
        device.telemetry_json = json.dumps(telemetry)

    db.commit()
    db.refresh(device)
    if push_sync_to_all_edges and background_tasks:
        background_tasks.add_task(push_sync_to_all_edges)

    return schemas.DeviceClaimResponse(
        device_id=device.device_id,
        device_name=device.device_name,
        device_type=getattr(device.device_type, "value", str(device.device_type)),
        node_id=device.node_id,
        device_secret=fresh_secret,
        server_utc_time=datetime.now(timezone.utc).isoformat(),
    )


@router.get("/devices/{device_id}", response_model=schemas.DeviceResponse)
def get_device(device_id: str, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    device = db.query(Device).options(joinedload(Device.device_rbac)).filter_by(device_id=device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    return _serialize_device_response(device)


@router.post("/devices", response_model=schemas.DeviceResponse)
def create_device(
    device_in: schemas.DeviceCreate,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    device_id = device_in.device_id or _generate_device_id(db, device_in.device_type)
    existing = db.query(Device).filter_by(device_id=device_id).first()
    if existing:
        raise HTTPException(status_code=400, detail="Device ID already registered")
        
    # Check node exists
    node = db.query(Node).filter_by(node_id=device_in.node_id).first()
    if not node:
        raise HTTPException(status_code=400, detail="Node ID does not exist")
    provisioned_secret = generate_device_secret()
    pairing_code = _generate_pairing_code()
    now = datetime.utcnow()
    pairing_expires_at = now + timedelta(minutes=PAIRING_CODE_TTL_MINUTES)
    device = Device(
        device_id=device_id,
        device_name=device_in.device_name,
        node_id=device_in.node_id,
        device_type=device_in.device_type,
        ip_address=device_in.ip_address,
        is_active=device_in.is_active,
        installed_at=now,
        device_secret_ciphertext=encrypt_device_secret(provisioned_secret),
        credential_rotated_at=now,
        pairing_code_hash=_hash_pairing_code(pairing_code),
        pairing_expires_at=pairing_expires_at,
        pairing_claimed_at=None,
    )
    db.add(device)
    db.flush()

    if device_in.allowed_role_ids:
        for r_id in device_in.allowed_role_ids:
            role = db.query(Role).filter_by(role_id=r_id).first()
            if role:
                db.add(DeviceRBAC(device_id=device.device_id, role_id=r_id))

    db.commit()
    db.refresh(device)
    resp = _serialize_device_response(device)
    resp.provisioned_secret = provisioned_secret
    _attach_pairing_bundle(resp, pairing_code, pairing_expires_at, request)
    if push_sync_to_all_edges and background_tasks:
        background_tasks.add_task(push_sync_to_all_edges)
    return resp


@router.post("/devices/{device_id}/pairing-code", response_model=schemas.DeviceResponse)
def issue_device_pairing_code(
    device_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    """Generate a fresh 15-minute one-time pairing code & QR payload to pair or re-pair a device."""
    device = db.query(Device).options(joinedload(Device.device_rbac)).filter_by(device_id=device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    pairing_code = _generate_pairing_code()
    expires_at = datetime.utcnow() + timedelta(minutes=PAIRING_CODE_TTL_MINUTES)
    device.pairing_code_hash = _hash_pairing_code(pairing_code)
    device.pairing_expires_at = expires_at
    device.pairing_claimed_at = None
    db.commit()
    db.refresh(device)
    resp = _serialize_device_response(device)
    _attach_pairing_bundle(resp, pairing_code, expires_at, request)
    return resp


@router.get("/devices/{device_id}/access-config", response_model=schemas.AccessControlConfigSchema)
def get_device_access_config(device_id: str, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    """Retrieve the cloud-managed Access Control settings (merged with defaults) for a device."""
    device = db.query(Device).filter_by(device_id=device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    saved = {}
    if getattr(device, "access_config_json", None):
        try:
            saved = json.loads(device.access_config_json)
        except Exception:
            saved = {}
    return schemas.AccessControlConfigSchema(**saved)


@router.put("/devices/{device_id}/access-config")
def update_device_access_config(
    device_id: str,
    config_in: schemas.AccessControlConfigSchema,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    """Save per-device Access Control thresholds/variables and push them live to the edge device."""
    device = db.query(Device).filter_by(device_id=device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    config_dict = config_in.model_dump()
    device.access_config_json = json.dumps(config_dict, separators=(",", ":"))
    db.commit()
    pushed_over_ws = (
        bool(push_access_config_to_edge(device.device_id, config_dict))
        if callable(push_access_config_to_edge)
        else False
    )
    if push_sync_to_all_edges and background_tasks and not pushed_over_ws:
        background_tasks.add_task(push_sync_to_all_edges)
    return {
        "device_id": device.device_id,
        "access_config": config_dict,
        "pushed_over_ws": pushed_over_ws,
    }


def _record_door_audit(
    db: Session,
    *,
    current_admin,
    request: Request,
    action: str,
    target_type: str,
    target_id: str,
    result: str,
    details: dict,
) -> None:
    try:
        actor_user_id = getattr(current_admin, "user_id", None)
        if actor_user_id is None and isinstance(current_admin, dict):
            actor_user_id = current_admin.get("user_id")
        record_audit(
            db,
            actor_user_id=actor_user_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            result=result,
            correlation_id=getattr(getattr(request, "state", None), "correlation_id", None),
            source_ip=request.client.host if request and request.client else None,
            details=details,
        )
        db.commit()
    except Exception:
        db.rollback()


@router.post("/devices/{device_id}/remote-unlock")
def remote_unlock_device(
    device_id: str,
    payload: schemas.RemoteUnlockRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    """Send a live momentary remote unlock command to an online edge door controller."""
    device = db.query(Device).filter_by(device_id=device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    actor = getattr(current_admin, "username", None) or getattr(current_admin, "email", None) or "admin"
    pushed = (
        bool(
            push_remote_unlock_to_edge(
                device.device_id,
                duration_seconds=payload.duration_seconds,
                force=payload.force,
                reason=payload.reason,
                actor=str(actor),
            )
        )
        if callable(push_remote_unlock_to_edge)
        else False
    )
    _record_door_audit(
        db,
        current_admin=current_admin,
        request=request,
        action="device.remote_unlock",
        target_type="device",
        target_id=device.device_id,
        result="success" if pushed else "offline",
        details={
            "duration_seconds": payload.duration_seconds,
            "force": payload.force,
            "reason": payload.reason,
            "pushed_over_ws": pushed,
        },
    )
    if not pushed:
        raise HTTPException(
            status_code=503,
            detail="Device is not currently connected over WebSocket; remote unlock could not be delivered.",
        )
    return {
        "device_id": device.device_id,
        "unlocked": True,
        "duration_seconds": payload.duration_seconds,
        "pushed_over_ws": True,
    }


@router.put("/devices/{device_id}/door-mode")
def update_device_door_mode(
    device_id: str,
    payload: schemas.DoorModeUpdateRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    """Set and persist a door's operational mode (NORMAL, HOLD_OPEN, LOCKDOWN, EVACUATION_UNLOCK)."""
    device = db.query(Device).filter_by(device_id=device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    saved = {}
    if getattr(device, "access_config_json", None):
        try:
            saved = json.loads(device.access_config_json)
        except Exception:
            saved = {}
    saved["door_mode"] = payload.mode
    merged = schemas.AccessControlConfigSchema(**saved).model_dump()
    device.access_config_json = json.dumps(merged, separators=(",", ":"))
    db.commit()

    actor = getattr(current_admin, "username", None) or getattr(current_admin, "email", None) or "admin"
    pushed = (
        bool(
            push_door_mode_to_edge(
                device.device_id,
                payload.mode,
                reason=payload.reason,
                actor=str(actor),
            )
        )
        if callable(push_door_mode_to_edge)
        else False
    )
    if push_sync_to_all_edges and background_tasks and not pushed:
        background_tasks.add_task(push_sync_to_all_edges)

    _record_door_audit(
        db,
        current_admin=current_admin,
        request=request,
        action=f"device.door_mode.{payload.mode.lower()}",
        target_type="device",
        target_id=device.device_id,
        result="success" if pushed else "queued",
        details={"mode": payload.mode, "reason": payload.reason, "pushed_over_ws": pushed},
    )
    if payload.mode in {"LOCKDOWN", "EVACUATION_UNLOCK"}:
        from app.services.security_alerts import security_alert_manager
        security_alert_manager.emit(
            event_type="EMERGENCY_OVERRIDE",
            severity="CRITICAL",
            title=f"Door {payload.mode.replace('_', ' ').title()}: {device.device_name}",
            message=f"{actor} set {device.device_name} ({device.device_id}) to {payload.mode}.",
            device_id=device.device_id,
            device_name=device.device_name,
            metadata={"mode": payload.mode, "actor": str(actor), "reason": payload.reason},
        )
    return {
        "device_id": device.device_id,
        "door_mode": payload.mode,
        "pushed_over_ws": pushed,
    }


@router.post("/devices/{device_id}/command")
def send_device_command(
    device_id: str,
    payload: schemas.DeviceCommandRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_super_admin),
):
    """Send a remote fleet management command (force_sync, restart_service, reboot) to an online edge device."""
    device = db.query(Device).filter_by(device_id=device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    actor = getattr(current_admin, "username", None) or getattr(current_admin, "email", None) or "super_admin"
    pushed = (
        bool(push_device_command_to_edge(device.device_id, payload.command, actor=str(actor)))
        if callable(push_device_command_to_edge)
        else False
    )
    _record_door_audit(
        db,
        current_admin=current_admin,
        request=request,
        action=f"device.command.{payload.command}",
        target_type="device",
        target_id=device.device_id,
        result="success" if pushed else "offline",
        details={"command": payload.command, "pushed_over_ws": pushed},
    )
    if not pushed:
        raise HTTPException(
            status_code=503,
            detail="Device is not currently connected over WebSocket; command could not be delivered.",
        )
    return {
        "device_id": device.device_id,
        "command": payload.command,
        "pushed_over_ws": True,
    }


@router.post("/emergency/door-mode")
def set_campus_emergency_door_mode(
    payload: schemas.CampusEmergencyModeRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    """Broadcast an emergency LOCKDOWN, EVACUATION_UNLOCK, or NORMAL restore across access-control doors."""
    query = db.query(Device).filter(Device.is_active == True)  # noqa: E712
    if payload.building_id is not None:
        query = (
            query.join(Node, Device.node_id == Node.node_id)
            .join(Floorplan, Node.floorplan_id == Floorplan.floorplan_id)
            .filter(Floorplan.building_id == payload.building_id)
        )
    devices = [
        d for d in query.all()
        if str(getattr(d, "device_type", "") or "").upper() != "SURVEILLANCE_CAM"
    ]

    actor = getattr(current_admin, "username", None) or getattr(current_admin, "email", None) or "admin"
    pushed_ids: list[str] = []
    queued_ids: list[str] = []

    for device in devices:
        saved = {}
        if getattr(device, "access_config_json", None):
            try:
                saved = json.loads(device.access_config_json)
            except Exception:
                saved = {}
        saved["door_mode"] = payload.mode
        merged = schemas.AccessControlConfigSchema(**saved).model_dump()
        device.access_config_json = json.dumps(merged, separators=(",", ":"))

    db.commit()

    for device in devices:
        pushed = (
            bool(
                push_door_mode_to_edge(
                    device.device_id,
                    payload.mode,
                    reason=payload.reason or f"campus_{payload.mode.lower()}",
                    actor=str(actor),
                )
            )
            if callable(push_door_mode_to_edge)
            else False
        )
        if pushed:
            pushed_ids.append(device.device_id)
        else:
            queued_ids.append(device.device_id)

    _record_door_audit(
        db,
        current_admin=current_admin,
        request=request,
        action=f"campus.emergency.{payload.mode.lower()}",
        target_type="building" if payload.building_id is not None else "campus",
        target_id=str(payload.building_id) if payload.building_id is not None else "all",
        result="success",
        details={
            "mode": payload.mode,
            "reason": payload.reason,
            "total_devices": len(devices),
            "pushed_count": len(pushed_ids),
            "queued_count": len(queued_ids),
        },
    )
    if payload.mode in {"LOCKDOWN", "EVACUATION_UNLOCK"}:
        from app.services.security_alerts import security_alert_manager
        security_alert_manager.emit(
            event_type="EMERGENCY_OVERRIDE",
            severity="CRITICAL",
            title=f"Campus-Wide {payload.mode.replace('_', ' ').title()}",
            message=f"{actor} triggered {payload.mode} across {len(devices)} access-control doors ({len(pushed_ids)} pushed live).",
            device_id="campus",
            device_name="All Campus Doors",
            metadata={"mode": payload.mode, "total_devices": len(devices), "pushed_count": len(pushed_ids)},
        )
    return {
        "mode": payload.mode,
        "building_id": payload.building_id,
        "total_devices": len(devices),
        "pushed_over_ws": pushed_ids,
        "queued_for_reconnect": queued_ids,
    }


@router.post("/devices/{device_id}/rotate-credential")
def rotate_device_credential(device_id: str, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    device = db.query(Device).filter_by(device_id=device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    secret = generate_device_secret()
    device.device_secret_ciphertext = encrypt_device_secret(secret)
    device.credential_rotated_at = datetime.utcnow()
    db.commit()
    pushed_over_ws = bool(push_rotate_secret_to_edge(device.device_id, secret)) if callable(push_rotate_secret_to_edge) else False
    return {
        "device_id": device.device_id,
        "provisioned_secret": secret,
        "pushed_over_ws": pushed_over_ws,
        "warning": "Store this secret in deployment secret storage; it will not be shown again.",
    }

@router.put("/devices/{device_id}", response_model=schemas.DeviceResponse)
def update_device(device_id: str, device_in: schemas.DeviceUpdate, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    device = db.query(Device).filter_by(device_id=device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
        
    # Check node if updated
    if device_in.node_id is not None:
        node = db.query(Node).filter_by(node_id=device_in.node_id).first()
        if not node:
            raise HTTPException(status_code=400, detail="Node ID does not exist")
            
    for field, val in device_in.model_dump(exclude_unset=True, exclude={"allowed_role_ids"}).items():
        setattr(device, field, val)

    if device_in.allowed_role_ids is not None:
        db.query(DeviceRBAC).filter_by(device_id=device_id).delete()
        for r_id in device_in.allowed_role_ids:
            role = db.query(Role).filter_by(role_id=r_id).first()
            if role:
                db.add(DeviceRBAC(device_id=device_id, role_id=r_id))
        
    db.commit()
    db.refresh(device)
    resp = schemas.DeviceResponse.model_validate(device)
    resp.allowed_role_ids = [r.role_id for r in device.device_rbac]
    if push_sync_to_all_edges and background_tasks:
        background_tasks.add_task(push_sync_to_all_edges)
    return resp

@router.post("/devices/{device_id}/heartbeat")
def record_heartbeat(device_id: str, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    device = db.query(Device).filter_by(device_id=device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")

    now = datetime.utcnow()
    ws_online = bool(is_device_ws_connected(device_id)) if callable(is_device_ws_connected) else False
    recent_inbound = bool(device.last_heartbeat and (now - device.last_heartbeat).total_seconds() <= 120)
    if ws_online or recent_inbound:
        if ws_online:
            device.last_heartbeat = now
            db.commit()
            db.refresh(device)
        return {
            "device_id": device_id,
            "status": "active",
            "last_heartbeat": device.last_heartbeat,
            "ws_connected": ws_online,
            "mode": "websocket" if ws_online else "inbound_heartbeat",
        }

    if not (device.ip_address or "").strip():
        raise HTTPException(status_code=502, detail="Device is offline (no active WebSocket or recent heartbeat).")

    base_url = _device_base_url(device.ip_address)
    probe = _probe_device(base_url)
    if not probe["ok"]:
        raise HTTPException(
            status_code=502,
            detail="Device is offline."
        )

    device.last_heartbeat = now
    db.commit()
    db.refresh(device)
    return {
        "device_id": device_id,
        "status": "active",
        "last_heartbeat": device.last_heartbeat,
        "checked_url": probe["url"],
        "status_code": probe["status_code"],
    }

@router.delete("/devices/{device_id}")
def delete_device(device_id: str, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    device = db.query(Device).filter_by(device_id=device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")

    # Authentication and surveillance logs are audit records and deliberately
    # retain their device reference. Preserve those records by deactivating a
    # device instead of deleting it when history exists.
    auth_log_count = db.query(AuthenticationLog).filter_by(device_id=device_id).count()
    surveillance_log_count = db.query(SurveillanceLog).filter_by(device_id=device_id).count()
    if auth_log_count or surveillance_log_count:
        device.is_active = False
        db.commit()
        return {
            "detail": "Device deactivated because audit logs reference it; audit history was preserved.",
            "device_id": device_id,
            "deleted": False,
            "deactivated": True,
        }

    try:
        db.delete(device)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Device cannot be deleted because another record references it. Deactivate it instead.",
        ) from exc
    return {"detail": "Device deleted successfully"}

# ==========================================
# DEVICE RBAC CLEARANCE MATRIX CRUD
# ==========================================
@router.get("/device-rbac", response_model=List[schemas.DeviceRBACBase])
def list_device_rbac(device_id: Optional[str] = None, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    query = db.query(DeviceRBAC)
    if device_id:
        query = query.filter_by(device_id=device_id)
    return query.all()

@router.post("/device-rbac", response_model=schemas.DeviceRBACBase)
def grant_device_clearance(rbac_in: schemas.DeviceRBACBase, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    device = db.query(Device).filter_by(device_id=rbac_in.device_id).first()
    if not device:
        raise HTTPException(status_code=400, detail="Device not found")
    role = db.query(Role).filter_by(role_id=rbac_in.role_id).first()
    if not role:
        raise HTTPException(status_code=400, detail="Role not found")
        
    existing = db.query(DeviceRBAC).filter_by(device_id=rbac_in.device_id, role_id=rbac_in.role_id).first()
    if existing:
        raise HTTPException(status_code=400, detail="Device clearance rule already exists")
        
    rbac = DeviceRBAC(device_id=rbac_in.device_id, role_id=rbac_in.role_id)
    db.add(rbac)
    db.commit()
    if push_sync_to_all_edges and background_tasks:
        background_tasks.add_task(push_sync_to_all_edges)
    return rbac

@router.delete("/device-rbac/{device_id}/{role_id}")
def revoke_device_clearance(device_id: str, role_id: int, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    rbac = db.query(DeviceRBAC).filter_by(device_id=device_id, role_id=role_id).first()
    if not rbac:
        raise HTTPException(status_code=404, detail="Device clearance rule not found")
    db.delete(rbac)
    db.commit()
    if push_sync_to_all_edges and background_tasks:
        background_tasks.add_task(push_sync_to_all_edges)
    return {"detail": "Device clearance rule revoked successfully"}

@router.put("/devices/{device_id}/rbac", response_model=List[int])
def set_device_clearance(device_id: str, role_ids: List[int], background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    device = db.query(Device).filter_by(device_id=device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    db.query(DeviceRBAC).filter_by(device_id=device_id).delete()
    for r_id in role_ids:
        role = db.query(Role).filter_by(role_id=r_id).first()
        if role:
            db.add(DeviceRBAC(device_id=device_id, role_id=r_id))
    db.commit()
    if push_sync_to_all_edges and background_tasks:
        background_tasks.add_task(push_sync_to_all_edges)
    return role_ids

# ==========================================
# NODE RBAC CLEARANCE MATRIX CRUD
# ==========================================
@router.get("/node-rbac", response_model=List[schemas.NodeRBACBase])
def list_node_rbac(db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    return db.query(NodeRBAC).all()

@router.post("/node-rbac", response_model=schemas.NodeRBACBase)
def grant_node_clearance(rbac_in: schemas.NodeRBACBase, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    # Verify node and role exist
    node = db.query(Node).filter_by(node_id=rbac_in.node_id).first()
    if not node:
        raise HTTPException(status_code=400, detail="Node not found")
    role = db.query(Role).filter_by(role_id=rbac_in.role_id).first()
    if not role:
        raise HTTPException(status_code=400, detail="Role not found")
        
    existing = db.query(NodeRBAC).filter_by(node_id=rbac_in.node_id, role_id=rbac_in.role_id).first()
    if existing:
        raise HTTPException(status_code=400, detail="Clearance rule already exists")
        
    rbac = NodeRBAC(node_id=rbac_in.node_id, role_id=rbac_in.role_id)
    db.add(rbac)
    db.commit()
    return rbac

@router.delete("/node-rbac/{node_id}/{role_id}")
def revoke_node_clearance(node_id: int, role_id: int, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    rbac = db.query(NodeRBAC).filter_by(node_id=node_id, role_id=role_id).first()
    if not rbac:
        raise HTTPException(status_code=404, detail="Clearance rule not found")
    db.delete(rbac)
    db.commit()
    return {"detail": "Clearance rule revoked successfully"}

# ==========================================
# EDGE RBAC CLEARANCE MATRIX CRUD
# ==========================================
@router.get("/edge-rbac", response_model=List[schemas.EdgeRBACBase])
def list_edge_rbac(db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    return db.query(EdgeRBAC).all()

@router.post("/edge-rbac", response_model=schemas.EdgeRBACBase)
def grant_edge_clearance(rbac_in: schemas.EdgeRBACBase, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    # Verify edge and role exist
    edge = db.query(Edge).filter_by(edge_id=rbac_in.edge_id).first()
    if not edge:
        raise HTTPException(status_code=400, detail="Edge not found")
    role = db.query(Role).filter_by(role_id=rbac_in.role_id).first()
    if not role:
        raise HTTPException(status_code=400, detail="Role not found")
        
    existing = db.query(EdgeRBAC).filter_by(edge_id=rbac_in.edge_id, role_id=rbac_in.role_id).first()
    if existing:
        raise HTTPException(status_code=400, detail="Path Clearance rule already exists")
        
    rbac = EdgeRBAC(edge_id=rbac_in.edge_id, role_id=rbac_in.role_id)
    db.add(rbac)
    db.commit()
    return rbac

@router.delete("/edge-rbac/{edge_id}/{role_id}")
def revoke_edge_clearance(edge_id: int, role_id: int, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    rbac = db.query(EdgeRBAC).filter_by(edge_id=edge_id, role_id=role_id).first()
    if not rbac:
        raise HTTPException(status_code=404, detail="Clearance rule not found")
    db.delete(rbac)
    db.commit()
    return {"detail": "Clearance rule revoked successfully"}

# ==========================================
# SECURITY AUDIT LOGS (SYSTEM_ADMIN or SUPER_ADMIN)
# ==========================================
@router.get("/jwt-sessions", response_model=List[schemas.JWTSessionResponse])
def list_jwt_sessions(
    skip: int = 0, 
    limit: int = 50, 
    admin_id: Optional[str] = None,
    db: Session = Depends(get_db), 
    current_admin=Depends(verify_system_admin)
):
    query = db.query(JWTSession)
    if admin_id is not None:
        query = query.join(User).join(Admin).filter(Admin.admin_id == admin_id)
    return query.order_by(JWTSession.issued_at.desc()).offset(skip).limit(limit).all()

@router.get("/auth-logs", response_model=List[schemas.AuthenticationLogResponse])
def list_auth_logs(
    skip: int = 0, 
    limit: int = 50, 
    email: Optional[str] = None,
    db: Session = Depends(get_db), 
    current_admin=Depends(verify_system_admin)
):
    query = db.query(AuthenticationLog)
    if email is not None:
        query = query.join(User).filter(User.email == email)
    return query.order_by(AuthenticationLog.timestamp.desc()).offset(skip).limit(limit).all()

@router.get("/surveillance-logs", response_model=List[schemas.SurveillanceLogResponse])
def list_surveillance_logs(
    skip: int = 0,
    limit: int = 50,
    email: Optional[str] = None,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin)
):
    query = db.query(SurveillanceLog)
    if email is not None:
        query = query.join(User).filter(User.email == email)
    return query.order_by(SurveillanceLog.timestamp.desc()).offset(skip).limit(limit).all()


@router.get("/auth-logs/{log_id}/image", include_in_schema=False)
def download_auth_log_image(log_id: int, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    """Serve private snapshot image captured for an unknown or spoofing access attempt."""
    log = db.query(AuthenticationLog).filter_by(log_id=log_id).first()
    if not log or not log.image_path:
        raise HTTPException(status_code=404, detail="Access log snapshot not found")
    path = safe_existing_path("auth_logs", log.image_path)
    return FileResponse(
        path,
        media_type="image/jpeg",
        headers={
            "Cache-Control": "no-store, private",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "inline",
        },
    )


@router.get("/surveillance-logs/{log_id}/image", include_in_schema=False)
def download_surveillance_image(log_id: int, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    log = db.query(SurveillanceLog).filter_by(log_id=log_id).first()
    if not log or not log.image_path:
        raise HTTPException(status_code=404, detail="Surveillance image not found")
    path = safe_existing_path("surveillance", log.image_path)
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "no-store, private", "X-Content-Type-Options": "nosniff", "Content-Disposition": "inline"})

@router.get("/last-known-locations", response_model=List[schemas.LastKnownLocationResponse])
def list_last_known_locations(
    active_only: bool = True,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    query = db.query(User).options(
        joinedload(User.location).joinedload(Node.floorplan).joinedload(Floorplan.building)
    )
    if active_only:
        query = query.filter(User.is_active == True)

    users = query.order_by(User.last_seen.is_(None), User.last_seen.desc(), User.user_id.asc()).all()
    results = []
    for user in users:
        node = user.location
        floorplan = node.floorplan if node is not None else None
        building = floorplan.building if floorplan is not None else None
        results.append(
            schemas.LastKnownLocationResponse(
                user_id=user.user_id,
                email=user.email,
                full_name=user.full_name,
                is_active=user.is_active,
                last_seen=user.last_seen,
                last_known_location=user.last_known_location,
                room_label=node.room_label if node is not None else None,
                floor_level=floorplan.floor_level if floorplan is not None else None,
                building_name=building.building_name if building is not None else None,
            )
        )
    return results

@router.post("/auth-logs", response_model=schemas.AuthenticationLogResponse)
def create_auth_log(
    log_in: schemas.AuthenticationLogCreate, 
    device: Device = Depends(require_signed_device_request),
    db: Session = Depends(get_db)
):
    """Compatibility shim; signed device identity is authoritative."""
    bind_device_id(log_in.device_id, device)
    if log_in.auth_status not in {"SUCCESS", "FAILED", "SPOOFING"}:
        raise HTTPException(status_code=422, detail="Invalid authentication status")
    if log_in.user_id is not None and not db.query(User).filter_by(user_id=log_in.user_id).first():
        raise HTTPException(status_code=422, detail="Unknown user")
    existing = db.query(AuthenticationLog).filter_by(sync_key=log_in.sync_key).first()
    if existing:
        return existing

    user_id = log_in.user_id
    if user_id is None and log_in.email:
        user = db.query(User).filter_by(email=log_in.email).first()
        if user:
            user_id = user.user_id
            
    auth_status = log_in.auth_status
    if not auth_status and log_in.status:
        auth_status = log_in.status
        
    log = AuthenticationLog(
        sync_key=log_in.sync_key,
        user_id=user_id,
        device_id=device.device_id,
        auth_status=auth_status or "FAILED",
        confidence_score=log_in.confidence_score,
        face_count=log_in.face_count,
        reason=log_in.reason,
        spoofing_checked=log_in.spoofing_checked,
        spoofing_passed=log_in.spoofing_passed,
        image_path=log_in.image_path,
        node_id=device.node_id,
        policy_version=log_in.policy_version,
        decision_reason=log_in.decision_reason,
        correlation_id=log_in.correlation_id,
        timestamp=datetime.utcnow()
    )
    db.add(log)
    db.commit()
    db.refresh(log)
    return log


# ==========================================
# ENTERPRISE OPERATIONS: EXCEPTIONS, DEVICE DETAIL, RBAC MATRIX & PAGINATED LOGS
# ==========================================
@router.get("/overview-exceptions")
def get_overview_exceptions(db: Session = Depends(get_db), current_admin=Depends(get_current_admin)):
    now = datetime.utcnow()
    online_cutoff = now - timedelta(minutes=5)
    since_24h = now - timedelta(hours=24)
    expiry_cutoff = now + timedelta(hours=48)

    alerts = []
    if current_admin.admin_type != "CONTENT_ADMIN":
        offline_devices = (
            db.query(Device)
            .filter(Device.is_active.is_(True), or_(Device.last_heartbeat.is_(None), Device.last_heartbeat < online_cutoff))
            .limit(10)
            .all()
        )
        if offline_devices:
            alerts.append({
                "id": "offline-devices",
                "severity": "critical",
                "title": f"{len(offline_devices)} active device(s) offline",
                "description": ", ".join(d.device_name for d in offline_devices[:4]) + ("..." if len(offline_devices) > 4 else ""),
                "action_label": "Inspect Devices",
                "action_path": "/dashboard/devices",
            })

        spoof_24h = (
            db.query(func.count(AuthenticationLog.log_id))
            .filter(AuthenticationLog.timestamp >= since_24h, AuthenticationLog.auth_status == "SPOOFING")
            .scalar()
            or 0
        )
        if spoof_24h > 0:
            alerts.append({
                "id": "spoofing-alerts",
                "severity": "critical",
                "title": f"{spoof_24h} spoofing attempt(s) detected in 24h",
                "description": "Review failed liveness checks in Access Logs.",
                "action_label": "Review Spoof Logs",
                "action_path": "/dashboard/access-logs?status=SPOOFING",
            })

        face_exists = exists().where(UserFaceEmbedding.user_id == User.user_id)
        unenrolled_active = (
            db.query(func.count(User.user_id))
            .filter(User.is_active.is_(True), ~face_exists)
            .scalar()
            or 0
        )
        if unenrolled_active > 0:
            alerts.append({
                "id": "unenrolled-users",
                "severity": "warning",
                "title": f"{unenrolled_active} active user(s) missing Face ID",
                "description": "These accounts cannot unlock biometric doors until enrolled.",
                "action_label": "View Unenrolled",
                "action_path": "/dashboard/users?status=ACTIVE&face_status=NOT_ENROLLED",
            })

        expiring_visitors = (
            db.query(func.count(Visitor.visitor_id))
            .filter(Visitor.access_expiry.isnot(None), Visitor.access_expiry <= expiry_cutoff)
            .scalar()
            or 0
        )
        if expiring_visitors > 0:
            alerts.append({
                "id": "expiring-visitors",
                "severity": "info",
                "title": f"{expiring_visitors} visitor pass(es) expired or expiring within 48h",
                "description": "Verify whether temporary visitor credentials should be extended or deactivated.",
                "action_label": "Review Visitors",
                "action_path": "/dashboard/users?role_id=5",
            })

    # 7-day auth activity time series
    series = []
    if current_admin.admin_type != "CONTENT_ADMIN":
        start_day = (now - timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0)
        logs = (
            db.query(AuthenticationLog.timestamp, AuthenticationLog.auth_status)
            .filter(AuthenticationLog.timestamp >= start_day)
            .all()
        )
        buckets = {}
        for i in range(7):
            day_key = (start_day + timedelta(days=i)).strftime("%Y-%m-%d")
            buckets[day_key] = {"date": day_key, "label": (start_day + timedelta(days=i)).strftime("%b %d"), "success": 0, "failed": 0}
        for ts, st in logs:
            if not ts:
                continue
            key = ts.strftime("%Y-%m-%d")
            if key in buckets:
                if st == "SUCCESS":
                    buckets[key]["success"] += 1
                else:
                    buckets[key]["failed"] += 1
        series = list(buckets.values())

    return {"alerts": alerts, "auth_series_7d": series}


@router.get("/devices/{device_id}/detail")
def get_device_detail(device_id: str, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    dev = (
        db.query(Device)
        .options(
            joinedload(Device.device_rbac),
            joinedload(Device.node).joinedload(Node.floorplan).joinedload(Floorplan.building),
        )
        .filter(Device.device_id == device_id)
        .first()
    )
    if not dev:
        raise HTTPException(status_code=404, detail="Device not found")

    now = datetime.utcnow()
    since_24h = now - timedelta(hours=24)
    online_cutoff = now - timedelta(minutes=5)
    is_online = bool(dev.is_active and dev.last_heartbeat and dev.last_heartbeat >= online_cutoff)

    recent_logs = (
        db.query(AuthenticationLog)
        .options(joinedload(AuthenticationLog.user))
        .filter(AuthenticationLog.device_id == device_id)
        .order_by(AuthenticationLog.timestamp.desc())
        .limit(25)
        .all()
    )
    attempts_24h = db.query(func.count(AuthenticationLog.log_id)).filter(
        AuthenticationLog.device_id == device_id, AuthenticationLog.timestamp >= since_24h
    ).scalar() or 0
    failures_24h = db.query(func.count(AuthenticationLog.log_id)).filter(
        AuthenticationLog.device_id == device_id,
        AuthenticationLog.timestamp >= since_24h,
        AuthenticationLog.auth_status != "SUCCESS",
    ).scalar() or 0

    node_policies = resolve_all_node_policies(db)
    device_policies = resolve_all_device_policies(db)
    node_pol = node_policies.get(dev.node_id)
    dev_pol = device_policies.get(dev.device_id)

    node_rbac_ids = sorted(node_pol["direct_role_ids"]) if node_pol else []
    node_effective_role_ids = sorted(node_pol["effective_role_ids"]) if node_pol else []
    node_group_ids = list(node_pol["group_ids"]) if node_pol else []
    node_direct_user_ids = sorted(node_pol["direct_user_ids"]) if node_pol else []
    node_effective_user_ids = sorted(node_pol["effective_user_ids"]) if node_pol else []

    dev_rbac_ids = sorted(dev_pol["direct_role_ids"]) if dev_pol else []
    dev_effective_role_ids = sorted(dev_pol["effective_role_ids"]) if dev_pol else []
    dev_group_ids = list(dev_pol["group_ids"]) if dev_pol else []
    dev_direct_user_ids = sorted(dev_pol["direct_user_ids"]) if dev_pol else []
    dev_effective_user_ids = sorted(dev_pol["effective_user_ids"]) if dev_pol else []
    uses_override = bool(dev_pol and dev_pol["uses_override"])

    user_ids_to_load = set(dev_direct_user_ids) | set(node_direct_user_ids)
    users_by_id = {}
    if user_ids_to_load:
        for u in db.query(User).filter(User.user_id.in_(user_ids_to_load)).all():
            users_by_id[u.user_id] = {"user_id": u.user_id, "full_name": u.full_name, "email": u.email}

    return {
        "device": {
            "device_id": dev.device_id,
            "device_name": dev.device_name,
            "device_type": dev.device_type,
            "node_id": dev.node_id,
            "room_label": dev.node.room_label if dev.node else None,
            "floor_level": dev.node.floorplan.floor_level if dev.node and dev.node.floorplan else None,
            "building_name": dev.node.floorplan.building.building_name if dev.node and dev.node.floorplan and dev.node.floorplan.building else None,
            "ip_address": dev.ip_address,
            "callback_url": dev.callback_url,
            "is_active": dev.is_active,
            "is_online": is_online,
            "last_heartbeat": dev.last_heartbeat.isoformat() if dev.last_heartbeat else None,
            "installed_at": dev.installed_at.isoformat() if dev.installed_at else None,
            "credential_rotated_at": dev.credential_rotated_at.isoformat() if dev.credential_rotated_at else None,
            "allowed_role_ids": dev_rbac_ids,
            "effective_role_ids": dev_effective_role_ids,
            "inherited_node_role_ids": node_effective_role_ids,
            "assigned_group_ids": dev_group_ids,
            "inherited_node_group_ids": node_group_ids,
            "allowed_user_ids": dev_direct_user_ids,
            "allowed_users": [users_by_id[uid] for uid in dev_direct_user_ids if uid in users_by_id],
            "effective_user_ids": dev_effective_user_ids,
            "inherited_node_user_ids": node_effective_user_ids,
            "inherited_node_users": [users_by_id[uid] for uid in node_direct_user_ids if uid in users_by_id],
            "uses_device_override": uses_override,
        },
        "metrics_24h": {
            "attempts": attempts_24h,
            "failures": failures_24h,
            "success_rate": round(((attempts_24h - failures_24h) / attempts_24h) * 100, 1) if attempts_24h else 100.0,
        },
        "recent_logs": [
            {
                "log_id": l.log_id,
                "user_id": l.user_id,
                "email": l.user.email if l.user else None,
                "full_name": l.user.full_name if l.user else "Unknown",
                "auth_status": l.auth_status,
                "confidence_score": l.confidence_score,
                "reason": l.reason or l.decision_reason,
                "timestamp": l.timestamp.isoformat() if l.timestamp else None,
            }
            for l in recent_logs
        ],
    }


class RbacMatrixToggleRequest(BaseModel):
    target_type: str  # "node" | "device"
    target_id: str
    role_id: int
    allowed: bool


class RbacMatrixToggleGroupRequest(BaseModel):
    target_type: str  # "node" | "device"
    target_id: str
    group_id: int
    allowed: bool


class RbacMatrixToggleUserRequest(BaseModel):
    target_type: str  # "node" | "device"
    target_id: str
    user_id: int
    allowed: bool


@router.get("/rbac-matrix")
def get_rbac_matrix(db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    roles = db.query(Role).options(selectinload(Role.users)).order_by(Role.role_id.asc()).all()
    groups = (
        db.query(AccessGroup)
        .options(selectinload(AccessGroup.roles), selectinload(AccessGroup.users))
        .order_by(AccessGroup.group_id.asc())
        .all()
    )
    nodes = (
        db.query(Node)
        .options(joinedload(Node.floorplan).joinedload(Floorplan.building))
        .order_by(Node.node_id.asc())
        .all()
    )
    def _is_corridor_node(n: Node) -> bool:
        if (n.node_type or "").strip().upper() == "CORRIDOR":
            return True
        lbl = (n.room_label or "").strip().lower()
        return lbl == "corridor" or lbl.startswith("corridor ") or lbl.startswith("corridor-")

    nodes = [n for n in nodes if not _is_corridor_node(n)]
    devices = db.query(Device).order_by(Device.device_id.asc()).all()

    node_policies = resolve_all_node_policies(db)
    device_policies = resolve_all_device_policies(db)
    _, _, group_dynamic_users, _ = _load_group_memberships_detailed(db)

    direct_user_ids: set[int] = set()
    for pol in node_policies.values():
        direct_user_ids.update(pol["direct_user_ids"])
    for pol in device_policies.values():
        direct_user_ids.update(pol["direct_user_ids"])

    users_by_id = {}
    if direct_user_ids:
        for u in db.query(User).filter(User.user_id.in_(direct_user_ids)).all():
            users_by_id[u.user_id] = {"user_id": u.user_id, "full_name": u.full_name, "email": u.email}

    def _node_entry(n: Node):
        pol = node_policies.get(n.node_id)
        d_uids = sorted(pol["direct_user_ids"]) if pol else []
        return {
            "node_id": n.node_id,
            "room_label": n.room_label or f"Node #{n.node_id}",
            "node_type": n.node_type,
            "floor_level": n.floorplan.floor_level if n.floorplan else None,
            "building_name": n.floorplan.building.building_name if n.floorplan and n.floorplan.building else "Unassigned",
            "group_ids": list(pol["group_ids"]) if pol else [],
            "role_ids": sorted(pol["direct_role_ids"]) if pol else [],
            "group_role_ids": sorted(pol["group_role_ids"]) if pol else [],
            "effective_role_ids": sorted(pol["effective_role_ids"]) if pol else [],
            "user_ids": d_uids,
            "direct_users": [users_by_id[uid] for uid in d_uids if uid in users_by_id],
        }

    def _device_entry(d: Device):
        pol = device_policies.get(d.device_id)
        n_pol = node_policies.get(d.node_id)
        d_uids = sorted(pol["direct_user_ids"]) if pol else []
        n_uids = sorted(n_pol["direct_user_ids"]) if n_pol else []
        return {
            "device_id": d.device_id,
            "device_name": d.device_name,
            "device_type": d.device_type,
            "node_id": d.node_id,
            "is_active": d.is_active,
            "uses_device_override": bool(pol and pol["uses_override"]),
            "group_ids": list(pol["group_ids"]) if pol else [],
            "inherited_group_ids": list(n_pol["group_ids"]) if n_pol else [],
            "role_ids": sorted(pol["direct_role_ids"]) if pol else [],
            "group_role_ids": sorted(pol["group_role_ids"]) if pol else [],
            "effective_role_ids": sorted(pol["effective_role_ids"]) if pol else [],
            "inherited_role_ids": sorted(n_pol["effective_role_ids"]) if n_pol else [],
            "user_ids": d_uids,
            "direct_users": [users_by_id[uid] for uid in d_uids if uid in users_by_id],
            "inherited_user_ids": sorted(n_pol["effective_user_ids"]) if n_pol else [],
            "inherited_users": [users_by_id[uid] for uid in n_uids if uid in users_by_id],
        }

    return {
        "roles": [
            {
                "role_id": r.role_id,
                "role_name": r.role_name,
                "user_count": len(r.users or []),
            }
            for r in roles
        ],
        "groups": [
            {
                "group_id": g.group_id,
                "group_name": g.group_name,
                "description": g.description,
                "role_ids": sorted([r.role_id for r in (g.roles or [])]),
                "role_names": [r.role_name for r in sorted(g.roles or [], key=lambda x: x.role_id)],
                "user_ids": sorted([u.user_id for u in (g.users or [])]),
                "user_count": len(g.users or []),
                "membership_rules": parse_membership_rules(getattr(g, "membership_rules", None)),
                "rule_summaries": build_rule_summaries(db, getattr(g, "membership_rules", None)),
                "dynamic_user_count": len(group_dynamic_users.get(g.group_id, set())),
            }
            for g in groups
        ],
        "nodes": [_node_entry(n) for n in nodes],
        "devices": [_device_entry(d) for d in devices],
    }


@router.put("/rbac-matrix/toggle")
def toggle_rbac_matrix(
    payload: RbacMatrixToggleRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    role = db.query(Role).filter_by(role_id=payload.role_id).first()
    if not role:
        raise HTTPException(status_code=404, detail="Role not found")

    if payload.target_type == "node":
        node_id = int(payload.target_id)
        existing = db.query(NodeRBAC).filter_by(node_id=node_id, role_id=payload.role_id).first()
        if payload.allowed and not existing:
            db.add(NodeRBAC(node_id=node_id, role_id=payload.role_id))
        elif not payload.allowed and existing:
            db.delete(existing)
    elif payload.target_type == "device":
        device_id = str(payload.target_id)
        existing = db.query(DeviceRBAC).filter_by(device_id=device_id, role_id=payload.role_id).first()
        if payload.allowed and not existing:
            db.add(DeviceRBAC(device_id=device_id, role_id=payload.role_id))
        elif not payload.allowed and existing:
            db.delete(existing)
    else:
        raise HTTPException(status_code=400, detail="target_type must be 'node' or 'device'")

    record_audit(
        db,
        actor_user_id=current_admin.user_id,
        action="rbac_matrix_toggle",
        target_type=payload.target_type,
        target_id=payload.target_id,
        result="success",
        details={"role_id": payload.role_id, "role_name": role.role_name, "allowed": payload.allowed},
    )
    db.commit()
    if push_sync_to_all_edges:
        background_tasks.add_task(push_sync_to_all_edges)
    return {"ok": True, "target_type": payload.target_type, "target_id": payload.target_id, "role_id": payload.role_id, "allowed": payload.allowed}


@router.put("/rbac-matrix/toggle-group")
def toggle_rbac_matrix_group(
    payload: RbacMatrixToggleGroupRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    group = db.query(AccessGroup).filter_by(group_id=payload.group_id).first()
    if not group:
        raise HTTPException(status_code=404, detail="Access group not found")

    if payload.target_type == "node":
        node_id = int(payload.target_id)
        node = db.query(Node).filter_by(node_id=node_id).first()
        if not node:
            raise HTTPException(status_code=404, detail="Node not found")
        existing = db.query(NodeAccessGroup).filter_by(node_id=node_id, group_id=payload.group_id).first()
        if payload.allowed and not existing:
            db.add(NodeAccessGroup(node_id=node_id, group_id=payload.group_id))
        elif not payload.allowed and existing:
            db.delete(existing)
    elif payload.target_type == "device":
        device_id = str(payload.target_id)
        device = db.query(Device).filter_by(device_id=device_id).first()
        if not device:
            raise HTTPException(status_code=404, detail="Device not found")
        existing = db.query(DeviceAccessGroup).filter_by(device_id=device_id, group_id=payload.group_id).first()
        if payload.allowed and not existing:
            db.add(DeviceAccessGroup(device_id=device_id, group_id=payload.group_id))
        elif not payload.allowed and existing:
            db.delete(existing)
    else:
        raise HTTPException(status_code=400, detail="target_type must be 'node' or 'device'")

    record_audit(
        db,
        actor_user_id=current_admin.user_id,
        action="rbac_matrix_toggle_group",
        target_type=payload.target_type,
        target_id=payload.target_id,
        result="success",
        details={"group_id": payload.group_id, "group_name": group.group_name, "allowed": payload.allowed},
    )
    db.commit()
    if push_sync_to_all_edges:
        background_tasks.add_task(push_sync_to_all_edges)
    return {"ok": True, "target_type": payload.target_type, "target_id": payload.target_id, "group_id": payload.group_id, "allowed": payload.allowed}


@router.put("/rbac-matrix/toggle-user")
def toggle_rbac_matrix_user(
    payload: RbacMatrixToggleUserRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    user = db.query(User).filter_by(user_id=payload.user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    if payload.target_type == "node":
        node_id = int(payload.target_id)
        node = db.query(Node).filter_by(node_id=node_id).first()
        if not node:
            raise HTTPException(status_code=404, detail="Node not found")
        existing = db.query(NodeUserAccess).filter_by(node_id=node_id, user_id=payload.user_id).first()
        if payload.allowed and not existing:
            db.add(NodeUserAccess(node_id=node_id, user_id=payload.user_id))
        elif not payload.allowed and existing:
            db.delete(existing)
    elif payload.target_type == "device":
        device_id = str(payload.target_id)
        device = db.query(Device).filter_by(device_id=device_id).first()
        if not device:
            raise HTTPException(status_code=404, detail="Device not found")
        existing = db.query(DeviceUserAccess).filter_by(device_id=device_id, user_id=payload.user_id).first()
        if payload.allowed and not existing:
            db.add(DeviceUserAccess(device_id=device_id, user_id=payload.user_id))
        elif not payload.allowed and existing:
            db.delete(existing)
    else:
        raise HTTPException(status_code=400, detail="target_type must be 'node' or 'device'")

    record_audit(
        db,
        actor_user_id=current_admin.user_id,
        action="rbac_matrix_toggle_user",
        target_type=payload.target_type,
        target_id=payload.target_id,
        result="success",
        details={"user_id": payload.user_id, "email": user.email, "allowed": payload.allowed},
    )
    db.commit()
    if push_sync_to_all_edges:
        background_tasks.add_task(push_sync_to_all_edges)
    return {"ok": True, "target_type": payload.target_type, "target_id": payload.target_id, "user_id": payload.user_id, "allowed": payload.allowed}


@router.delete("/jwt-sessions/{session_id}")
def revoke_jwt_session(session_id: int, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    session = db.query(JWTSession).filter_by(session_id=session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    session.is_revoked = True
    record_audit(
        db,
        actor_user_id=current_admin.user_id,
        action="jwt_session_revoked",
        target_type="jwt_session",
        target_id=session_id,
        result="success",
        details={"target_user_id": session.user_id},
    )
    db.commit()
    return {"detail": "Session revoked successfully", "session_id": session_id}


@router.get("/auth-logs/paginated")
def list_auth_logs_paginated(
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    q: str = Query("", max_length=120),
    auth_status: str = Query("ALL", alias="status"),
    device_id: Optional[str] = Query(None),
    user_id: Optional[int] = Query(None),
    role_id: Optional[int] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    query = db.query(AuthenticationLog).options(
        joinedload(AuthenticationLog.user),
        joinedload(AuthenticationLog.device),
        joinedload(AuthenticationLog.node),
    )
    term = (q or "").strip()
    if term:
        pat = f"%{term}%"
        bind = db.get_bind()
        is_sqlite = bool(bind is not None and bind.dialect.name == "sqlite")
        if is_sqlite:
            full_name_expr = func.coalesce(User.given_name, "").op("||")(" ").op("||")(func.coalesce(User.family_name, ""))
            rev_name_expr = func.coalesce(User.family_name, "").op("||")(" ").op("||")(func.coalesce(User.given_name, ""))
        else:
            full_name_expr = func.concat(func.coalesce(User.given_name, ""), " ", func.coalesce(User.family_name, ""))
            rev_name_expr = func.concat(func.coalesce(User.family_name, ""), " ", func.coalesce(User.given_name, ""))
        search_clauses = [
            User.email.ilike(pat),
            User.given_name.ilike(pat),
            User.family_name.ilike(pat),
            full_name_expr.ilike(pat),
            rev_name_expr.ilike(pat),
            AuthenticationLog.device_id.ilike(pat),
            Device.device_name.ilike(pat),
            Node.room_label.ilike(pat),
            AuthenticationLog.reason.ilike(pat),
            AuthenticationLog.decision_reason.ilike(pat),
        ]
        if term.lower() in "unknown":
            search_clauses.append(AuthenticationLog.user_id.is_(None))
        query = (
            query.outerjoin(AuthenticationLog.user)
            .outerjoin(AuthenticationLog.device)
            .outerjoin(AuthenticationLog.node)
            .filter(or_(*search_clauses))
        )
    if auth_status and auth_status.upper() != "ALL":
        query = query.filter(AuthenticationLog.auth_status == auth_status.upper())
    if device_id:
        query = query.filter(AuthenticationLog.device_id == device_id)
    if user_id is not None:
        query = query.filter(AuthenticationLog.user_id == user_id)
    if role_id is not None:
        query = query.filter(
            exists().where(
                UserRole.user_id == AuthenticationLog.user_id,
                UserRole.role_id == role_id,
            )
        )
    if date_from:
        try:
            dt_from = datetime.fromisoformat(date_from)
            if len(date_from) <= 10:
                # Interpret YYYY-MM-DD in Malaysia Time (UTC+8) -> convert to UTC
                dt_from = dt_from - timedelta(hours=8)
            query = query.filter(AuthenticationLog.timestamp >= dt_from)
        except ValueError:
            pass
    if date_to:
        try:
            dt_to = datetime.fromisoformat(date_to)
            if len(date_to) <= 10:
                # End of Malaysia day (UTC+8) -> convert to UTC
                dt_to = dt_to + timedelta(days=1) - timedelta(hours=8)
            query = query.filter(AuthenticationLog.timestamp <= dt_to)
        except ValueError:
            pass

    total = query.count()
    total_pages = max(1, (total + page_size - 1) // page_size)
    safe_page = min(page, total_pages)
    rows = query.order_by(AuthenticationLog.timestamp.desc()).offset((safe_page - 1) * page_size).limit(page_size).all()

    user_ids = {r.user_id for r in rows if r.user_id is not None}
    roles_by_user: dict[int, list[str]] = {}
    if user_ids:
        role_rows = (
            db.query(UserRole.user_id, Role.role_name)
            .join(Role, Role.role_id == UserRole.role_id)
            .filter(UserRole.user_id.in_(user_ids))
            .all()
        )
        for uid, rname in role_rows:
            roles_by_user.setdefault(uid, []).append(rname)

    return {
        "items": [
            {
                "log_id": r.log_id,
                "user_id": r.user_id,
                "email": r.user.email if r.user else "",
                "full_name": r.user.full_name if r.user else "Unknown",
                "roles": roles_by_user.get(r.user_id, []) if r.user_id is not None else [],
                "device_id": r.device_id,
                "device_name": r.device.device_name if r.device else r.device_id,
                "node_id": r.node_id,
                "node_label": r.node.room_label if r.node else None,
                "auth_status": r.auth_status,
                "confidence_score": r.confidence_score,
                "spoofing_passed": r.spoofing_passed,
                "reason": r.reason or r.decision_reason,
                "policy_version": r.policy_version,
                "has_image": bool(r.image_path and not str(r.image_path).startswith("/") and ":" not in str(r.image_path)),
                "timestamp": r.timestamp.isoformat() if r.timestamp else None,
            }
            for r in rows
        ],
        "total": total,
        "page": safe_page,
        "page_size": page_size,
        "total_pages": total_pages,
    }


@router.get("/surveillance-logs/paginated")
def list_surveillance_logs_paginated(
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    q: str = Query("", max_length=120),
    recognition_status: str = Query("ALL", alias="status"),
    device_id: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    query = db.query(SurveillanceLog).options(
        joinedload(SurveillanceLog.user),
        joinedload(SurveillanceLog.device),
    )
    term = (q or "").strip()
    if term:
        pat = f"%{term}%"
        bind = db.get_bind()
        is_sqlite = bool(bind is not None and bind.dialect.name == "sqlite")
        if is_sqlite:
            full_name_expr = func.coalesce(User.given_name, "").op("||")(" ").op("||")(func.coalesce(User.family_name, ""))
            rev_name_expr = func.coalesce(User.family_name, "").op("||")(" ").op("||")(func.coalesce(User.given_name, ""))
        else:
            full_name_expr = func.concat(func.coalesce(User.given_name, ""), " ", func.coalesce(User.family_name, ""))
            rev_name_expr = func.concat(func.coalesce(User.family_name, ""), " ", func.coalesce(User.given_name, ""))
        search_clauses = [
            User.email.ilike(pat),
            User.given_name.ilike(pat),
            User.family_name.ilike(pat),
            full_name_expr.ilike(pat),
            rev_name_expr.ilike(pat),
            SurveillanceLog.device_id.ilike(pat),
            Device.device_name.ilike(pat),
            SurveillanceLog.matched_template.ilike(pat),
        ]
        if term.lower() in "unknown":
            search_clauses.append(SurveillanceLog.user_id.is_(None))
        query = (
            query.outerjoin(SurveillanceLog.user)
            .outerjoin(SurveillanceLog.device)
            .filter(or_(*search_clauses))
        )
    if recognition_status and recognition_status.upper() != "ALL":
        query = query.filter(SurveillanceLog.recognition_status == recognition_status.upper())
    if device_id:
        query = query.filter(SurveillanceLog.device_id == device_id)
    if date_from:
        try:
            dt_from = datetime.fromisoformat(date_from)
            if len(date_from) <= 10:
                dt_from = dt_from - timedelta(hours=8)
            query = query.filter(SurveillanceLog.timestamp >= dt_from)
        except ValueError:
            pass
    if date_to:
        try:
            dt_to = datetime.fromisoformat(date_to)
            if len(date_to) <= 10:
                dt_to = dt_to + timedelta(days=1) - timedelta(hours=8)
            query = query.filter(SurveillanceLog.timestamp <= dt_to)
        except ValueError:
            pass

    total = query.count()
    total_pages = max(1, (total + page_size - 1) // page_size)
    safe_page = min(page, total_pages)
    rows = query.order_by(SurveillanceLog.timestamp.desc()).offset((safe_page - 1) * page_size).limit(page_size).all()

    return {
        "items": [
            {
                "log_id": r.log_id,
                "user_id": r.user_id,
                "full_name": r.user.full_name if r.user else "Unknown",
                "email": r.user.email if r.user else "",
                "device_id": r.device_id,
                "device_name": r.device.device_name if r.device else r.device_id,
                "recognition_status": r.recognition_status,
                "confidence_score": r.confidence_score,
                "matched_template": r.matched_template,
                "face_count": r.face_count,
                "has_image": bool(r.image_path and not str(r.image_path).startswith("/") and ":" not in str(r.image_path)),
                "timestamp": r.timestamp.isoformat() if r.timestamp else None,
            }
            for r in rows
        ],
        "total": total,
        "page": safe_page,
        "page_size": page_size,
        "total_pages": total_pages,
    }


@router.get("/audit-events/paginated")
def list_audit_events_paginated(
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    q: str = Query("", max_length=120),
    target_type: str = Query("ALL"),
    result: str = Query("ALL"),
    db: Session = Depends(get_db),
    current_admin=Depends(verify_super_admin),
):
    query = db.query(AdministratorAuditEvent)
    term = (q or "").strip()
    if term:
        pat = f"%{term}%"
        query = query.filter(
            or_(
                AdministratorAuditEvent.action.ilike(pat),
                AdministratorAuditEvent.target_type.ilike(pat),
                AdministratorAuditEvent.target_id.ilike(pat),
                AdministratorAuditEvent.source_ip.ilike(pat),
            )
        )
    if target_type and target_type.upper() != "ALL":
        query = query.filter(AdministratorAuditEvent.target_type == target_type)
    if result and result.upper() != "ALL":
        query = query.filter(AdministratorAuditEvent.result == result.lower())

    total = query.count()
    total_pages = max(1, (total + page_size - 1) // page_size)
    safe_page = min(page, total_pages)
    events = query.order_by(AdministratorAuditEvent.created_at.desc()).offset((safe_page - 1) * page_size).limit(page_size).all()

    actor_ids = {e.actor_user_id for e in events if e.actor_user_id is not None}
    actors = {
        u.user_id: {"full_name": u.full_name, "email": u.email}
        for u in (db.query(User).filter(User.user_id.in_(actor_ids)).all() if actor_ids else [])
    }

    return {
        "items": [
            {
                "event_id": e.event_id,
                "actor_user_id": e.actor_user_id,
                "actor_name": actors.get(e.actor_user_id, {}).get("full_name", "System"),
                "actor_email": actors.get(e.actor_user_id, {}).get("email", ""),
                "action": e.action,
                "target_type": e.target_type,
                "target_id": e.target_id,
                "result": e.result,
                "correlation_id": e.correlation_id,
                "source_ip": e.source_ip,
                "details": e.details or {},
                "created_at": e.created_at.isoformat() if e.created_at else None,
            }
            for e in events
        ],
        "total": total,
        "page": safe_page,
        "page_size": page_size,
        "total_pages": total_pages,
    }


def _csv_cell(value) -> str:
    """Neutralize spreadsheet formula injection in exported CSV cells."""
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def _build_csv_response(filename: str, headers: list[str], rows: list[list]) -> StreamingResponse:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    for row in rows:
        writer.writerow([_csv_cell(cell) for cell in row])
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/auth-logs/export.csv")
def export_auth_logs_csv(
    request: Request,
    q: str = Query("", max_length=120),
    status_filter: str = Query("ALL", alias="status"),
    role_id: Optional[int] = Query(None),
    device_id: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    """Export filtered authentication logs as a CSV compliance report (max 10,000 rows)."""
    query = db.query(AuthenticationLog).options(
        joinedload(AuthenticationLog.user).selectinload(User.roles).joinedload(UserRole.role),
        joinedload(AuthenticationLog.device),
    )
    term = (q or "").strip()
    if term:
        pat = f"%{term}%"
        query = query.outerjoin(AuthenticationLog.user).outerjoin(AuthenticationLog.device).filter(
            or_(
                User.email.ilike(pat),
                User.given_name.ilike(pat),
                User.family_name.ilike(pat),
                AuthenticationLog.device_id.ilike(pat),
                Device.device_name.ilike(pat),
            )
        )
    if status_filter and status_filter.upper() != "ALL":
        query = query.filter(AuthenticationLog.auth_status == status_filter.upper())
    if role_id is not None:
        query = query.filter(
            exists().where(
                (UserRole.user_id == AuthenticationLog.user_id) & (UserRole.role_id == role_id)
            )
        )
    if device_id:
        query = query.filter(AuthenticationLog.device_id == device_id)
    if date_from:
        try:
            dt_from = datetime.fromisoformat(date_from)
            if len(date_from) <= 10:
                dt_from = dt_from - timedelta(hours=8)
            query = query.filter(AuthenticationLog.timestamp >= dt_from)
        except ValueError:
            pass
    if date_to:
        try:
            dt_to = datetime.fromisoformat(date_to)
            if len(date_to) <= 10:
                dt_to = dt_to + timedelta(days=1) - timedelta(hours=8)
            query = query.filter(AuthenticationLog.timestamp <= dt_to)
        except ValueError:
            pass

    logs = query.order_by(AuthenticationLog.timestamp.desc()).limit(10000).all()
    _record_door_audit(
        db,
        current_admin=current_admin,
        request=request,
        action="auth_logs.export_csv",
        target_type="auth_log",
        target_id="bulk",
        result="success",
        details={"row_count": len(logs), "status": status_filter},
    )
    rows = [
        [
            r.log_id,
            r.timestamp.isoformat() if r.timestamp else "",
            r.auth_status,
            r.user_id or "",
            r.user.full_name if r.user else "Unknown",
            r.user.email if r.user else "",
            ", ".join(ur.role.role_name for ur in (r.user.roles if r.user else []) if ur.role),
            r.device_id,
            r.device.device_name if r.device else r.device_id,
            round(float(r.confidence_score), 4) if r.confidence_score is not None else "",
        ]
        for r in logs
    ]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    return _build_csv_response(
        f"access_logs_{stamp}.csv",
        ["log_id", "timestamp_utc", "status", "user_id", "full_name", "email", "roles", "device_id", "device_name", "confidence"],
        rows,
    )


@router.get("/audit-events/export.csv")
def export_audit_events_csv(
    request: Request,
    q: str = Query("", max_length=120),
    target_type: str = Query("ALL"),
    result: str = Query("ALL"),
    db: Session = Depends(get_db),
    current_admin=Depends(verify_super_admin),
):
    """Export filtered administrator audit events as a CSV compliance report (max 10,000 rows)."""
    query = db.query(AdministratorAuditEvent)
    term = (q or "").strip()
    if term:
        pat = f"%{term}%"
        query = query.filter(
            or_(
                AdministratorAuditEvent.action.ilike(pat),
                AdministratorAuditEvent.target_type.ilike(pat),
                AdministratorAuditEvent.target_id.ilike(pat),
                AdministratorAuditEvent.source_ip.ilike(pat),
            )
        )
    if target_type and target_type.upper() != "ALL":
        query = query.filter(AdministratorAuditEvent.target_type == target_type)
    if result and result.upper() != "ALL":
        query = query.filter(AdministratorAuditEvent.result == result.lower())

    events = query.order_by(AdministratorAuditEvent.created_at.desc()).limit(10000).all()
    actor_ids = {e.actor_user_id for e in events if e.actor_user_id is not None}
    actors = {
        u.user_id: {"full_name": u.full_name, "email": u.email}
        for u in (db.query(User).filter(User.user_id.in_(actor_ids)).all() if actor_ids else [])
    }
    rows = [
        [
            e.event_id,
            e.created_at.isoformat() if e.created_at else "",
            actors.get(e.actor_user_id, {}).get("full_name", "System"),
            actors.get(e.actor_user_id, {}).get("email", ""),
            e.action,
            e.target_type,
            e.target_id or "",
            e.result,
            e.source_ip or "",
            json.dumps(e.details or {}, separators=(",", ":")),
        ]
        for e in events
    ]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    return _build_csv_response(
        f"audit_trail_{stamp}.csv",
        ["event_id", "created_at_utc", "actor_name", "actor_email", "action", "target_type", "target_id", "result", "source_ip", "details"],
        rows,
    )


@router.get("/emergency/muster")
def get_emergency_muster_roll_call(
    building_id: Optional[int] = Query(None),
    since_hours: int = Query(12, ge=1, le=168),
    export_format: str = Query("json", alias="format"),
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    """Emergency Muster Roll-Call: list active users last seen inside campus buildings within `since_hours`."""
    cutoff = datetime.utcnow() - timedelta(hours=since_hours)
    query = (
        db.query(User)
        .options(
            joinedload(User.location).joinedload(Node.floorplan).joinedload(Floorplan.building),
            selectinload(User.roles).joinedload(UserRole.role),
        )
        .filter(
            User.is_active == True,  # noqa: E712
            User.last_known_location.isnot(None),
            User.last_seen.isnot(None),
            User.last_seen >= cutoff,
        )
    )
    if building_id is not None:
        query = (
            query.join(Node, User.last_known_location == Node.node_id)
            .join(Floorplan, Node.floorplan_id == Floorplan.floorplan_id)
            .filter(Floorplan.building_id == building_id)
        )

    users = query.order_by(User.last_seen.desc(), User.user_id.asc()).all()
    by_building: dict[str, int] = {}
    occupants = []
    for u in users:
        node = u.location
        fp = node.floorplan if node is not None else None
        bldg = fp.building if fp is not None else None
        bldg_name = bldg.building_name if bldg is not None else "Unassigned"
        by_building[bldg_name] = by_building.get(bldg_name, 0) + 1
        occupants.append(
            {
                "user_id": u.user_id,
                "full_name": u.full_name,
                "email": u.email,
                "roles": [ur.role.role_name for ur in (u.roles or []) if ur.role],
                "building_id": bldg.building_id if bldg is not None else None,
                "building_name": bldg_name,
                "floor_level": fp.floor_level if fp is not None else None,
                "room_label": node.room_label if node is not None else "",
                "last_seen": u.last_seen.isoformat() if u.last_seen else None,
            }
        )

    if export_format.lower() == "csv":
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
        rows = [
            [
                o["user_id"],
                o["full_name"],
                o["email"],
                ", ".join(o["roles"]),
                o["building_name"],
                o["floor_level"] if o["floor_level"] is not None else "",
                o["room_label"],
                o["last_seen"] or "",
            ]
            for o in occupants
        ]
        return _build_csv_response(
            f"emergency_muster_{stamp}.csv",
            ["user_id", "full_name", "email", "roles", "building", "floor", "room_label", "last_seen_utc"],
            rows,
        )

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "since_hours": since_hours,
        "building_id": building_id,
        "total_present": len(occupants),
        "by_building": [{"building_name": k, "count": v} for k, v in sorted(by_building.items())],
        "occupants": occupants,
    }


@router.get("/security-alerts")
def list_security_alerts(
    include_acknowledged: bool = Query(False),
    offline_threshold_seconds: int = Query(180, ge=30, le=3600),
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    """Return active real-time security alerts (spoofing, repeated denials, emergency overrides, offline devices)."""
    from app.services.security_alerts import security_alert_manager

    security_alert_manager.check_offline_devices(db, offline_threshold_seconds=offline_threshold_seconds)
    items = security_alert_manager.list_alerts(include_acknowledged=include_acknowledged)
    unacked_count = sum(1 for item in items if not item.get("acknowledged"))
    return {
        "items": items,
        "unacknowledged_count": unacked_count,
    }


@router.post("/security-alerts/{alert_id}/ack")
def acknowledge_security_alert(
    alert_id: str,
    current_admin=Depends(verify_system_admin),
):
    """Acknowledge an active security alert."""
    from app.services.security_alerts import security_alert_manager

    actor = getattr(current_admin, "username", None) or getattr(current_admin, "email", None) or "admin"
    updated = security_alert_manager.acknowledge(alert_id, actor=str(actor))
    if not updated:
        raise HTTPException(status_code=404, detail="Security alert not found")
    return updated


@router.post("/maintenance/biometric-retention")
def trigger_biometric_retention(
    dry_run: bool = Query(True),
    snapshot_retention_days: int = Query(90, ge=1, le=3650),
    visitor_grace_days: int = Query(7, ge=0, le=365),
    db: Session = Depends(get_db),
    current_admin=Depends(verify_super_admin),
):
    """Preview (dry_run=true) or execute PDPA biometric retention and aged snapshot purge."""
    from app.services.biometric_retention import run_biometric_retention_purge

    actor_user_id = getattr(current_admin, "user_id", None)
    return run_biometric_retention_purge(
        db,
        snapshot_retention_days=snapshot_retention_days,
        visitor_grace_days=visitor_grace_days,
        dry_run=dry_run,
        actor_user_id=actor_user_id,
    )
