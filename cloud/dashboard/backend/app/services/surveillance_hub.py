"""In-process live video & on-screen detection relay hub for the Surveillance Operations Center.

Coordinates on-demand live streaming between edge cameras (over their existing outbound
EdgeWebSocketRegistry connection) and authenticated Admin Dashboard browsers.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from fastapi import WebSocket

logger = logging.getLogger(__name__)


class SurveillanceLiveHub:
    """Tracks live camera frames, on-screen rosters, and browser viewer subscriptions."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # device_id -> latest frame metadata dict (without holding huge history)
        self._latest: Dict[str, Dict[str, Any]] = {}
        # device_id -> set of (WebSocket, asyncio.AbstractEventLoop)
        self._subscribers: Dict[str, Set[Tuple[WebSocket, asyncio.AbstractEventLoop]]] = {}
        # ws -> set of subscribed device_ids
        self._ws_devices: Dict[WebSocket, Set[str]] = {}
        # Short-TTL cache for user display labels (user_id -> (ts, dict))
        self._user_cache: Dict[int, Tuple[float, Dict[str, Any]]] = {}

    def _resolve_user_labels(self, user_ids: Iterable[int]) -> Dict[int, Dict[str, Any]]:
        needed = [int(u) for u in set(user_ids) if u is not None]
        if not needed:
            return {}
        now = time.monotonic()
        result: Dict[int, Dict[str, Any]] = {}
        missing: List[int] = []
        with self._lock:
            for uid in needed:
                cached = self._user_cache.get(uid)
                if cached and (now - cached[0]) < 30.0:
                    result[uid] = cached[1]
                else:
                    missing.append(uid)

        if missing:
            try:
                from app.core.database import SessionLocal
                from app.models.models import SurveillanceWatchlist, User
                from sqlalchemy.orm import selectinload

                db = SessionLocal()
                try:
                    users = (
                        db.query(User)
                        .options(selectinload(User.roles))
                        .filter(User.user_id.in_(missing))
                        .all()
                    )
                    watchlist_ids = {
                        int(r[0])
                        for r in db.query(SurveillanceWatchlist.user_id)
                        .filter(
                            SurveillanceWatchlist.user_id.in_(missing),
                            SurveillanceWatchlist.is_active.is_(True),
                        )
                        .all()
                    }
                    with self._lock:
                        for u in users:
                            info = {
                                "full_name": u.full_name,
                                "email": u.email,
                                "is_active": bool(u.is_active),
                                "roles": [r.role_name for r in (u.roles or [])],
                                "is_watchlist": u.user_id in watchlist_ids or not bool(u.is_active),
                            }
                            self._user_cache[u.user_id] = (now, info)
                            result[u.user_id] = info
                finally:
                    db.close()
            except Exception:
                logger.debug("User label enrichment skipped", exc_info=True)
        return result

    def _send_edge_stream_command(self, device_id: str, action: str, params: Optional[Dict[str, Any]] = None) -> None:
        try:
            from sync.cloud_to_edge.cloud_sync_service import push_stream_control_to_edge
            push_stream_control_to_edge(device_id, action, params or {})
        except Exception:
            logger.debug("Edge stream command %s for %s skipped", action, device_id, exc_info=True)

    def subscribe(
        self,
        ws: WebSocket,
        device_ids: Iterable[str],
        *,
        fps: float = 5.0,
        width: int = 640,
    ) -> None:
        loop = asyncio.get_running_loop()
        target_ids = {str(d).strip() for d in device_ids if str(d).strip()}
        to_start: List[str] = []
        to_stop: List[str] = []

        with self._lock:
            prev_ids = self._ws_devices.get(ws, set())
            removed = prev_ids - target_ids
            added = target_ids - prev_ids
            self._ws_devices[ws] = set(target_ids)

            for did in removed:
                subs = self._subscribers.get(did)
                if subs:
                    subs.discard((ws, loop))
                    if not subs:
                        self._subscribers.pop(did, None)
                        to_stop.append(did)

            for did in added:
                subs = self._subscribers.setdefault(did, set())
                was_empty = len(subs) == 0
                subs.add((ws, loop))
                if was_empty:
                    to_start.append(did)

        for did in to_stop:
            self._send_edge_stream_command(did, "stop_stream")
        for did in to_start:
            self._send_edge_stream_command(did, "start_stream", {"fps": fps, "width": width})

    def on_edge_connected(self, device_id: str) -> None:
        """If admins are already watching this camera when it connects/reconnects, start streaming immediately."""
        with self._lock:
            has_viewers = bool(self._subscribers.get(device_id))
        if has_viewers:
            self._send_edge_stream_command(device_id, "start_stream", {"fps": 5.0, "width": 640})

    def unsubscribe_all(self, ws: WebSocket) -> None:
        to_stop: List[str] = []
        with self._lock:
            prev_ids = self._ws_devices.pop(ws, set())
            for did in prev_ids:
                subs = self._subscribers.get(did)
                if subs:
                    self._subscribers[did] = {pair for pair in subs if pair[0] is not ws}
                    if not self._subscribers[did]:
                        self._subscribers.pop(did, None)
                        to_stop.append(did)
        for did in to_stop:
            self._send_edge_stream_command(did, "stop_stream")

    def publish_frame(self, device_id: str, payload: Dict[str, Any]) -> None:
        """Accept a live_frame packet from an edge camera and fan it out to browser subscribers."""
        raw_on_screen = payload.get("on_screen") or []
        user_ids = [item.get("user_id") for item in raw_on_screen if item.get("user_id") is not None]
        user_map = self._resolve_user_labels(user_ids)

        enriched_on_screen = []
        for item in raw_on_screen:
            uid = item.get("user_id")
            uinfo = user_map.get(int(uid)) if uid is not None else None
            enriched_on_screen.append(
                {
                    "track_id": item.get("track_id"),
                    "user_id": uid,
                    "full_name": uinfo["full_name"] if uinfo else ("Unknown Person" if uid is None else f"User #{uid}"),
                    "email": uinfo["email"] if uinfo else None,
                    "roles": uinfo["roles"] if uinfo else [],
                    "is_watchlist": bool(uinfo["is_watchlist"]) if uinfo else False,
                    "recognition_status": item.get("recognition_status") or ("RECOGNIZED" if uid is not None else "UNKNOWN"),
                    "confidence": item.get("confidence"),
                    "bbox": item.get("bbox"),
                }
            )

        now_iso = payload.get("timestamp") or (dt.datetime.now(dt.timezone.utc).replace(tzinfo=None).isoformat() + "Z")
        packet = {
            "type": "live_frame",
            "device_id": device_id,
            "jpeg_b64": payload.get("jpeg_b64"),
            "on_screen": enriched_on_screen,
            "person_count": int(payload.get("person_count") or len(enriched_on_screen)),
            "fps": payload.get("fps"),
            "resolution": payload.get("resolution"),
            "timestamp": now_iso,
        }

        with self._lock:
            self._latest[device_id] = {
                **packet,
                "_mono": time.monotonic(),
            }
            targets = list(self._subscribers.get(device_id, set()))

        running_loop = None
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        for ws, loop in targets:
            try:
                if running_loop is loop:
                    loop.create_task(ws.send_json(packet))
                else:
                    asyncio.run_coroutine_threadsafe(ws.send_json(packet), loop)
            except Exception:
                pass

    def get_camera_live_state(self, device_id: str, *, max_age_seconds: float = 15.0) -> Dict[str, Any]:
        with self._lock:
            entry = self._latest.get(device_id)
            viewer_count = len(self._subscribers.get(device_id, set()))
            if not entry or (time.monotonic() - entry.get("_mono", 0.0)) > max_age_seconds:
                return {
                    "streaming": False,
                    "viewer_count": viewer_count,
                    "on_screen": [],
                    "person_count": 0,
                    "fps": None,
                    "resolution": None,
                    "last_frame_at": None,
                }
            return {
                "streaming": True,
                "viewer_count": viewer_count,
                "on_screen": entry.get("on_screen") or [],
                "person_count": entry.get("person_count") or 0,
                "fps": entry.get("fps"),
                "resolution": entry.get("resolution"),
                "last_frame_at": entry.get("timestamp"),
            }

    def get_latest_packet(self, device_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            entry = self._latest.get(device_id)
            if not entry:
                return None
            return {k: v for k, v in entry.items() if k != "_mono"}


surveillance_live_hub = SurveillanceLiveHub()
