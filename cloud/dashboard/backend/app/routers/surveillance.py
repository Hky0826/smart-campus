"""Surveillance Operations Center API router.

Provides:
- Multi-camera fleet listing separated by category (SURVEILLANCE vs ACCESS_CONTROL)
- Authenticated WebSocket live video + on-screen identity relay
- User footage search with exact timestamp auto-seek offsets & cross-camera journey
- Per-camera 24-hour activity timeline and sighting history
- HTTP Range (206 Partial Content) MP4 video streaming, thumbnails, bookmarks & audited downloads
- Surveillance Watchlist CRUD and 90-day clip retention purge (preserving bookmarked evidence)
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect, status
from fastapi.responses import FileResponse, StreamingResponse
import jwt
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload, selectinload

from app.core.audit import record_audit
from app.core.config import settings
from app.core.database import SessionLocal, get_db
from app.core.private_storage import safe_existing_path
from app.core.security import (
    extract_request_token,
    resolve_admin_session,
    verify_super_admin,
    verify_system_admin,
)
from app.models.models import (
    Admin,
    Building,
    Device,
    Floorplan,
    JWTSession,
    Node,
    SurveillanceClip,
    SurveillanceClipAppearance,
    SurveillanceLog,
    SurveillanceWatchlist,
    User,
)
from app.services.surveillance_hub import surveillance_live_hub

router = APIRouter(prefix="/surveillance", tags=["Surveillance Operations Center"])
logger = logging.getLogger(__name__)


def _camera_category(device_type: Optional[str]) -> str:
    dtype = str(device_type or "").strip().upper()
    if dtype == "SURVEILLANCE_CAM":
        return "SURVEILLANCE"
    if dtype == "SURVEILLANCE_HUB":
        return "HUB"
    return "ACCESS_CONTROL"


def _parse_iso_dt(value: Optional[str]) -> Optional[dt.datetime]:
    if not value:
        return None
    cleaned = value.strip().replace("Z", "")
    try:
        parsed = dt.datetime.fromisoformat(cleaned)
        return parsed.replace(tzinfo=None)
    except ValueError:
        return None


def _is_ws_connected(device_id: str) -> bool:
    try:
        from sync.cloud_to_edge.cloud_sync_service import is_device_ws_connected
        return bool(is_device_ws_connected(device_id))
    except Exception:
        return False


def _serialize_clip(
    clip: SurveillanceClip,
    *,
    matched_user_id: Optional[int] = None,
    unknown_only: bool = False,
) -> Dict[str, Any]:
    appearances_out = []
    matched_offset: Optional[float] = None
    matched_last: Optional[float] = None
    matched_conf: Optional[float] = None

    for app_row in clip.appearances or []:
        u = app_row.user
        entry = {
            "appearance_id": app_row.appearance_id,
            "user_id": app_row.user_id,
            "full_name": u.full_name if u else ("Unknown Person" if app_row.user_id is None else f"User #{app_row.user_id}"),
            "email": u.email if u else None,
            "track_id": app_row.track_id,
            "recognition_status": app_row.recognition_status,
            "first_seen_offset_sec": round(float(app_row.first_seen_offset_sec or 0.0), 2),
            "last_seen_offset_sec": round(float(app_row.last_seen_offset_sec or 0.0), 2),
            "max_confidence": round(float(app_row.max_confidence), 3) if app_row.max_confidence is not None else None,
        }
        appearances_out.append(entry)

        if matched_user_id is not None and app_row.user_id == matched_user_id:
            if matched_offset is None or entry["first_seen_offset_sec"] < matched_offset:
                matched_offset = entry["first_seen_offset_sec"]
            if matched_last is None or entry["last_seen_offset_sec"] > matched_last:
                matched_last = entry["last_seen_offset_sec"]
            if entry["max_confidence"] is not None:
                matched_conf = max(matched_conf or 0.0, entry["max_confidence"])
        elif unknown_only and app_row.recognition_status == "UNKNOWN":
            if matched_offset is None or entry["first_seen_offset_sec"] < matched_offset:
                matched_offset = entry["first_seen_offset_sec"]

    dev = clip.device
    return {
        "clip_id": clip.clip_id,
        "sync_key": clip.sync_key,
        "device_id": clip.device_id,
        "device_name": dev.device_name if dev else clip.device_id,
        "device_type": dev.device_type if dev else "SURVEILLANCE_CAM",
        "camera_category": _camera_category(dev.device_type if dev else None),
        "start_time": clip.start_time.isoformat() + "Z",
        "end_time": clip.end_time.isoformat() + "Z",
        "duration_seconds": round(float(clip.duration_seconds or 0.0), 2),
        "file_size_bytes": int(clip.file_size_bytes or 0),
        "fps": float(clip.fps or 10.0),
        "resolution": clip.resolution,
        "person_count": int(clip.person_count or 0),
        "recognized_count": int(clip.recognized_count or 0),
        "has_unknown": bool(clip.has_unknown),
        "has_watchlist_hit": bool(clip.has_watchlist_hit),
        "trigger_type": clip.trigger_type,
        "is_bookmarked": bool(clip.is_bookmarked),
        "bookmark_note": clip.bookmark_note,
        "retention_expires_at": (clip.retention_expires_at.isoformat() + "Z") if clip.retention_expires_at else None,
        "matched_offset_sec": matched_offset if matched_offset is not None else 0.0,
        "matched_last_seen_sec": matched_last,
        "matched_confidence": matched_conf,
        "appearances": appearances_out,
        "stream_url": f"/api/surveillance/clips/{clip.clip_id}/stream",
        "thumbnail_url": f"/api/surveillance/clips/{clip.clip_id}/thumbnail" if clip.thumbnail_path else None,
        "download_url": f"/api/surveillance/clips/{clip.clip_id}/download",
    }


def _authenticate_admin_websocket(websocket: WebSocket) -> Optional[Admin]:
    token = extract_request_token(websocket, settings.ACCESS_COOKIE_NAME)
    if not token:
        return None
    db = SessionLocal()
    try:
        _admin_id, _session, admin = resolve_admin_session(token, db, verify_exp=True, load_admin=True)
        if not admin or admin.admin_type not in {"SUPER_ADMIN", "SYSTEM_ADMIN"}:
            return None
        return admin
    except HTTPException:
        return None
    finally:
        db.close()


# ==========================================
# LIVE CAMERAS & WEBSOCKET RELAY
# ==========================================

@router.get("/cameras")
def list_surveillance_cameras(
    category: str = Query("ALL", description="ALL | SURVEILLANCE | ACCESS_CONTROL"),
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    """List all camera-capable devices separated by SURVEILLANCE vs ACCESS_CONTROL category, plus SURVEILLANCE_HUB processors."""
    from app.core.device_auth import decrypt_device_secret, mask_stream_source

    devices = (
        db.query(Device)
        .options(
            joinedload(Device.node)
            .joinedload(Node.floorplan)
            .joinedload(Floorplan.building),
            joinedload(Device.parent_device),
            selectinload(Device.managed_cameras),
        )
        .order_by(Device.device_type.desc(), Device.device_name.asc())
        .all()
    )

    clip_stats = {
        row[0]: {"clip_count": int(row[1] or 0), "storage_bytes": int(row[2] or 0), "last_clip_at": row[3]}
        for row in db.query(
            SurveillanceClip.device_id,
            func.count(SurveillanceClip.clip_id),
            func.coalesce(func.sum(SurveillanceClip.file_size_bytes), 0),
            func.max(SurveillanceClip.start_time),
        )
        .group_by(SurveillanceClip.device_id)
        .all()
    }

    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    cat_filter = (category or "ALL").strip().upper()
    cameras = []
    surveillance_hubs = []
    for d in devices:
        cat = _camera_category(d.device_type)
        ws_conn = _is_ws_connected(d.device_id)
        is_online = ws_conn or bool(d.last_heartbeat and (now - d.last_heartbeat).total_seconds() < 180)
        node = d.node
        fp = node.floorplan if node else None
        bldg = fp.building if fp else None

        if cat == "HUB":
            telemetry = None
            if d.telemetry_json:
                try:
                    telemetry = json.loads(d.telemetry_json)
                except Exception:
                    telemetry = None
            managed = [c for c in (d.managed_cameras or []) if c.is_active]
            surveillance_hubs.append(
                {
                    "device_id": d.device_id,
                    "device_name": d.device_name,
                    "device_type": d.device_type,
                    "node_id": d.node_id,
                    "room_label": node.room_label if node else None,
                    "floor_level": fp.floor_level if fp else None,
                    "building_name": bldg.building_name if bldg else None,
                    "ip_address": d.ip_address,
                    "is_online": is_online,
                    "ws_connected": ws_conn,
                    "last_heartbeat": (d.last_heartbeat.isoformat() + "Z") if d.last_heartbeat else None,
                    "managed_camera_count": len(managed),
                    "managed_camera_ids": [c.device_id for c in managed],
                    "telemetry": telemetry,
                }
            )
            continue

        if cat_filter in {"SURVEILLANCE", "ACCESS_CONTROL"} and cat != cat_filter:
            continue

        stats = clip_stats.get(d.device_id, {"clip_count": 0, "storage_bytes": 0, "last_clip_at": None})
        live_state = surveillance_live_hub.get_camera_live_state(d.device_id)
        parent = d.parent_device
        masked_src = None
        if d.stream_source_ciphertext:
            try:
                masked_src = mask_stream_source(decrypt_device_secret(d.stream_source_ciphertext))
            except Exception:
                masked_src = "***"

        cameras.append(
            {
                "device_id": d.device_id,
                "device_name": d.device_name,
                "device_type": d.device_type,
                "camera_category": cat,
                "processing_mode": "HUB" if d.parent_device_id else "STANDALONE",
                "parent_device_id": d.parent_device_id,
                "parent_device_name": parent.device_name if parent else None,
                "has_stream_source": bool(d.stream_source_ciphertext),
                "stream_source_masked": masked_src,
                "node_id": d.node_id,
                "room_label": node.room_label if node else None,
                "floor_level": fp.floor_level if fp else None,
                "building_name": bldg.building_name if bldg else None,
                "is_online": is_online,
                "ws_connected": ws_conn,
                "last_heartbeat": (d.last_heartbeat.isoformat() + "Z") if d.last_heartbeat else None,
                "clip_count": stats["clip_count"],
                "storage_bytes": stats["storage_bytes"],
                "last_clip_at": (stats["last_clip_at"].isoformat() + "Z") if stats["last_clip_at"] else None,
                "live": live_state,
            }
        )

    surveillance_cams = [c for c in cameras if c["camera_category"] == "SURVEILLANCE"]
    access_control_cams = [c for c in cameras if c["camera_category"] == "ACCESS_CONTROL"]

    return {
        "cameras": cameras,
        "surveillance_cameras": surveillance_cams,
        "access_control_cameras": access_control_cams,
        "surveillance_hubs": surveillance_hubs,
        "summary": {
            "total": len(cameras),
            "online": sum(1 for c in cameras if c["is_online"]),
            "surveillance_count": len(surveillance_cams),
            "access_control_count": len(access_control_cams),
            "hub_count": len(surveillance_hubs),
            "hubs_online": sum(1 for h in surveillance_hubs if h["is_online"]),
            "total_on_screen": sum(c["live"]["person_count"] for c in cameras),
        },
    }


@router.websocket("/ws/live")
async def surveillance_live_websocket(websocket: WebSocket):
    """Authenticated admin WebSocket for real-time multi-camera video frames & on-screen detections."""
    admin = _authenticate_admin_websocket(websocket)
    if admin is None:
        await websocket.close(code=4401)
        return

    await websocket.accept()
    try:
        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            action = str(msg.get("action") or "").strip().lower()
            if action == "subscribe":
                device_ids = msg.get("device_ids") or []
                fps = max(1.0, min(10.0, float(msg.get("fps") or 5.0)))
                width = max(320, min(1280, int(msg.get("width") or 640)))
                surveillance_live_hub.subscribe(websocket, device_ids, fps=fps, width=width)
                # Send cached latest frame immediately if available
                for did in device_ids:
                    latest = surveillance_live_hub.get_latest_packet(str(did))
                    if latest:
                        await websocket.send_json(latest)
            elif action == "ping":
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.debug("Surveillance live WS closed: %s", exc)
    finally:
        surveillance_live_hub.unsubscribe_all(websocket)


class ManualRecordRequest(BaseModel):
    duration_seconds: int = Field(default=30, ge=5, le=120)


@router.post("/cameras/{device_id}/record")
def trigger_manual_recording(
    device_id: str,
    body: ManualRecordRequest,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    """Trigger an immediate manual evidence clip recording on a connected camera."""
    device = db.query(Device).filter_by(device_id=device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Camera device not found")

    from sync.cloud_to_edge.cloud_sync_service import push_stream_control_to_edge

    sent = push_stream_control_to_edge(
        device_id,
        "manual_record",
        {"duration_seconds": body.duration_seconds},
    )
    record_audit(
        db,
        actor_user_id=current_admin.user_id,
        action="surveillance_manual_record",
        target_type="device",
        target_id=device_id,
        result="success" if sent else "offline",
        details={"duration_seconds": body.duration_seconds},
    )
    db.commit()
    return {
        "dispatched": sent,
        "device_id": device_id,
        "duration_seconds": body.duration_seconds,
        "detail": (
            f"Manual recording ({body.duration_seconds}s) started on {device.device_name}."
            if sent
            else f"{device.device_name} is currently offline (WebSocket not connected)."
        ),
    }


# ==========================================
# USER FOOTAGE SEARCH & CROSS-CAMERA JOURNEY
# ==========================================

@router.get("/search/footage")
def search_user_footage(
    user_id: Optional[int] = Query(None),
    unknown_only: bool = Query(False),
    device_id: Optional[str] = Query(None),
    camera_category: str = Query("ALL"),
    start_time: Optional[str] = Query(None),
    end_time: Optional[str] = Query(None),
    bookmarked_only: bool = Query(False),
    watchlist_only: bool = Query(False),
    page: int = Query(1, ge=1),
    page_size: int = Query(12, ge=1, le=50),
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    """Search recorded footage by user (or unknown persons) within a time window with cross-camera journey."""
    query = db.query(SurveillanceClip).options(
        joinedload(SurveillanceClip.device),
        selectinload(SurveillanceClip.appearances).joinedload(SurveillanceClipAppearance.user),
    )

    if user_id is not None:
        query = query.join(SurveillanceClipAppearance, SurveillanceClip.clip_id == SurveillanceClipAppearance.clip_id).filter(
            SurveillanceClipAppearance.user_id == user_id
        )
    elif unknown_only:
        query = query.filter(SurveillanceClip.has_unknown.is_(True))

    if device_id:
        query = query.filter(SurveillanceClip.device_id == device_id)

    cat = (camera_category or "ALL").strip().upper()
    if cat == "SURVEILLANCE":
        query = query.join(Device, SurveillanceClip.device_id == Device.device_id).filter(Device.device_type == "SURVEILLANCE_CAM")
    elif cat == "ACCESS_CONTROL":
        query = query.join(Device, SurveillanceClip.device_id == Device.device_id).filter(Device.device_type.notin_(["SURVEILLANCE_CAM", "SURVEILLANCE_HUB"]))

    dt_start = _parse_iso_dt(start_time)
    dt_end = _parse_iso_dt(end_time)
    if dt_start is not None:
        query = query.filter(SurveillanceClip.end_time >= dt_start)
    if dt_end is not None:
        query = query.filter(SurveillanceClip.start_time <= dt_end)

    if bookmarked_only:
        query = query.filter(SurveillanceClip.is_bookmarked.is_(True))
    if watchlist_only:
        query = query.filter(SurveillanceClip.has_watchlist_hit.is_(True))

    query = query.distinct()
    total = query.count()
    total_pages = max(1, (total + page_size - 1) // page_size)
    safe_page = min(page, total_pages)

    clips = (
        query.order_by(SurveillanceClip.start_time.desc())
        .offset((safe_page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    serialized = [_serialize_clip(c, matched_user_id=user_id, unknown_only=unknown_only) for c in clips]

    # Live detections from connected cameras (both Surveillance & Access Control gates,
    # which may not record MP4 clips)
    live_matches = []
    if not bookmarked_only and not watchlist_only:
        dev_query = (
            db.query(Device)
            .options(joinedload(Device.node).joinedload(Node.floorplan).joinedload(Floorplan.building))
            .filter(Device.is_active == True, Device.device_type != "SURVEILLANCE_HUB")
        )
        if device_id:
            dev_query = dev_query.filter(Device.device_id == device_id)
        if cat == "SURVEILLANCE":
            dev_query = dev_query.filter(Device.device_type == "SURVEILLANCE_CAM")
        elif cat == "ACCESS_CONTROL":
            dev_query = dev_query.filter(Device.device_type.notin_(["SURVEILLANCE_CAM", "SURVEILLANCE_HUB"]))

        online_cutoff = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - dt.timedelta(seconds=90)
        for d in dev_query.order_by(Device.device_name.asc()).all():
            live_state = surveillance_live_hub.get_camera_live_state(d.device_id)
            ws_connected = _is_ws_connected(d.device_id)
            heartbeat_online = bool(d.last_heartbeat and d.last_heartbeat >= online_cutoff)
            is_online = bool(live_state.get("stream_online") or ws_connected or heartbeat_online)
            on_screen = live_state.get("on_screen") or []

            if user_id is not None:
                matched = [p for p in on_screen if p.get("user_id") == user_id]
                if not matched:
                    continue
            elif unknown_only:
                matched = [
                    p
                    for p in on_screen
                    if p.get("user_id") is None or p.get("recognition_status") == "UNKNOWN"
                ]
                if not matched:
                    continue
            else:
                matched = list(on_screen)
                if not is_online and not matched:
                    continue

            node = d.node
            floorplan = node.floorplan if node is not None else None
            building = floorplan.building if floorplan is not None else None
            live_matches.append(
                {
                    "device_id": d.device_id,
                    "device_name": d.device_name,
                    "camera_category": _camera_category(d.device_type),
                    "is_online": is_online,
                    "person_count": int(live_state.get("person_count") or 0),
                    "matched_detections": matched,
                    "updated_at": live_state.get("updated_at"),
                    "node_id": d.node_id,
                    "room_label": node.room_label if node is not None else None,
                    "floor_level": floorplan.floor_level if floorplan is not None else None,
                    "building_name": building.building_name if building is not None else None,
                }
            )

    # Build chronological cross-camera journey (oldest -> newest) for the matched results
    journey = []
    for item in reversed(serialized):
        seen_at_dt = _parse_iso_dt(item["start_time"])
        if seen_at_dt is not None:
            seen_at_dt = seen_at_dt + dt.timedelta(seconds=float(item["matched_offset_sec"] or 0.0))
        journey.append(
            {
                "clip_id": item["clip_id"],
                "device_id": item["device_id"],
                "device_name": item["device_name"],
                "camera_category": item["camera_category"],
                "seen_at": (seen_at_dt.isoformat() + "Z") if seen_at_dt else item["start_time"],
                "offset_sec": item["matched_offset_sec"],
                "confidence": item["matched_confidence"],
                "has_watchlist_hit": item["has_watchlist_hit"],
            }
        )

    return {
        "items": serialized,
        "live_matches": live_matches,
        "journey": journey,
        "total": total,
        "page": safe_page,
        "page_size": page_size,
        "total_pages": total_pages,
    }


# ==========================================
# CAMERA 24H HISTORY & ACTIVITY TIMELINE
# ==========================================

@router.get("/cameras/{device_id}/timeline")
def get_camera_timeline(
    device_id: str,
    date: Optional[str] = Query(None, description="YYYY-MM-DD (UTC); defaults to today"),
    hour: Optional[int] = Query(None, ge=0, le=23),
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    """Return 24-hour activity buckets plus clips and sighting snapshots for a specific camera & date."""
    device = db.query(Device).filter_by(device_id=device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Camera device not found")

    try:
        day_dt = dt.datetime.strptime(date, "%Y-%m-%d") if date else dt.datetime.now(dt.timezone.utc).replace(tzinfo=None).replace(hour=0, minute=0, second=0, microsecond=0)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid date format; expected YYYY-MM-DD") from exc

    day_start = day_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    day_end = day_start + dt.timedelta(days=1)

    day_clips = (
        db.query(SurveillanceClip)
        .options(
            joinedload(SurveillanceClip.device),
            selectinload(SurveillanceClip.appearances).joinedload(SurveillanceClipAppearance.user),
        )
        .filter(
            SurveillanceClip.device_id == device_id,
            SurveillanceClip.start_time >= day_start,
            SurveillanceClip.start_time < day_end,
        )
        .order_by(SurveillanceClip.start_time.desc())
        .all()
    )

    hours = [
        {
            "hour": h,
            "label": f"{h:02d}:00",
            "clip_count": 0,
            "recognized_count": 0,
            "unknown_count": 0,
            "watchlist_count": 0,
            "duration_seconds": 0.0,
        }
        for h in range(24)
    ]

    for c in day_clips:
        h_idx = c.start_time.hour
        bucket = hours[h_idx]
        bucket["clip_count"] += 1
        bucket["recognized_count"] += int(c.recognized_count or 0)
        if c.has_unknown:
            bucket["unknown_count"] += 1
        if c.has_watchlist_hit:
            bucket["watchlist_count"] += 1
        bucket["duration_seconds"] = round(bucket["duration_seconds"] + float(c.duration_seconds or 0.0), 1)

    filtered_clips = [c for c in day_clips if hour is None or c.start_time.hour == hour]

    # Sighting snapshot logs for this camera & day/hour
    sighting_q = (
        db.query(SurveillanceLog)
        .options(joinedload(SurveillanceLog.user))
        .filter(
            SurveillanceLog.device_id == device_id,
            SurveillanceLog.timestamp >= (day_start + dt.timedelta(hours=hour) if hour is not None else day_start),
            SurveillanceLog.timestamp < (day_start + dt.timedelta(hours=hour + 1) if hour is not None else day_end),
        )
        .order_by(SurveillanceLog.timestamp.desc())
        .limit(100)
        .all()
    )

    sightings = [
        {
            "log_id": s.log_id,
            "user_id": s.user_id,
            "full_name": s.user.full_name if s.user else "Unknown Person",
            "email": s.user.email if s.user else None,
            "recognition_status": s.recognition_status,
            "confidence_score": round(float(s.confidence_score), 3) if s.confidence_score is not None else None,
            "face_count": s.face_count,
            "timestamp": s.timestamp.isoformat() + "Z",
            "image_url": f"/api/infra/surveillance-logs/{s.log_id}/image" if s.image_path else None,
        }
        for s in sighting_q
    ]

    return {
        "device_id": device.device_id,
        "device_name": device.device_name,
        "camera_category": _camera_category(device.device_type),
        "date": day_start.strftime("%Y-%m-%d"),
        "hour": hour,
        "hours": hours,
        "clips": [_serialize_clip(c) for c in filtered_clips],
        "sightings": sightings,
    }


# ==========================================
# VIDEO RANGE STREAMING, THUMBNAILS, BOOKMARKS & DOWNLOADS
# ==========================================

@router.get("/clips/{clip_id}/stream")
def stream_surveillance_clip(
    clip_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    """Stream an MP4 surveillance clip with HTTP Range (206 Partial Content) support for browser scrubbing."""
    clip = db.query(SurveillanceClip).filter_by(clip_id=clip_id).first()
    if not clip:
        raise HTTPException(status_code=404, detail="Surveillance clip not found")
    file_path = safe_existing_path("surveillance_clips", clip.file_path)
    if not file_path:
        raise HTTPException(status_code=404, detail="Video file is missing from storage")

    file_size = file_path.stat().st_size
    range_header = request.headers.get("range")
    start = 0
    end = file_size - 1
    status_code = 200

    if range_header:
        match = re.match(r"bytes=(\d+)-(\d*)", range_header.strip())
        if match:
            start = int(match.group(1))
            if match.group(2):
                end = min(int(match.group(2)), file_size - 1)
            if start >= file_size or start > end:
                raise HTTPException(status_code=416, detail="Requested Range Not Satisfiable")
            status_code = 206

    chunk_len = end - start + 1

    def _iter_file():
        with open(file_path, "rb") as f:
            f.seek(start)
            remaining = chunk_len
            while remaining > 0:
                chunk = f.read(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(chunk_len),
        "Cache-Control": "private, max-age=300",
    }
    if status_code == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"

    return StreamingResponse(
        _iter_file(),
        status_code=status_code,
        media_type="video/mp4",
        headers=headers,
    )


@router.get("/clips/{clip_id}/thumbnail")
def get_surveillance_clip_thumbnail(
    clip_id: int,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    clip = db.query(SurveillanceClip).filter_by(clip_id=clip_id).first()
    if not clip or not clip.thumbnail_path:
        raise HTTPException(status_code=404, detail="Clip thumbnail not found")
    thumb_path = safe_existing_path("surveillance_clips", clip.thumbnail_path)
    if not thumb_path:
        raise HTTPException(status_code=404, detail="Thumbnail file not found")
    return FileResponse(str(thumb_path), media_type="image/jpeg")


@router.get("/clips/{clip_id}/download")
def download_surveillance_clip(
    clip_id: int,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    clip = db.query(SurveillanceClip).filter_by(clip_id=clip_id).first()
    if not clip:
        raise HTTPException(status_code=404, detail="Surveillance clip not found")
    file_path = safe_existing_path("surveillance_clips", clip.file_path)
    if not file_path:
        raise HTTPException(status_code=404, detail="Video file not found")

    record_audit(
        db,
        actor_user_id=current_admin.user_id,
        action="surveillance_clip_downloaded",
        target_type="surveillance_clip",
        target_id=str(clip.clip_id),
        result="success",
        details={"device_id": clip.device_id, "start_time": clip.start_time.isoformat()},
    )
    db.commit()
    filename = f"surveillance_{clip.device_id}_{clip.start_time.strftime('%Y%m%d_%H%M%S')}.mp4"
    return FileResponse(str(file_path), media_type="video/mp4", filename=filename)


class BookmarkClipRequest(BaseModel):
    is_bookmarked: bool
    bookmark_note: Optional[str] = Field(default=None, max_length=500)


@router.patch("/clips/{clip_id}/bookmark")
def toggle_clip_bookmark(
    clip_id: int,
    body: BookmarkClipRequest,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    """Bookmark an evidence clip (exempting it from automatic 90-day retention purge)."""
    clip = (
        db.query(SurveillanceClip)
        .options(
            joinedload(SurveillanceClip.device),
            selectinload(SurveillanceClip.appearances).joinedload(SurveillanceClipAppearance.user),
        )
        .filter_by(clip_id=clip_id)
        .first()
    )
    if not clip:
        raise HTTPException(status_code=404, detail="Surveillance clip not found")

    clip.is_bookmarked = bool(body.is_bookmarked)
    clip.bookmark_note = (body.bookmark_note or "").strip() or None if clip.is_bookmarked else None
    clip.bookmarked_by = current_admin.user_id if clip.is_bookmarked else None
    record_audit(
        db,
        actor_user_id=current_admin.user_id,
        action="surveillance_clip_bookmarked" if clip.is_bookmarked else "surveillance_clip_unbookmarked",
        target_type="surveillance_clip",
        target_id=str(clip.clip_id),
        result="success",
        details={"note": clip.bookmark_note},
    )
    db.commit()
    db.refresh(clip)
    return _serialize_clip(clip)


# ==========================================
# WATCHLIST MANAGEMENT
# ==========================================

class WatchlistCreateRequest(BaseModel):
    user_id: int
    reason: str = Field(..., min_length=3, max_length=500)
    severity: str = Field(default="HIGH")
    expires_at: Optional[str] = None


@router.get("/watchlist")
def list_watchlist(
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    rows = (
        db.query(SurveillanceWatchlist)
        .options(joinedload(SurveillanceWatchlist.user), joinedload(SurveillanceWatchlist.creator))
        .order_by(SurveillanceWatchlist.created_at.desc())
        .all()
    )
    return [
        {
            "watchlist_id": w.watchlist_id,
            "user_id": w.user_id,
            "full_name": w.user.full_name if w.user else f"User #{w.user_id}",
            "email": w.user.email if w.user else None,
            "reason": w.reason,
            "severity": w.severity,
            "is_active": bool(w.is_active),
            "added_by_name": w.creator.full_name if w.creator else None,
            "created_at": w.created_at.isoformat() + "Z",
            "expires_at": (w.expires_at.isoformat() + "Z") if w.expires_at else None,
        }
        for w in rows
    ]


@router.post("/watchlist", status_code=status.HTTP_201_CREATED)
def add_to_watchlist(
    body: WatchlistCreateRequest,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    user = db.query(User).filter_by(user_id=body.user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    severity = body.severity.strip().upper()
    if severity not in {"MEDIUM", "HIGH", "CRITICAL"}:
        raise HTTPException(status_code=422, detail="Severity must be MEDIUM, HIGH, or CRITICAL")

    existing = db.query(SurveillanceWatchlist).filter_by(user_id=body.user_id).first()
    if existing:
        existing.reason = body.reason.strip()
        existing.severity = severity
        existing.is_active = True
        existing.expires_at = _parse_iso_dt(body.expires_at)
        entry = existing
    else:
        entry = SurveillanceWatchlist(
            user_id=body.user_id,
            reason=body.reason.strip(),
            severity=severity,
            is_active=True,
            added_by=current_admin.user_id,
            expires_at=_parse_iso_dt(body.expires_at),
        )
        db.add(entry)
    db.flush()

    record_audit(
        db,
        actor_user_id=current_admin.user_id,
        action="surveillance_watchlist_added",
        target_type="user",
        target_id=str(body.user_id),
        result="success",
        details={"severity": severity, "reason": body.reason.strip()},
    )
    db.commit()
    return {
        "watchlist_id": entry.watchlist_id,
        "user_id": entry.user_id,
        "full_name": user.full_name,
        "email": user.email,
        "reason": entry.reason,
        "severity": entry.severity,
        "is_active": entry.is_active,
        "created_at": entry.created_at.isoformat() + "Z",
    }


@router.delete("/watchlist/{watchlist_id}")
def remove_from_watchlist(
    watchlist_id: int,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    entry = db.query(SurveillanceWatchlist).filter_by(watchlist_id=watchlist_id).first()
    if not entry:
        raise HTTPException(status_code=404, detail="Watchlist entry not found")
    uid = entry.user_id
    db.delete(entry)
    record_audit(
        db,
        actor_user_id=current_admin.user_id,
        action="surveillance_watchlist_removed",
        target_type="user",
        target_id=str(uid),
        result="success",
    )
    db.commit()
    return {"detail": "Removed from surveillance watchlist"}


# ==========================================
# STORAGE STATS & 90-DAY RETENTION PURGE
# ==========================================

@router.get("/storage/stats")
def get_surveillance_storage_stats(
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    total_clips = db.query(func.count(SurveillanceClip.clip_id)).scalar() or 0
    total_bytes = db.query(func.coalesce(func.sum(SurveillanceClip.file_size_bytes), 0)).scalar() or 0
    bookmarked_clips = (
        db.query(func.count(SurveillanceClip.clip_id))
        .filter(SurveillanceClip.is_bookmarked.is_(True))
        .scalar()
        or 0
    )
    expired_unbookmarked = (
        db.query(func.count(SurveillanceClip.clip_id))
        .filter(
            SurveillanceClip.is_bookmarked.is_(False),
            SurveillanceClip.retention_expires_at.isnot(None),
            SurveillanceClip.retention_expires_at < now,
        )
        .scalar()
        or 0
    )

    per_camera = (
        db.query(
            Device.device_id,
            Device.device_name,
            Device.device_type,
            func.count(SurveillanceClip.clip_id),
            func.coalesce(func.sum(SurveillanceClip.file_size_bytes), 0),
        )
        .outerjoin(SurveillanceClip, Device.device_id == SurveillanceClip.device_id)
        .group_by(Device.device_id, Device.device_name, Device.device_type)
        .all()
    )

    return {
        "retention_days": settings.SURVEILLANCE_RETENTION_DAYS,
        "total_clips": int(total_clips),
        "total_bytes": int(total_bytes),
        "bookmarked_clips": int(bookmarked_clips),
        "expired_unbookmarked_clips": int(expired_unbookmarked),
        "per_camera": [
            {
                "device_id": r[0],
                "device_name": r[1],
                "camera_category": _camera_category(r[2]),
                "clip_count": int(r[3] or 0),
                "storage_bytes": int(r[4] or 0),
            }
            for r in per_camera
        ],
    }


class PurgeClipsRequest(BaseModel):
    dry_run: bool = True


@router.post("/storage/purge")
def purge_expired_surveillance_clips(
    body: PurgeClipsRequest,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_super_admin),
):
    """Purge unbookmarked clips past their 90-day retention window (preserves bookmarked evidence)."""
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    expired = (
        db.query(SurveillanceClip)
        .filter(
            SurveillanceClip.is_bookmarked.is_(False),
            SurveillanceClip.retention_expires_at.isnot(None),
            SurveillanceClip.retention_expires_at < now,
        )
        .all()
    )

    reclaimed_bytes = sum(int(c.file_size_bytes or 0) for c in expired)
    clip_ids = [c.clip_id for c in expired]

    if not body.dry_run and expired:
        for clip in expired:
            for rel in (clip.file_path, clip.thumbnail_path):
                if rel:
                    p = safe_existing_path("surveillance_clips", rel)
                    if p:
                        try:
                            p.unlink(missing_ok=True)
                        except OSError:
                            pass
            db.delete(clip)
        record_audit(
            db,
            actor_user_id=current_admin.user_id,
            action="surveillance_retention_purge",
            target_type="surveillance_clips",
            target_id=f"{len(clip_ids)} clips",
            result="success",
            details={"deleted_count": len(clip_ids), "reclaimed_bytes": reclaimed_bytes},
        )
        db.commit()

    return {
        "dry_run": body.dry_run,
        "eligible_count": len(clip_ids),
        "deleted_count": 0 if body.dry_run else len(clip_ids),
        "reclaimed_bytes": reclaimed_bytes,
    }
