# sync/cloud_to_edge/cloud_sync_service.py

import asyncio
import hashlib
import os
import sys
import base64
import hmac
import json
import logging
import datetime
import secrets
import threading
import time
from abc import ABC, abstractmethod
from typing import List, Optional, Dict, Any, Set
from urllib.parse import urlsplit
import numpy as np

# Add backend directory to sys.path to allow importing from app
backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "dashboard", "backend"))
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks, WebSocket, WebSocketDisconnect, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, joinedload
import requests

from app.core.database import get_db, SessionLocal
from app.core.security import verify_super_admin, verify_system_admin
from app.models.models import User, Role, NodeRBAC, Device, DeviceRBAC, UserRole, DeletedUser, DeviceRequestNonce
from app.core.device_auth import (
    DEVICE_ID_HEADER,
    MAX_CLOCK_SKEW_SECONDS,
    NONCE_HEADER,
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    decrypt_device_secret,
    require_signed_device_request,
    bind_device_id,
    sign_request,
)
from sync.callback_security import validate_callback_url

# Setup logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("CloudSyncService")


# =====================================================================
# Pydantic Schemas for API Validation
# =====================================================================

class EdgeRegistration(BaseModel):
    device_id: str = Field(..., description="Unique hardware identifier of the edge device")
    device_name: str = Field(..., description="Human-readable name of the edge device")
    node_id: int = Field(..., description="Core physical campus node ID")
    ip_address: str = Field(..., description="Local LAN IP address of the edge device")
    port: int = Field(8001, description="Port the edge device listens on for push alerts")

class UserSyncResponse(BaseModel):
    user_id: int
    face_vector_b64: Optional[str] = None
    is_active: int
    last_synced_at: str
    embeddings: Optional[List[Dict[str, Any]]] = None
    visitor_start: Optional[str] = None
    visitor_expiry: Optional[str] = None

class RoleSyncResponse(BaseModel):
    role_id: int
    role_name: str
    last_synced_at: str

class DeviceRbacSyncResponse(BaseModel):
    device_id: str
    role_id: int
    last_synced_at: str

class NodeRbacSyncResponse(BaseModel):
    node_id: int
    role_id: int
    last_synced_at: str

class NodeUserAccessSyncResponse(BaseModel):
    node_id: int
    user_id: int
    last_synced_at: str

class DeviceUserAccessSyncResponse(BaseModel):
    device_id: str
    user_id: int
    last_synced_at: str

class UserRoleSyncResponse(BaseModel):
    user_id: int
    role_id: int
    last_synced_at: str

class ManagedCameraSyncItem(BaseModel):
    device_id: str
    device_name: str
    node_id: int
    stream_source: Optional[str] = None
    is_active: bool = True

class DeltaSyncResponse(BaseModel):
    users: List[UserSyncResponse]
    roles: List[RoleSyncResponse]
    user_roles: List[UserRoleSyncResponse]
    node_rbac: List[NodeRbacSyncResponse]
    device_rbac: List[DeviceRbacSyncResponse] = Field(default_factory=list)
    node_user_access: List[NodeUserAccessSyncResponse] = Field(default_factory=list)
    device_user_access: List[DeviceUserAccessSyncResponse] = Field(default_factory=list)
    deleted_user_ids: List[int] = Field(default_factory=list)
    timestamp: str
    node_id: Optional[int] = None
    policy_version: Optional[str] = None
    policy_synced_at: Optional[str] = None
    policy_unchanged: bool = False
    access_config: Optional[Dict[str, Any]] = None
    managed_cameras: Optional[List[ManagedCameraSyncItem]] = None

class DeactivateRequest(BaseModel):
    user_id: int

# =====================================================================
# Abstract Design / Interfaces for Clean Transport Boundary Separation
# =====================================================================

class AbstractDownstreamHandler(ABC):
    """
    Abstract interface for downstream data retrieval and push dispatcher.
    Decouples database engines and transport frameworks.
    """

    @abstractmethod
    def register_edge_node(self, db: Session, registration: EdgeRegistration) -> Dict[str, Any]:
        pass

    @abstractmethod
    def get_delta_updates(
        self,
        db: Session,
        last_synced_at: Optional[datetime.datetime],
        embedding_models: Optional[Set[str]] = None,
        known_policy_version: Optional[str] = None,
    ) -> Dict[str, Any]:
        pass

    @abstractmethod
    def deactivate_user_and_push(self, db: Session, user_id: int, background_tasks: BackgroundTasks) -> Dict[str, Any]:
        pass


