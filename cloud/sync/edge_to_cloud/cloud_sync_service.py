# sync/edge_to_cloud/cloud_sync_service.py

import os
import sys
import base64
import binascii
import json
import logging
import datetime
import secrets
import uuid
from abc import ABC, abstractmethod
from typing import List, Dict, Any, Optional

# Add backend directory to sys.path to allow importing from app
backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "dashboard", "backend"))
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.models.models import AuthenticationLog, Device, User, SurveillanceLog
from app.core.private_storage import private_path, ALLOWED_IMAGE_EXTENSIONS
from app.core.device_auth import require_signed_device_request, bind_device_id
from sync.callback_security import validate_callback_host

# Setup logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("CloudUpstreamService")

# =====================================================================
# Pydantic Validation Schemas
# =====================================================================

class EdgeLogPayload(BaseModel):
    sync_key: Optional[str] = Field(None, description="Edge-generated idempotency key")
    user_id: Optional[int] = Field(None, description="Identity reference; null on failed or spoofed checks")
    device_id: str = Field(..., description="Device ID representing the hardware node uploading the log")
    auth_status: str = Field(..., description="Outcome classification: 'SUCCESS', 'FAILED', or 'SPOOFING'")
    confidence_score: Optional[float] = Field(None, description="Similarity index vector score")
    face_count: int = 1
    reason: Optional[str] = None
    spoofing_checked: bool = True
    spoofing_passed: Optional[bool] = None
    timestamp: str = Field(..., description="Timestamp of authentication attempt in ISO 8601 format")
    image_path: Optional[str] = None
    image_b64: Optional[str] = None
    image_filename: Optional[str] = None
    node_id: Optional[int] = None
    policy_version: Optional[str] = None
    decision_reason: Optional[str] = None
    correlation_id: Optional[str] = None

class IngestionRequest(BaseModel):
    logs: List[EdgeLogPayload]

class EdgeSurveillanceLogPayload(BaseModel):
    sync_key: Optional[str] = Field(None, description="Edge-generated idempotency key")
    user_id: Optional[int] = None
    device_id: str
    recognition_status: str = Field(..., description="Outcome classification: 'RECOGNIZED' or 'UNKNOWN'")
    confidence_score: Optional[float] = None
    matched_template: Optional[str] = None
    face_count: int = 1
    bbox: Optional[Any] = None
    timestamp: str
    image_path: Optional[str] = None
    image_b64: Optional[str] = None
    image_filename: Optional[str] = None

class SurveillanceIngestionRequest(BaseModel):
    logs: List[EdgeSurveillanceLogPayload]

class HeartbeatPayload(BaseModel):
    device_id: str
    device_name: str
    ip_address: str = Field(default="", description="Optional LAN IP address and port of the edge device listener")
    app_version: Optional[str] = None
    embedding_model: Optional[str] = None
    cached_users: Optional[int] = None
    pending_logs: Optional[int] = None
    last_sync_at: Optional[str] = None
    ws_connected: Optional[bool] = None
    device_utc_time: Optional[str] = None

# =====================================================================
# Abstract Design / Interface for Upstream Operations
# =====================================================================

class AbstractUpstreamHandler(ABC):
    """
    Abstract Interface mapping core database transaction rules.
    Decoupled from FastAPI/HTTP layer.
    """
    @abstractmethod
    def ingest_authentication_logs(self, db: Session, logs: List[EdgeLogPayload]) -> List[int]:
        pass

    @abstractmethod
    def ingest_surveillance_logs(self, db: Session, logs: List[EdgeSurveillanceLogPayload]) -> List[int]:
        pass

    @abstractmethod
    def register_heartbeat(self, db: Session, heartbeat: HeartbeatPayload) -> Dict[str, Any]:
        pass


# =====================================================================
# Concrete Implementation (SQLAlchemy Engine)
# =====================================================================

