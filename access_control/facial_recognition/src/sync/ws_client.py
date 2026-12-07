"""EdgeWebSocketClient for outbound NAT-friendly control channel and live stream push."""

from __future__ import annotations

from .common import *  # noqa: F401,F403
from .edge_db import SQLiteEdgeDB

class EdgeWebSocketClient:
    """Maintains an outbound WebSocket control channel to the cloud for instant push behind NAT."""

    def __init__(
        self,
        *,
        cloud_url: str,
        device_id: str,
        device_secret: str,
        on_deactivate,
        on_trigger_sync,
        on_rotate_secret=None,
    ) -> None:
        self.cloud_url = cloud_url.rstrip("/")
        self.device_id = device_id
        self.device_secret = device_secret
        self._on_deactivate = on_deactivate
        self._on_trigger_sync = on_trigger_sync
        self._on_rotate_secret = on_rotate_secret
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._ws_lock = threading.Lock()
        self._active_ws: Any = None
        self._on_surveillance_action = None
        self.connected = False
        self.streaming_active = False
        self.stream_fps: float = 5.0
        self.stream_width: int = 640

    def send_live_frame(self, payload: Dict[str, Any]) -> bool:
        """Push a live JPEG frame + on-screen detections packet over the active WebSocket."""
        with self._ws_lock:
            ws = self._active_ws
            if ws is None or not self.connected:
                return False
            try:
                ws.send(json.dumps(payload))
                return True
            except Exception:
                return False

    def start(self) -> None:
        if not self.device_secret or not self.cloud_url or not self.device_id:
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="edge-ws-client")
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self.connected = False
        if self._thread:
            self._thread.join(timeout=3)

    def _ws_urls(self) -> tuple[str, str]:
        http_url = f"{self.cloud_url}/api/sync/downstream/ws"
        if http_url.startswith("https://"):
            ws_url = "wss://" + http_url[len("https://"):]
        elif http_url.startswith("http://"):
            ws_url = "ws://" + http_url[len("http://"):]
        else:
            ws_url = http_url
        return http_url, ws_url

    def _handle_message(self, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except Exception:
            return
        msg_type = msg.get("type")
        if msg_type == "deactivate" and msg.get("user_id") is not None:
            try:
                self._on_deactivate(int(msg["user_id"]))
            except Exception:
                logger.exception("WebSocket deactivate handler failed")
        elif msg_type == "trigger_sync":
            try:
                threading.Thread(target=self._on_trigger_sync, daemon=True).start()
            except Exception:
                logger.exception("WebSocket trigger_sync handler failed")
        elif msg_type == "rotate_secret" and msg.get("device_secret") and callable(self._on_rotate_secret):
            try:
                new_secret = str(msg["device_secret"]).strip()
                if len(new_secret) >= 32:
                    self._on_rotate_secret(new_secret)
                    self.device_secret = new_secret
            except Exception:
                logger.exception("WebSocket rotate_secret handler failed")
        elif msg_type == "config_update" and isinstance(msg.get("access_config"), dict):
            try:
                from ..config import sync_access_config_overrides
                applied, changed = sync_access_config_overrides(msg["access_config"])
                door_mode = msg["access_config"].get("door_mode")
                if door_mode:
                    from ..hardware.door_controller import get_door_controller
                    get_door_controller().set_mode(str(door_mode), reason="cloud_config_sync")
                cb = getattr(self, "_on_config_update", None)
                if callable(cb) and changed:
                    cb(applied)
                logger.info("Applied live cloud access_config update via WebSocket (%s keys, changed=%s)", len(applied), changed)
            except Exception:
                logger.exception("WebSocket config_update handler failed")
        elif msg_type == "remote_unlock":
            try:
                from ..hardware.door_controller import get_door_controller
                duration = msg.get("duration_seconds")
                force = bool(msg.get("force", False))
                actor = str(msg.get("actor") or "admin")
                reason = str(msg.get("reason") or "remote_unlock")
                unlocked = get_door_controller().unlock(
                    duration=float(duration) if duration is not None else None,
                    force=force,
                )
                logger.warning(
                    "Remote unlock command executed (unlocked=%s, duration=%s, actor=%s, reason=%s)",
                    unlocked,
                    duration,
                    actor,
                    reason,
                )
            except Exception:
                logger.exception("WebSocket remote_unlock handler failed")
        elif msg_type == "set_door_mode" and msg.get("mode"):
            try:
                from ..hardware.door_controller import get_door_controller
                mode = str(msg["mode"]).strip().upper()
                reason = str(msg.get("reason") or "")
                actor = str(msg.get("actor") or "admin")
                state = get_door_controller().set_mode(mode, reason=reason)
                logger.warning(
                    "Remote set_door_mode executed (mode=%s, state=%s, actor=%s, reason=%s)",
                    state.get("mode"),
                    state.get("state"),
                    actor,
                    reason,
                )
            except Exception:
                logger.exception("WebSocket set_door_mode handler failed")
        elif msg_type == "device_command" and msg.get("command"):
            try:
                cmd = str(msg["command"]).strip().lower()
                actor = str(msg.get("actor") or "admin")
                logger.warning("Remote device_command received: %s (actor=%s)", cmd, actor)
                if cmd == "force_sync":
                    threading.Thread(target=self._on_trigger_sync, daemon=True).start()
                elif cmd == "restart_service":
                    # Clean exit so systemd Restart=always brings the service back up cleanly
                    threading.Timer(0.5, lambda: os._exit(0)).start()
                elif cmd == "reboot":
                    if os.getenv("EDGE_ALLOW_REMOTE_REBOOT", "false").strip().lower() in {"1", "true", "yes", "on"}:
                        import subprocess
                        threading.Timer(1.0, lambda: subprocess.Popen(["sudo", "reboot"])).start()
                    else:
                        logger.warning("Remote reboot ignored (set EDGE_ALLOW_REMOTE_REBOOT=true to enable)")
            except Exception:
                logger.exception("WebSocket device_command handler failed")
        elif msg_type == "start_stream":
            self.streaming_active = True
            self.stream_fps = max(1.0, min(15.0, float(msg.get("fps") or 5.0)))
            self.stream_width = max(320, min(1280, int(msg.get("width") or 640)))
        elif msg_type == "stop_stream":
            self.streaming_active = False
        elif msg_type in {"manual_record", "take_snapshot"} and callable(self._on_surveillance_action):
            try:
                threading.Thread(target=self._on_surveillance_action, args=(msg_type, msg), daemon=True).start()
            except Exception:
                logger.exception("WebSocket surveillance action handler failed")

    def _run_loop(self) -> None:
        try:
            from websockets.sync.client import connect as ws_connect
        except Exception:
            logger.warning("websockets package unavailable; falling back to polling only")
            return

        backoff = 1.0
        while not self._stop_event.is_set():
            http_url, ws_url = self._ws_urls()
            try:
                headers = signed_headers(self.device_secret, self.device_id, "GET", http_url)
                with ws_connect(ws_url, additional_headers=headers, open_timeout=8, ping_interval=20, ping_timeout=10) as ws:
                    with self._ws_lock:
                        self._active_ws = ws
                    self.connected = True
                    backoff = 1.0
                    logger.info("Edge WebSocket control channel connected to %s", ws_url)
                    while not self._stop_event.is_set():
                        try:
                            raw = ws.recv(timeout=25)
                        except TimeoutError:
                            with self._ws_lock:
                                ws.send(json.dumps({"type": "ping"}))
                            continue
                        if isinstance(raw, bytes):
                            raw = raw.decode("utf-8", errors="ignore")
                        if raw:
                            self._handle_message(raw)
            except Exception as exc:
                if not self._stop_event.is_set():
                    logger.debug("Edge WebSocket disconnected (%s); retrying in %.1fs", type(exc).__name__, backoff)
            finally:
                with self._ws_lock:
                    self._active_ws = None
                self.connected = False
                self.streaming_active = False
            self._stop_event.wait(backoff)
            backoff = min(backoff * 2.0, 30.0)