class EdgeWebSocketRegistry:
    """Thread-safe registry of outbound edge WebSocket connections (single-worker deployment)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._connections: Dict[str, tuple[WebSocket, asyncio.AbstractEventLoop]] = {}

    def register(self, device_id: str, websocket: WebSocket, loop: asyncio.AbstractEventLoop) -> None:
        with self._lock:
            self._connections[device_id] = (websocket, loop)

    def unregister(self, device_id: str, websocket: WebSocket) -> None:
        with self._lock:
            current = self._connections.get(device_id)
            if current and current[0] is websocket:
                self._connections.pop(device_id, None)

    def is_connected(self, device_id: str) -> bool:
        with self._lock:
            return device_id in self._connections

    def _send_local_sync(self, device_id: str, payload: Dict[str, Any], timeout: float = 3.0) -> bool:
        with self._lock:
            entry = self._connections.get(device_id)
        if not entry:
            return False
        websocket, loop = entry
        try:
            running_loop = None
            try:
                running_loop = asyncio.get_running_loop()
            except RuntimeError:
                running_loop = None

            if running_loop is loop:
                async def _send_safe() -> None:
                    try:
                        await websocket.send_json(payload)
                    except Exception as exc:
                        logger.warning("Async WebSocket push to %s failed: %s", device_id, exc)
                        self.unregister(device_id, websocket)

                loop.create_task(_send_safe())
                return True

            future = asyncio.run_coroutine_threadsafe(websocket.send_json(payload), loop)
            future.result(timeout=timeout)
            return True
        except Exception as exc:
            logger.warning("WebSocket push to %s failed: %s", device_id, exc)
            self.unregister(device_id, websocket)
            return False

    def send_json_sync(self, device_id: str, payload: Dict[str, Any], timeout: float = 3.0) -> bool:
        return self._send_local_sync(device_id, payload, timeout=timeout)


_WS_REGISTRY = EdgeWebSocketRegistry()


def _resolve_ws_transport(device_id: str) -> tuple[str, Optional[str]]:
    """Resolve the WebSocket owner device_id for a target camera/device.

    Returns ``(transport_device_id, camera_device_id_if_proxied)``.
    If ``device_id`` is directly connected, returns ``(device_id, None)``.
    Otherwise checks if it is a hub-managed child camera and returns ``(parent_device_id, device_id)``.
    """
    if _WS_REGISTRY.is_connected(device_id):
        return device_id, None
    db = SessionLocal()
    try:
        row = db.query(Device.parent_device_id).filter(Device.device_id == device_id).first()
        if row and row[0]:
            return str(row[0]), device_id
    except Exception:
        pass
    finally:
        db.close()
    return device_id, None


def is_device_ws_connected(device_id: str) -> bool:
    transport_id, _ = _resolve_ws_transport(device_id)
    return _WS_REGISTRY.is_connected(transport_id)


def is_edge_ws_connected(device_id: str) -> bool:
    return is_device_ws_connected(device_id)


def push_hub_cameras_update(hub_device_id: str, cameras: List[Dict[str, Any]]) -> bool:
    """Push an updated list of managed cameras to a connected Surveillance Hub for hot-reload."""
    return _WS_REGISTRY.send_json_sync(
        hub_device_id,
        {
            "type": "cameras_config_update",
            "cameras": cameras,
        },
    )


def push_rotate_secret_to_edge(device_id: str, new_secret: str) -> bool:
    """Push a rotated device secret over an active WebSocket so online devices update without physical re-pairing."""
    return _WS_REGISTRY.send_json_sync(device_id, {"type": "rotate_secret", "device_secret": new_secret})


def push_access_config_to_edge(device_id: str, access_config: Dict[str, Any]) -> bool:
    """Push updated Access Control thresholds/settings over an active WebSocket."""
    return _WS_REGISTRY.send_json_sync(device_id, {"type": "config_update", "access_config": access_config})


def push_remote_unlock_to_edge(
    device_id: str,
    *,
    duration_seconds: Optional[float] = None,
    force: bool = False,
    reason: str = "",
    actor: str = "",
) -> bool:
    """Push a momentary remote door unlock command over an active WebSocket."""
    payload: Dict[str, Any] = {
        "type": "remote_unlock",
        "force": bool(force),
        "reason": str(reason or ""),
        "actor": str(actor or ""),
    }
    if duration_seconds is not None:
        payload["duration_seconds"] = float(duration_seconds)
    return _WS_REGISTRY.send_json_sync(device_id, payload)


def push_door_mode_to_edge(
    device_id: str,
    mode: str,
    *,
    reason: str = "",
    actor: str = "",
) -> bool:
    """Push a door operational override mode (NORMAL, HOLD_OPEN, LOCKDOWN, EVACUATION_UNLOCK)."""
    return _WS_REGISTRY.send_json_sync(
        device_id,
        {
            "type": "set_door_mode",
            "mode": str(mode).strip().upper(),
            "reason": str(reason or ""),
            "actor": str(actor or ""),
        },
    )


def push_device_command_to_edge(
    device_id: str,
    command: str,
    *,
    actor: str = "",
) -> bool:
    """Push a remote fleet management command (force_sync, restart_service, reboot) over WebSocket."""
    return _WS_REGISTRY.send_json_sync(
        device_id,
        {
            "type": "device_command",
            "command": str(command).strip().lower(),
            "actor": str(actor or ""),
        },
    )


def push_stream_control_to_edge(
    device_id: str,
    action: str,
    params: Optional[Dict[str, Any]] = None,
) -> bool:
    """Push a live stream control or recording command (start_stream, stop_stream, manual_record, take_snapshot)."""
    transport_id, proxied_camera_id = _resolve_ws_transport(device_id)
    payload: Dict[str, Any] = {"type": str(action).strip()}
    if params:
        payload.update(params)
    if proxied_camera_id is not None:
        payload["camera_device_id"] = proxied_camera_id
    return _WS_REGISTRY.send_json_sync(transport_id, payload)


def _authenticate_device_websocket(websocket: WebSocket, db: Session) -> Optional[Device]:
    device_id = websocket.headers.get(DEVICE_ID_HEADER)
    timestamp = websocket.headers.get(TIMESTAMP_HEADER)
    nonce = websocket.headers.get(NONCE_HEADER)
    signature = websocket.headers.get(SIGNATURE_HEADER)
    if not all((device_id, timestamp, nonce, signature)):
        return None
    try:
        timestamp_value = int(timestamp)
    except (TypeError, ValueError):
        return None
    if abs(time.time() - timestamp_value) > MAX_CLOCK_SKEW_SECONDS:
        return None
    if len(nonce) < 16 or len(nonce) > 128:
        return None
    device = db.query(Device).filter_by(device_id=device_id, is_active=True).first()
    if not device or not device.device_secret_ciphertext:
        return None
    expected = sign_request(
        decrypt_device_secret(device.device_secret_ciphertext),
        "GET",
        websocket.url.path,
        websocket.url.query,
        timestamp,
        nonce,
        b"",
    )
    if not hmac.compare_digest(expected, signature):
        return None
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    db.query(DeviceRequestNonce).filter(DeviceRequestNonce.expires_at < now).delete(synchronize_session=False)
    if db.query(DeviceRequestNonce).filter_by(device_id=device_id, nonce=nonce).first():
        return None
    db.add(DeviceRequestNonce(device_id=device_id, nonce=nonce, expires_at=now + datetime.timedelta(seconds=MAX_CLOCK_SKEW_SECONDS)))
    device.last_heartbeat = now
    try:
        db.commit()
    except Exception:
        db.rollback()
        return None
    return device


class EdgeNotificationDispatcher:
    """
    Handles downstream push alerts to edge devices (WebSocket-first, LAN HTTPS fallback).
    """

    @staticmethod
    def _signed_headers(device: Device, method: str, url: str, body: bytes = b"") -> Dict[str, str]:
        if not device.device_secret_ciphertext:
            raise ValueError("Device has no provisioned secret")
        timestamp = str(int(time.time()))
        nonce = secrets.token_urlsafe(24)
        parsed = urlsplit(url)
        signature = sign_request(
            decrypt_device_secret(device.device_secret_ciphertext),
            method,
            parsed.path or "/",
            parsed.query,
            timestamp,
            nonce,
            body,
        )
        return {
            "X-Device-ID": device.device_id,
            "X-Device-Timestamp": timestamp,
            "X-Device-Nonce": nonce,
            "X-Device-Signature": signature,
        }

    @staticmethod
    def _device_target(device: Device) -> tuple[str, int]:
        if not device.callback_url:
            raise ValueError("Device has no administratively provisioned callback URL")
        parsed = urlsplit(validate_callback_url(device.callback_url))
        return parsed.hostname or "", parsed.port or 443

    @staticmethod
    def send_deactivation_push(device: Device, user_id: int) -> bool:
        """
        Dispatches an instant user deactivation command via WebSocket first,
        falling back to legacy LAN HTTPS callback if configured.
        """
        if _WS_REGISTRY.send_json_sync(device.device_id, {"type": "deactivate", "user_id": user_id, "is_active": 0}):
            logger.info("Successfully pushed deactivation via WebSocket to %s for user %s", device.device_id, user_id)
            return True
        try:
            ip_address, port = EdgeNotificationDispatcher._device_target(device)
        except ValueError as exc:
            logger.debug("Skipping legacy HTTP deactivation push for %s: %s", device.device_id, exc)
            return False
        url = f"https://{ip_address}:{port}/api/edge/deactivate"
        payload = {"user_id": user_id, "is_active": 0}
        body = json.dumps(payload, separators=(",", ":")).encode()
        try:
            logger.info(f"Dispatching instant deactivation push to {url} for user {user_id}")
            response = requests.post(url, data=body, headers={**EdgeNotificationDispatcher._signed_headers(device, "POST", url, body), "Content-Type": "application/json"}, timeout=3.0, allow_redirects=False)
            if response.status_code == 200:
                logger.info(f"Successfully pushed deactivation to edge device at {ip_address}")
                return True
            else:
                logger.warning(f"Edge device returned status code {response.status_code}")
        except Exception as e:
            logger.error(f"Failed to connect to edge device at {ip_address}:{port}: {str(e)}")
        return False

    @staticmethod
    def send_sync_push(device: Device) -> bool:
        """
        Signals an edge device to immediately pull a delta sync from the cloud
        via WebSocket first, falling back to legacy LAN HTTPS callback.
        """
        if _WS_REGISTRY.send_json_sync(device.device_id, {"type": "trigger_sync"}):
            logger.info("Successfully pushed trigger-sync via WebSocket to %s", device.device_id)
            return True
        try:
            ip_address, port = EdgeNotificationDispatcher._device_target(device)
        except ValueError as exc:
            logger.debug("Skipping legacy HTTP sync push for %s: %s", device.device_id, exc)
            return False
        url = f"https://{ip_address}:{port}/api/edge/trigger-sync"
        try:
            logger.info(f"Dispatching trigger-sync push to edge at {ip_address}:{port}")
            response = requests.post(url, headers=EdgeNotificationDispatcher._signed_headers(device, "POST", url), timeout=3.0, allow_redirects=False)
            if response.status_code == 200:
                logger.info(f"Edge device at {ip_address}:{port} acknowledged trigger-sync.")
                return True
            else:
                logger.warning(f"Edge device at {ip_address}:{port} returned {response.status_code} for trigger-sync")
        except Exception as e:
            logger.error(f"Could not reach edge device at {ip_address}:{port} for trigger-sync: {str(e)}")
        return False


# =====================================================================
# Concrete Implementation (SQLAlchemy Database Handler)
# =====================================================================

class SQLAlchemyDownstreamHandler(AbstractDownstreamHandler):
    """
    SQLAlchemy-driven downstream synchronization handler.
    Contains transaction logic for cloud database state access.
    """

    def register_edge_node(self, db: Session, reg: EdgeRegistration) -> Dict[str, Any]:
        try:
            callback_url = validate_callback_url(f"https://{reg.ip_address}:{reg.port}")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Edge callback must be an approved HTTPS destination") from exc
        # Query device by device_id
        device = db.query(Device).filter(Device.device_id == reg.device_id).first()
        if not device:
            # Create a new Device entry if not found
            device = Device(
                device_id=reg.device_id,
                device_name=reg.device_name,
                node_id=reg.node_id,
                device_type="KIOSK",
                ip_address=f"{reg.ip_address}:{reg.port}",
                callback_url=callback_url,
                is_active=True,
                last_heartbeat=datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
            )
            db.add(device)
            logger.info(f"Registered new device: {reg.device_id} at {reg.ip_address}:{reg.port}")
        else:
            # Update IP address and attributes
            device.ip_address = f"{reg.ip_address}:{reg.port}"
            device.callback_url = callback_url
            device.device_name = reg.device_name
            device.node_id = reg.node_id
            device.last_heartbeat = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
            logger.info(f"Updated registered device: {reg.device_id} to {reg.ip_address}:{reg.port}")
        
        try:
            db.commit()
        except Exception as e:
            db.rollback()
            logger.error(f"Database error registering device: {str(e)}")
            raise HTTPException(status_code=500, detail="Failed to save edge device registration metadata")
        
        return {"status": "registered", "device_id": reg.device_id}

    def _serialize_vector(self, face_vector_val: Any) -> Optional[str]:
        """
        Helper method to normalize and convert a MySQL vector database column value
        to a base64-encoded string representing float32 bytes.
        """
        if face_vector_val is None:
            return None
        
        try:
            # If the database type handler returns a JSON string representation of a list
            if isinstance(face_vector_val, str):
                import json
                cleaned = face_vector_val.strip()
                if cleaned.startswith("[") and cleaned.endswith("]"):
                    lst = json.loads(cleaned)
                    return base64.b64encode(np.array(lst, dtype=np.float32).tobytes()).decode('utf-8')
                else:
                    # Comma-separated list fallback
                    lst = [float(x) for x in cleaned.split(",") if x.strip()]
                    return base64.b64encode(np.array(lst, dtype=np.float32).tobytes()).decode('utf-8')
            # If it's a direct list
            elif isinstance(face_vector_val, list):
                return base64.b64encode(np.array(face_vector_val, dtype=np.float32).tobytes()).decode('utf-8')
            # If it's a numpy array or supports tolist
            elif hasattr(face_vector_val, "tolist"):
                return base64.b64encode(np.array(face_vector_val.tolist(), dtype=np.float32).tobytes()).decode('utf-8')
        except Exception as ex:
            logger.error(f"Failed to serialize face vector: {str(ex)}")
            
        return None

    @staticmethod
    def _compute_policy_version(
        roles: List[RoleSyncResponse],
        user_roles: List[UserRoleSyncResponse],
        node_rbac: List[NodeRbacSyncResponse],
        device_rbac: List[DeviceRbacSyncResponse],
        node_user_access: List[NodeUserAccessSyncResponse],
        device_user_access: List[DeviceUserAccessSyncResponse],
    ) -> str:
        """Compute a deterministic content hash for the complete authorization snapshot."""
        canonical = {
            "roles": sorted((r.role_id, r.role_name) for r in roles),
            "user_roles": sorted((ur.user_id, ur.role_id) for ur in user_roles),
            "node_rbac": sorted((nr.node_id, nr.role_id) for nr in node_rbac),
            "device_rbac": sorted((dr.device_id, dr.role_id) for dr in device_rbac),
            "node_user_access": sorted((nu.node_id, nu.user_id) for nu in node_user_access),
            "device_user_access": sorted((du.device_id, du.user_id) for du in device_user_access),
        }
        digest = hashlib.sha256(
            json.dumps(canonical, separators=(",", ":"), sort_keys=True).encode("utf-8")
        ).hexdigest()
        return f"sha256:{digest[:32]}"

    def get_delta_updates(
        self,
        db: Session,
        last_synced_at: Optional[datetime.datetime],
        embedding_models: Optional[Set[str]] = None,
        known_policy_version: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Retrieves database entries changed since last_synced_at.
        If last_synced_at is None, retrieves full dataset.
        Filters on updated_at (preferred) so photo updates and any user field
        changes are captured — not just new user enrollments.
        """
        if last_synced_at is not None and last_synced_at.tzinfo is not None:
            last_synced_at = last_synced_at.astimezone(datetime.timezone.utc).replace(tzinfo=None)

        # Fetching Users — filter on updated_at so photo uploads are picked up.
        # updated_at is set by the ORM on every UPDATE (including face_vector changes).
        user_query = db.query(User).options(
            joinedload(User.embeddings),
            joinedload(User.visitor),
        )
        if last_synced_at:
            from sqlalchemy import or_
            user_query = user_query.filter(
                or_(
                    User.updated_at > last_synced_at,
                    # Safety fallback: include users whose updated_at is NULL but
                    # were enrolled after the last sync (pre-migration rows).
                    (User.updated_at == None) & (User.enrolled_at > last_synced_at)
                )
            )
        
        users_list = user_query.all()
        policy_synced_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
        sync_users = []
        for u in users_list:
            embeddings_payload = []
            legacy_face_vector_b64 = None
            for emb in u.embeddings:
                if embedding_models is not None and emb.model_name not in embedding_models:
                    continue
                b64 = base64.b64encode(emb.embedding).decode('utf-8')
                embeddings_payload.append({
                    "template_name": emb.template_name,
                    "model_name": emb.model_name,
                    "embedding": b64
                })
                if emb.template_name == "front" and emb.model_name == "arcface_r50":
                    legacy_face_vector_b64 = b64
                elif legacy_face_vector_b64 is None:
                    legacy_face_vector_b64 = b64
            
            sync_users.append(UserSyncResponse(
                user_id=u.user_id,
                face_vector_b64=legacy_face_vector_b64,
                is_active=1 if u.is_active else 0,
                last_synced_at=u.enrolled_at.isoformat() if u.enrolled_at else datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None).isoformat(),
                embeddings=embeddings_payload
                ,visitor_start=(u.visitor.access_start.isoformat() if u.visitor and u.visitor.access_start else (u.enrolled_at.isoformat() if u.visitor and u.enrolled_at else None))
                ,visitor_expiry=u.visitor.access_expiry.isoformat() if u.visitor else None
            ))

        # Roles and assignments are deliberately returned as complete snapshots.
        # They have no tombstone/change-sequence columns, and filtering them by a
        # user timestamp leaves the edge with stale authorization after a rename,
        # deletion, or role-only assignment edit.
        roles_list = db.query(Role).all()
        sync_roles = [
            RoleSyncResponse(
                role_id=r.role_id,
                role_name=r.role_name,
                last_synced_at=r.created_at.isoformat() if r.created_at else datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None).isoformat()
            ) for r in roles_list
        ]

        # Fetching Resolved RBAC Rules (direct roles + access group roles + direct/group users)
        from app.services.rbac_resolver import resolve_all_device_policies, resolve_all_node_policies

        now_iso = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None).isoformat()
        node_policies = resolve_all_node_policies(db)
        device_policies = resolve_all_device_policies(db)

        sync_rbac = [
            NodeRbacSyncResponse(
                node_id=node_id,
                role_id=role_id,
                last_synced_at=now_iso,
            )
            for node_id, pol in sorted(node_policies.items())
            for role_id in sorted(pol["effective_role_ids"])
        ]

        sync_device_rbac = [
            DeviceRbacSyncResponse(
                device_id=device_id,
                role_id=role_id,
                last_synced_at=now_iso,
            )
            for device_id, pol in sorted(device_policies.items())
            for role_id in sorted(pol["effective_role_ids"])
        ]

        sync_node_user_access = [
            NodeUserAccessSyncResponse(
                node_id=node_id,
                user_id=user_id,
                last_synced_at=now_iso,
            )
            for node_id, pol in sorted(node_policies.items())
            for user_id in sorted(pol["effective_user_ids"])
        ]

        sync_device_user_access = [
            DeviceUserAccessSyncResponse(
                device_id=device_id,
                user_id=user_id,
                last_synced_at=now_iso,
            )
            for device_id, pol in sorted(device_policies.items())
            for user_id in sorted(pol["effective_user_ids"])
        ]

        # Assignment mappings are also a complete snapshot, independent of the
        # user delta.  This captures role-only edits and assignment removals.
        user_roles_list = db.query(UserRole).all()
        sync_user_roles = [
            UserRoleSyncResponse(
                user_id=ur.user_id,
                role_id=ur.role_id,
                last_synced_at=datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None).isoformat()
            ) for ur in user_roles_list
        ]

        # Fetching Deleted User IDs
        deleted_query = db.query(DeletedUser)
        if last_synced_at:
            deleted_query = deleted_query.filter(DeletedUser.deleted_at > last_synced_at)
        deleted_users_list = deleted_query.all()
        deleted_user_ids = [du.user_id for du in deleted_users_list]

        policy_version = self._compute_policy_version(
            sync_roles,
            sync_user_roles,
            sync_rbac,
            sync_device_rbac,
            sync_node_user_access,
            sync_device_user_access,
        )
        policy_unchanged = bool(
            known_policy_version
            and known_policy_version == policy_version
            and not sync_users
            and not deleted_user_ids
        )
        if policy_unchanged:
            sync_roles = []
            sync_user_roles = []
            sync_rbac = []
            sync_device_rbac = []
            sync_node_user_access = []
            sync_device_user_access = []

        return {
            "users": sync_users,
            "roles": sync_roles,
            "user_roles": sync_user_roles,
            "node_rbac": sync_rbac,
            "device_rbac": sync_device_rbac,
            "node_user_access": sync_node_user_access,
            "device_user_access": sync_device_user_access,
            "deleted_user_ids": deleted_user_ids,
            "timestamp": policy_synced_at,
            "node_id": None,
            "policy_version": policy_version,
            "policy_synced_at": policy_synced_at,
            "policy_unchanged": policy_unchanged,
        }

    def deactivate_user_and_push(self, db: Session, user_id: int, background_tasks: BackgroundTasks) -> Dict[str, Any]:
        """
        Administrative hook: Deactivates a user in the cloud DB and schedules LAN pushes to active edge devices.
        """
        user = db.query(User).filter(User.user_id == user_id).first()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        
        # Modify active state
        user.is_active = False
        
        try:
            db.commit()
            logger.info(f"User {user_id} successfully deactivated in cloud DB. Initializing downstream LAN pushes.")
        except Exception as e:
            db.rollback()
            logger.error(f"Error committing user deactivation: {str(e)}")
            raise HTTPException(status_code=500, detail="Database error during deactivation commit")

        # Discover active edge devices
        active_devices = db.query(Device).filter(Device.is_active == True, Device.ip_address != None).all()
        
        pushed_targets = [dev.device_id for dev in active_devices]
        if pushed_targets:
            background_tasks.add_task(push_deactivation_to_edges, pushed_targets, user_id)

        return {
            "status": "deactivated",
            "user_id": user_id,
            "pushed_to_devices": pushed_targets
        }