class SQLAlchemyUpstreamHandler(AbstractUpstreamHandler):
    """
    SQLAlchemy implementation executing relational database state updates.
    Ensures rollback-safe transaction loops for location tracking hooks.
    """

    def _update_user_last_known_location(
        self,
        db: Session,
        user_id: Optional[int],
        device_id: str,
        event_time: datetime.datetime,
        source: str,
    ) -> None:
        if user_id is None:
            return

        device_record = db.query(Device).filter(Device.device_id == device_id).first()
        if not device_record:
            logger.warning("Location Mutation Failed: Device %s not registered in cloud", device_id)
            return

        user_record = db.query(User).filter(User.user_id == user_id).first()
        if not user_record:
            logger.warning("Location Mutation Failed: User %s not found in database", user_id)
            return

        from sqlalchemy import update
        result = db.execute(
            update(User)
            .where(User.user_id == user_id)
            .where((User.last_seen.is_(None)) | (User.last_seen <= event_time))
            .values(last_known_location=device_record.node_id, last_seen=event_time)
        )
        if result.rowcount != 1:
            logger.info("Location Mutation Skipped: %s event for user %s was older than current last_seen", source, user_id)
            return
        logger.info(
            "Location Mutation: User %s last_known_location updated to Node %s from %s",
            user_id,
            device_record.node_id,
            source,
        )

    def ingest_authentication_logs(self, db: Session, logs: List[EdgeLogPayload]) -> List[int]:
        """
        Processes a batch of logs.
        Wraps log insertion and global user state mutation in a database transaction block per log.
        Returns a list of successfully ingested log identifiers.
        """
        processed_indices = []

        for idx, log in enumerate(logs):
            # Start nested checkpoint/transaction block for each log
            # to prevent one bad log entry from failing the entire batch
            try:
                with db.begin_nested():
                    sync_key = self._sync_key(log.sync_key)
                    existing = db.query(AuthenticationLog).filter(AuthenticationLog.sync_key == sync_key).first()
                    if existing:
                        processed_indices.append(idx)
                        continue

                    # 1. Append log to cloud authentication_logs
                    parsed_time = self._parse_timestamp(log.timestamp)
                    saved_object_key = self._persist_auth_log_image(log, sync_key)
                    db_log = AuthenticationLog(
                        sync_key=sync_key,
                        user_id=log.user_id,
                        device_id=log.device_id,
                        auth_status=log.auth_status,
                        confidence_score=log.confidence_score,
                        face_count=log.face_count,
                        reason=log.reason,
                        spoofing_checked=log.spoofing_checked,
                        spoofing_passed=log.spoofing_passed,
                        timestamp=parsed_time,
                        image_path=saved_object_key,
                        node_id=log.node_id,
                        policy_version=log.policy_version,
                        decision_reason=log.decision_reason,
                        correlation_id=log.correlation_id,
                    )
                    db.add(db_log)
                    db.flush() # Flushes so we trigger constraints and auto-increment

                    if log.auth_status.upper() == "SUCCESS" and log.user_id is not None:
                        self._update_user_last_known_location(
                            db,
                            user_id=log.user_id,
                            device_id=log.device_id,
                            event_time=parsed_time,
                            source="access_control",
                        )

                processed_indices.append(idx)
            except Exception as e:
                logger.error(f"Failed to ingest log entry {idx} (device: {log.device_id}): {str(e)}")
                # Continue processing other logs in the batch
        
        # Finally commit the parent transaction
        try:
            db.commit()
        except Exception as e:
            db.rollback()
            logger.error(f"Global commit failure during log ingestion: {str(e)}")
            raise HTTPException(status_code=500, detail="Database failure committing transactions")

        return processed_indices

    def ingest_surveillance_logs(self, db: Session, logs: List[EdgeSurveillanceLogPayload]) -> List[int]:
        processed_indices = []

        for idx, log in enumerate(logs):
            saved_object_key: Optional[str] = None
            try:
                with db.begin_nested():
                    sync_key = self._sync_key(log.sync_key)
                    existing = db.query(SurveillanceLog).filter(SurveillanceLog.sync_key == sync_key).first()
                    if existing:
                        processed_indices.append(idx)
                        continue

                    parsed_time = self._parse_timestamp(log.timestamp)
                    db_log = SurveillanceLog(
                        sync_key=sync_key,
                        user_id=log.user_id,
                        device_id=log.device_id,
                        recognition_status=log.recognition_status.upper(),
                        confidence_score=log.confidence_score,
                        matched_template=log.matched_template,
                        face_count=log.face_count,
                        bbox=log.bbox,
                        timestamp=parsed_time,
                        image_path=log.image_path,
                    )
                    db.add(db_log)
                    db.flush()

                    if log.recognition_status.upper() == "RECOGNIZED" and log.user_id is not None:
                        self._update_user_last_known_location(
                            db,
                            user_id=log.user_id,
                            device_id=log.device_id,
                            event_time=parsed_time,
                            source="surveillance",
                        )

                    saved_object_key = self._save_surveillance_image(sync_key, log)
                    if saved_object_key:
                        db_log.image_path = saved_object_key
                        db.flush()

                processed_indices.append(idx)
            except Exception as e:
                if saved_object_key:
                    try:
                        private_path("surveillance", saved_object_key).unlink(missing_ok=True)
                    except Exception:
                        pass
                logger.error(f"Failed to ingest surveillance log entry {idx} (device: {log.device_id}): {str(e)}")

        try:
            db.commit()
        except Exception as e:
            db.rollback()
            logger.error(f"Global commit failure during surveillance log ingestion: {str(e)}")
            raise HTTPException(status_code=500, detail="Database failure committing surveillance transactions")

        return processed_indices

    @staticmethod
    def _sync_key(value: Optional[str]) -> str:
        return value or uuid.uuid4().hex[:26]

    @staticmethod
    def _parse_timestamp(value: str) -> datetime.datetime:
        parsed = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            return parsed.astimezone(datetime.timezone.utc).replace(tzinfo=None)
        return parsed

    @staticmethod
    def _persist_auth_log_image(log: EdgeLogPayload, sync_key: str) -> Optional[str]:
        if not log.image_b64:
            return None
        try:
            image_bytes = base64.b64decode(log.image_b64, validate=True)
        except (binascii.Error, ValueError):
            logger.warning("Skipping invalid auth log image payload for sync key %s", sync_key)
            return None
        if len(image_bytes) > 10 * 1024 * 1024:
            logger.warning("Skipping oversized auth log image payload for sync key %s", sync_key)
            return None
        ext = os.path.splitext(log.image_filename or "")[1].lower()
        if ext not in {".jpg", ".jpeg", ".png"}:
            ext = ".jpg"
        object_key = f"{datetime.datetime.utcnow():%Y%m%d}/{sync_key}{ext}"
        file_path = private_path("auth_logs", object_key)
        file_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = file_path.with_name(f".{file_path.name}.{secrets.token_hex(6)}.tmp")
        try:
            with temp_path.open("xb") as out:
                out.write(image_bytes)
                out.flush()
                os.fsync(out.fileno())
            temp_path.replace(file_path)
        except Exception:
            temp_path.unlink(missing_ok=True)
            raise
        return object_key

    @staticmethod
    def _save_surveillance_image(sync_key: str, log: EdgeSurveillanceLogPayload) -> Optional[str]:
        if not log.image_b64:
            return None

        try:
            image_bytes = base64.b64decode(log.image_b64, validate=True)
        except (binascii.Error, ValueError):
            logger.warning("Skipping invalid surveillance image payload for sync key %s", sync_key)
            return None

        if len(image_bytes) > 10 * 1024 * 1024:
            logger.warning("Skipping oversized surveillance image payload for sync key %s", sync_key)
            return None

        ext = os.path.splitext(log.image_filename or "")[1].lower()
        if ext not in {".jpg", ".jpeg", ".png"}:
            ext = ".jpg"
        object_key = f"{datetime.datetime.utcnow():%Y%m%d}/{sync_key}{ext}"
        file_path = private_path("surveillance", object_key)
        file_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = file_path.with_name(f".{file_path.name}.{secrets.token_hex(6)}.tmp")
        try:
            with temp_path.open("xb") as out:
                out.write(image_bytes)
                out.flush()
                os.fsync(out.fileno())
            temp_path.replace(file_path)
        except Exception:
            temp_path.unlink(missing_ok=True)
            raise
        return object_key

    def register_heartbeat(self, db: Session, hb: HeartbeatPayload) -> Dict[str, Any]:
        """
        Registers keep-alive signal. Updates IP and last heartbeat.
        """
        device = db.query(Device).filter(Device.device_id == hb.device_id).first()
        if not device:
            raise HTTPException(status_code=403, detail="Device is not administratively provisioned")
        else:
            # Heartbeats prove liveness only; they cannot select a callback.
            if not device.callback_url and device.ip_address:
                try:
                    device.callback_url = validate_callback_host(device.ip_address)
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail="Device callback is not securely provisioned") from exc
            now_utc = datetime.datetime.now(datetime.timezone.utc)
            device.last_heartbeat = datetime.datetime.utcnow()
            device.is_active = True

            telemetry: Dict[str, Any] = {}
            if device.telemetry_json:
                try:
                    telemetry = json.loads(device.telemetry_json)
                except Exception:
                    telemetry = {}
            for field_name in ("app_version", "embedding_model", "cached_users", "pending_logs", "last_sync_at", "ws_connected"):
                val = getattr(hb, field_name, None)
                if val is not None:
                    telemetry[field_name] = val
            if hb.device_utc_time:
                try:
                    parsed = datetime.datetime.fromisoformat(hb.device_utc_time.replace("Z", "+00:00"))
                    if parsed.tzinfo is None:
                        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
                    telemetry["clock_skew_seconds"] = round(abs((now_utc - parsed).total_seconds()), 1)
                except Exception:
                    pass
            telemetry["reported_at"] = now_utc.isoformat()
            device.telemetry_json = json.dumps(telemetry)
            logger.debug(f"Heartbeat received from device: {hb.device_id}")
            
        try:
            db.commit()
        except Exception as e:
            db.rollback()
            logger.error(f"Failed to register heartbeat for device {hb.device_id}: {str(e)}")
            raise HTTPException(status_code=500, detail="Database error committing heartbeat")
            
        return {
            "status": "alive",
            "device_id": hb.device_id,
            "timestamp": datetime.datetime.utcnow().isoformat(),
            "server_utc_time": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }


# =====================================================================
# FastAPI Router Mounting
# =====================================================================

router = APIRouter(prefix="/sync/upstream", tags=["Database Synchronization - Upstream"])
handler: AbstractUpstreamHandler = SQLAlchemyUpstreamHandler()

@router.post("/logs")
def ingest_logs(req: IngestionRequest, device: Device = Depends(require_signed_device_request), db: Session = Depends(get_db)):
    """
    Ingestion streaming endpoint for offline-buffered authentication logs.
    Includes location mutation hooks and transactional confirmation.
    """
    if len(req.logs) > 500:
        raise HTTPException(status_code=413, detail="Too many log records")
    for log in req.logs:
        bind_device_id(log.device_id, device)
        log.device_id = device.device_id
        if log.auth_status.upper() not in {"SUCCESS", "FAILED", "SPOOFING"} or log.face_count < 0 or log.face_count > 10:
            raise HTTPException(status_code=422, detail="Invalid authentication log")
        if log.user_id is not None and not db.query(User.user_id).filter(User.user_id == log.user_id).first():
            raise HTTPException(status_code=422, detail="Invalid authentication log")
    success_indices = handler.ingest_authentication_logs(db, req.logs)

    try:
        from app.services.security_alerts import security_alert_manager
        security_alert_manager.process_auth_logs(
            device_id=device.device_id,
            device_name=device.device_name or device.device_id,
            logs=req.logs,
        )
    except Exception:
        logger.debug("Security alert hook skipped", exc_info=True)
    
    # Return verification handshake confirmation. 
    # If all logs in batch succeeded, return indices array.
    return {
        "status": "processed",
        "processed_count": len(success_indices),
        "successful_indices": success_indices
    }

@router.post("/surveillance-logs")
def ingest_surveillance_logs(req: SurveillanceIngestionRequest, device: Device = Depends(require_signed_device_request), db: Session = Depends(get_db)):
    """
    Ingestion endpoint for offline-buffered surveillance detections and snapshots.
    """
    if len(req.logs) > 500:
        raise HTTPException(status_code=413, detail="Too many log records")
    for log in req.logs:
        bind_device_id(log.device_id, device)
        log.device_id = device.device_id
        if log.recognition_status.upper() not in {"RECOGNIZED", "UNKNOWN"} or log.face_count < 0 or log.face_count > 50:
            raise HTTPException(status_code=422, detail="Invalid surveillance log")
        if log.user_id is not None and not db.query(User.user_id).filter(User.user_id == log.user_id).first():
            raise HTTPException(status_code=422, detail="Invalid surveillance log")
    success_indices = handler.ingest_surveillance_logs(db, req.logs)
    try:
        from app.services.security_alerts import security_alert_manager
        security_alert_manager.process_surveillance_logs(
            db,
            device_id=device.device_id,
            device_name=device.device_name or device.device_id,
            logs=req.logs,
        )
    except Exception:
        logger.debug("Surveillance watchlist alert hook skipped", exc_info=True)
    return {
        "status": "processed",
        "processed_count": len(success_indices),
        "successful_indices": success_indices
    }