# =====================================================================
# FastAPI Router Mount & Injection
# =====================================================================

router = APIRouter(prefix="/sync/downstream", tags=["Database Synchronization - Downstream"])
handler: AbstractDownstreamHandler = SQLAlchemyDownstreamHandler()


def push_deactivation_to_edges(device_ids: List[str], user_id: int) -> None:
    """Background task helper: opens a fresh DB session and sends deactivation pushes."""
    if not device_ids:
        return
    db = SessionLocal()
    try:
        devices = db.query(Device).filter(
            Device.device_id.in_(device_ids),
            Device.is_active == True,
        ).all()
        for dev in devices:
            EdgeNotificationDispatcher.send_deactivation_push(dev, user_id)
    except Exception as e:
        logger.error(f"push_deactivation_to_edges failed: {str(e)}")
    finally:
        db.close()


def push_sync_to_all_edges(db: Optional[Session] = None) -> None:
    """
    Background task helper: iterates over all active edge devices and sends
    a trigger-sync push so they immediately pull the latest delta from the cloud.
    Intended to be called via FastAPI BackgroundTasks after any user update.
    """
    own_session = db is None
    session = SessionLocal() if own_session else db
    try:
        active_devices = session.query(Device).filter(
            Device.is_active == True,
        ).all()
        for dev in active_devices:
            EdgeNotificationDispatcher.send_sync_push(dev)
    except Exception as e:
        logger.error(f"push_sync_to_all_edges failed: {str(e)}")
    finally:
        if own_session:
            session.close()


@router.websocket("/ws")
async def edge_control_websocket(websocket: WebSocket):
    """Outbound device-initiated WebSocket for NAT-friendly instant revocations and sync triggers."""
    def _auth_ws_device() -> tuple[str | None, str, List[str]]:
        db = SessionLocal()
        try:
            device = _authenticate_device_websocket(websocket, db)
            if device is None:
                return None, "", []
            dev_type = str(getattr(device, "device_type", "") or "").upper()
            child_ids: List[str] = []
            if dev_type == "SURVEILLANCE_HUB":
                rows = (
                    db.query(Device.device_id)
                    .filter(
                        Device.parent_device_id == device.device_id,
                        Device.device_type == "SURVEILLANCE_CAM",
                        Device.is_active.is_(True),
                    )
                    .all()
                )
                child_ids = [str(r[0]) for r in rows]
            return str(device.device_id), dev_type, child_ids
        finally:
            db.close()

    def _is_owned_child_camera(hub_id: str, cam_id: str) -> bool:
        db_chk = SessionLocal()
        try:
            row = (
                db_chk.query(Device.device_id)
                .filter(
                    Device.device_id == cam_id,
                    Device.parent_device_id == hub_id,
                    Device.device_type == "SURVEILLANCE_CAM",
                    Device.is_active.is_(True),
                )
                .first()
            )
            return row is not None
        finally:
            db_chk.close()

    def _record_ws_heartbeat(dev_id: str) -> None:
        now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        db_hb = SessionLocal()
        try:
            dev_row = db_hb.query(Device).filter_by(device_id=dev_id).first()
            if dev_row:
                dev_row.last_heartbeat = now
                db_hb.commit()
        finally:
            db_hb.close()

    device_id, device_type, initial_child_ids = await asyncio.to_thread(_auth_ws_device)

    if not device_id:
        await websocket.close(code=4401, reason="Unauthorized device")
        return

    await websocket.accept()
    loop = asyncio.get_running_loop()
    _WS_REGISTRY.register(device_id, websocket, loop)
    owned_children: Set[str] = set(initial_child_ids)
    logger.info("Edge WebSocket registered for device %s (%s)", device_id, device_type or "EDGE")
    try:
        from app.services.surveillance_hub import surveillance_live_hub
        surveillance_live_hub.on_edge_connected(device_id)
        for child_id in owned_children:
            surveillance_live_hub.on_edge_connected(child_id)
    except Exception:
        logger.debug("Surveillance live hub connect hook skipped for %s", device_id, exc_info=True)
    try:
        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
            except Exception:
                msg = {}
            if msg.get("type") == "ping":
                await asyncio.to_thread(_record_ws_heartbeat, device_id)
                await websocket.send_json({
                    "type": "pong",
                    "server_utc_time": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                })
            elif msg.get("type") == "live_frame":
                target_cam_id = str(msg.get("camera_device_id") or "").strip() or device_id
                if target_cam_id != device_id:
                    if device_type != "SURVEILLANCE_HUB":
                        continue
                    if target_cam_id not in owned_children:
                        if await asyncio.to_thread(_is_owned_child_camera, device_id, target_cam_id):
                            owned_children.add(target_cam_id)
                        else:
                            continue
                try:
                    from app.services.surveillance_hub import surveillance_live_hub
                    surveillance_live_hub.publish_frame(target_cam_id, msg)
                except Exception:
                    logger.debug("Live frame publish skipped for %s", target_cam_id, exc_info=True)
    except WebSocketDisconnect:
        logger.info("Edge WebSocket disconnected for device %s", device_id)
    except Exception as exc:
        logger.debug("Edge WebSocket closed for %s: %s", device_id, exc)
    finally:
        _WS_REGISTRY.unregister(device_id, websocket)