@router.post("/heartbeat")
def heartbeat(payload: HeartbeatPayload, device: Device = Depends(require_signed_device_request), db: Session = Depends(get_db)):
    """
    Periodic keep-alive API endpoint to evaluate active LAN status.
    """
    bind_device_id(payload.device_id, device)
    return handler.register_heartbeat(db, payload)


class EdgeSecurityEventRequest(BaseModel):
    event_type: str = Field(..., min_length=3, max_length=64)
    details: Dict[str, Any] = Field(default_factory=dict)


@router.post("/security-event")
def ingest_edge_security_event(
    payload: EdgeSecurityEventRequest,
    device: Device = Depends(require_signed_device_request),
):
    """Ingest a real-time hardware alarm (DOOR_FORCED_OPEN, DOOR_HELD_OPEN, ENCLOSURE_TAMPER) from an edge device."""
    event_type = payload.event_type.strip().upper()
    allowed_events = {
        "DOOR_FORCED_OPEN": ("CRITICAL", "Door Forced Open"),
        "DOOR_HELD_OPEN": ("HIGH", "Door Held Open"),
        "ENCLOSURE_TAMPER": ("CRITICAL", "Enclosure Tamper Detected"),
    }
    if event_type not in allowed_events:
        raise HTTPException(status_code=422, detail=f"Unsupported security event type: {event_type}")

    severity, label = allowed_events[event_type]
    from app.services.security_alerts import security_alert_manager

    device_name = device.device_name or device.device_id
    alert = security_alert_manager.emit(
        event_type=event_type,
        severity=severity,
        title=f"{label}: {device_name}",
        message=f"Hardware sensor reported {event_type} at {device_name} ({device.device_id}).",
        device_id=device.device_id,
        device_name=device_name,
        metadata=payload.details,
    )
    return {
        "accepted": True,
        "event_type": event_type,
        "alert_id": alert.alert_id if alert else None,
        "deduplicated": alert is None,
    }