@router.post("/register", status_code=status.HTTP_200_OK)
def register_edge(registration: EdgeRegistration, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    """
    Enrolls an edge device's LAN metadata so the cloud publisher knows where to dispatch direct pushes.
    """

    return handler.register_edge_node(db, registration)

@router.get("/delta", response_model=DeltaSyncResponse)
def get_deltas(
    last_synced_at: Optional[str] = None,
    module: Optional[str] = None,
    known_policy_version: Optional[str] = None,
    device: Device = Depends(require_signed_device_request),
    db: Session = Depends(get_db),
):
    """
    Retrieves database deltas (users, roles, permissions) modified since last_synced_at.
    Input format: ISO datetime string (e.g. 2026-06-10T00:00:00).
    """
    parsed_time = None
    if last_synced_at:
        try:
            parsed_time = datetime.datetime.fromisoformat(last_synced_at)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid datetime format. Please use ISO 8601 string.")
    
    model_by_module = {"access_control": {"openvc_sface"}, "surveillance": {"arcface_r50"}, "edge": {"arcface_r50"}}
    if module is not None and module not in model_by_module:
        raise HTTPException(status_code=400, detail="module must be access_control, surveillance, or edge")
    payload = handler.get_delta_updates(
        db,
        parsed_time,
        model_by_module.get(module),
        known_policy_version=known_policy_version,
    )
    payload["node_id"] = device.node_id
    if getattr(device, "access_config_json", None):
        try:
            payload["access_config"] = json.loads(device.access_config_json)
        except Exception:
            payload["access_config"] = {}
    else:
        payload["access_config"] = {}
    try:
        from app.core.qr_pass import get_qr_pass_signing_key
        if isinstance(payload["access_config"], dict):
            payload["access_config"]["qr_pass_signing_key"] = get_qr_pass_signing_key()
    except Exception:
        pass
    if str(getattr(device, "device_type", "") or "").upper() == "SURVEILLANCE_HUB":
        children = (
            db.query(Device)
            .filter(
                Device.parent_device_id == device.device_id,
                Device.device_type == "SURVEILLANCE_CAM",
            )
            .order_by(Device.device_name.asc())
            .all()
        )
        managed_out = []
        for child in children:
            decrypted_src: Optional[str] = None
            if child.stream_source_ciphertext:
                try:
                    decrypted_src = decrypt_device_secret(child.stream_source_ciphertext)
                except Exception:
                    decrypted_src = None
            managed_out.append(
                {
                    "device_id": child.device_id,
                    "device_name": child.device_name,
                    "node_id": child.node_id,
                    "stream_source": decrypted_src,
                    "is_active": bool(child.is_active),
                }
            )
        payload["managed_cameras"] = managed_out
    return payload

@router.post("/deactivate")
def administrative_deactivate(req: DeactivateRequest, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    """
    Admin control panel endpoint: Deactivates a user profile and broadcasts immediate deactivation commands to edge nodes.
    """
    return handler.deactivate_user_and_push(db, req.user_id, background_tasks)

@router.get("/user-ids", response_model=List[int])
def get_all_user_ids(device: Device = Depends(require_signed_device_request), db: Session = Depends(get_db)):
    """
    Retrieves the complete set of user IDs currently existing in the cloud database.
    """
    users = db.query(User.user_id).all()
    return [u.user_id for u in users]


@router.post("/push-sync")
def trigger_push_sync(background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    """
    Admin / internal endpoint: immediately broadcasts a trigger-sync signal to all
    registered edge devices so they pull the latest cloud delta without waiting for
    their polling interval. Useful after bulk user updates or photo enrollments.
    """
    background_tasks.add_task(push_sync_to_all_edges)
    return {"status": "dispatched", "message": "Trigger-sync broadcast queued for all active edge devices"}
