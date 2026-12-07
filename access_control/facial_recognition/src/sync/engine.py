"""SyncEngine orchestrator coordinating SQLiteEdgeDB, downstream/upstream workers, and WS client."""

from __future__ import annotations

from .common import *  # noqa: F401,F403
from .edge_db import SQLiteEdgeDB
from .downstream import DownstreamSyncWorker, create_edge_app
from .upstream import UpstreamSyncClient
from .ws_client import EdgeWebSocketClient

def _find_available_sync_port(host: str, starting_port: int, max_attempts: int = 20) -> int:
    """Find an open TCP port for the local sync receiver starting from starting_port."""
    import socket

    bind_host = "" if host == "0.0.0.0" else host
    for p in range(starting_port, starting_port + max_attempts):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind((bind_host, p))
                return p
        except OSError:
            continue
    return starting_port



class SyncEngine:
    """Owns all background sync components for a pipeline process."""

    def __init__(
        self,
        db_path: str | Path,
        cloud_url: str,
        device_id: str,
        device_name: str,
        local_ip: str,
        local_port: int,
        downstream_poll_interval_sec: int,
        log_push_interval_sec: int,
        enabled: bool = True,
        device_secret: str = "",
        allow_insecure_loopback: bool = False,
        remote_api_enabled: bool = False,
        installation_credential: str = "",
        database_encryption_key: str = "",
        ws_poll_interval_sec: int = 120,
    ) -> None:
        self.db_path = Path(db_path)
        self.cloud_url = cloud_url
        self.device_id = device_id
        self.device_name = device_name
        self.local_ip = local_ip
        self.local_port = local_port
        self.downstream_poll_interval_sec = downstream_poll_interval_sec
        self.ws_poll_interval_sec = ws_poll_interval_sec
        self.log_push_interval_sec = log_push_interval_sec
        self.enabled = enabled
        self.device_secret = device_secret
        self.allow_insecure_loopback = allow_insecure_loopback
        self.remote_api_enabled = remote_api_enabled
        self.installation_credential = installation_credential
        self.database_encryption_key = database_encryption_key
        self.db: Optional[SQLiteEdgeDB] = None
        self.downstream: Optional[DownstreamSyncWorker] = None
        self.upstream: Optional[UpstreamSyncClient] = None
        self.ws_client: Optional[EdgeWebSocketClient] = None
        self._server: Optional[uvicorn.Server] = None
        self._server_thread: Optional[threading.Thread] = None
        self._running = False
        self.configured_local_port = local_port
        self.actual_sync_port: Optional[int] = None

    @classmethod
    def from_config(cls, config: Any) -> "SyncEngine":
        return cls(
            db_path=config.database_path,
            cloud_url=config.sync_cloud_url,
            device_id=config.sync_device_id,
            device_name=config.sync_device_name,
            local_ip=config.sync_local_ip,
            local_port=config.sync_local_port,
            downstream_poll_interval_sec=config.sync_downstream_poll_seconds,
            ws_poll_interval_sec=getattr(config, "sync_ws_poll_seconds", 120),
            log_push_interval_sec=config.sync_log_push_interval_seconds,
            enabled=config.sync_enabled,
            device_secret=config.sync_device_secret,
            allow_insecure_loopback=config.allow_insecure_loopback,
            remote_api_enabled=config.remote_api_enabled,
            installation_credential=config.installation_credential,
            database_encryption_key=config.database_encryption_key,
        )

    def start(self) -> None:
        if not self.enabled:
            logger.info("Sync engine disabled by configuration")
            return
        if self._running:
            return

        self.db = SQLiteEdgeDB(self.db_path, encryption_key=self.database_encryption_key)
        self.downstream = DownstreamSyncWorker(
            self.db,
            cloud_url=self.cloud_url,
            poll_interval_sec=self.downstream_poll_interval_sec,
            ws_poll_interval_sec=self.ws_poll_interval_sec,
            device_id=self.device_id,
            device_secret=self.device_secret,
            allow_insecure_loopback=self.allow_insecure_loopback,
        )
        # Reserve/select the listener before constructing the client so the
        # heartbeat advertises the port that the receiver actually binds.
        if self.local_ip not in {"127.0.0.1", "localhost", "::1"} and not getattr(self, "remote_api_enabled", False):
            raise ValueError("Edge sync receiver is loopback-only unless remote mode is explicitly enabled")
        actual_sync_port = _find_available_sync_port(self.local_ip, self.configured_local_port)
        self.actual_sync_port = actual_sync_port
        if actual_sync_port != self.configured_local_port:
            logger.info("Sync receiver port %s in use; using free port %s", self.configured_local_port, actual_sync_port)

        self.upstream = UpstreamSyncClient(
            self.db,
            cloud_url=self.cloud_url,
            device_id=self.device_id,
            device_name=self.device_name,
            local_ip=self.local_ip,
            local_port=actual_sync_port,
            log_push_interval_sec=self.log_push_interval_sec,
            device_secret=self.device_secret,
            allow_insecure_loopback=self.allow_insecure_loopback,
        )

        app = create_edge_app(
            self.db,
            downstream_worker=self.downstream,
            installation_credential=self.installation_credential if self.remote_api_enabled else None,
            device_id=self.device_id,
            device_secret=self.device_secret,
        )
        uvicorn_config = uvicorn.Config(app, host=self.local_ip, port=actual_sync_port, log_level="warning")
        self._server = uvicorn.Server(uvicorn_config)

        def _apply_rotated_secret(new_secret: str) -> None:
            from ..config import persist_runtime_configuration
            persist_runtime_configuration(
                cloud_url=self.cloud_url,
                device_id=self.device_id,
                device_secret=new_secret,
                local_ip=self.local_ip,
                remote_api_enabled=self.remote_api_enabled,
            )
            os.environ["EDGE_SYNC_DEVICE_SECRET"] = new_secret
            self.device_secret = new_secret
            if self.downstream:
                self.downstream.device_secret = new_secret
            if self.upstream:
                self.upstream.device_secret = new_secret
            logger.info("Applied remotely rotated device secret over WebSocket for %s", self.device_id)

        self.ws_client = EdgeWebSocketClient(
            cloud_url=self.cloud_url,
            device_id=self.device_id,
            device_secret=self.device_secret,
            on_deactivate=self.db.deactivate_user_instantly,
            on_trigger_sync=self.downstream.perform_sync,
            on_rotate_secret=_apply_rotated_secret,
        )
        self.recorder = None
        self._last_live_push_mono: float = 0.0
        if os.getenv("EDGE_CLIP_RECORDING_ENABLED", "true").strip().lower() in {"1", "true", "yes", "on"}:
            try:
                from ..recorder import EdgeClipRecorder
                clip_dir = Path(os.getenv("EDGE_CLIP_DIR", str(Path(self.db_path).parent / "clips"))).expanduser()
                self.recorder = EdgeClipRecorder(
                    clip_dir,
                    segment_seconds=int(os.getenv("EDGE_CLIP_SEGMENT_SECONDS", "60")),
                    target_fps=float(os.getenv("EDGE_CLIP_FPS", "10.0")),
                    on_clip_finalized=self.db.enqueue_clip,
                )
            except Exception:
                logger.debug("EdgeClipRecorder initialization skipped", exc_info=True)

        def _handle_surveillance_action(action: str, msg: Dict[str, Any]) -> None:
            if action == "manual_record" and self.recorder is not None:
                self.recorder.trigger_manual_recording(int(msg.get("duration_seconds") or 30))

        self.ws_client._on_surveillance_action = _handle_surveillance_action
        ws_status_fn = lambda: bool(self.ws_client and self.ws_client.connected)
        self.upstream.ws_status_fn = ws_status_fn
        self.downstream.ws_status_fn = ws_status_fn

        self.upstream.start()
        self.downstream.start()
        self.ws_client.start()

        def _safe_run_server():
            try:
                self._server.run()
            except Exception as exc:
                logger.warning("Sync receiver server stopped: %s", exc)

        self._server_thread = threading.Thread(target=_safe_run_server, daemon=True, name="sync-receiver-server")
        self._server_thread.start()
        self._running = True
        logger.info("Sync engine started for %s using %s on port %s", self.device_id, self.db_path, actual_sync_port)

    def set_config_update_callback(self, callback) -> None:
        if self.downstream is not None:
            self.downstream.on_config_update = callback
        if self.ws_client is not None:
            self.ws_client._on_config_update = callback

    @staticmethod
    def _extract_detections(pipeline_result: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
        if not isinstance(pipeline_result, dict):
            return []
        raw_items = pipeline_result.get("results")
        if not isinstance(raw_items, list):
            if pipeline_result.get("user_id") is not None or pipeline_result.get("bbox") is not None:
                raw_items = [pipeline_result]
            else:
                raw_items = []
        detections: List[Dict[str, Any]] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            uid_raw = item.get("user_id")
            try:
                uid = int(uid_raw) if uid_raw is not None and str(uid_raw).strip() != "" else None
            except (TypeError, ValueError):
                uid = None
            conf = item.get("similarity") if item.get("similarity") is not None else item.get("confidence")
            bbox = item.get("bbox")
            detections.append(
                {
                    "track_id": item.get("track_id"),
                    "user_id": uid,
                    "recognition_status": "RECOGNIZED" if uid is not None else "UNKNOWN",
                    "confidence": round(float(conf), 3) if conf is not None else None,
                    "bbox": list(bbox) if isinstance(bbox, (list, tuple)) else None,
                }
            )
        return detections

    def publish_frame(self, frame: Any, pipeline_result: Optional[Dict[str, Any]] = None, *, fps: Optional[float] = None) -> None:
        """Feed a camera frame into continuous MP4 recording and on-demand Live Wall WS relay."""
        if frame is None or getattr(frame, "size", 0) == 0:
            return
        detections = self._extract_detections(pipeline_result)
        if self.recorder is not None:
            try:
                self.recorder.process_frame(frame, detections)
            except Exception:
                logger.debug("EdgeClipRecorder frame skipped", exc_info=True)

        ws_client = self.ws_client
        if ws_client is None or not ws_client.connected or not ws_client.streaming_active:
            return
        now_mono = time.monotonic()
        max_fps = float(os.getenv("EDGE_LIVE_STREAM_MAX_FPS", "5.0"))
        min_interval = 1.0 / max(1.0, min(max_fps, ws_client.stream_fps))
        if (now_mono - self._last_live_push_mono) < min_interval:
            return
        self._last_live_push_mono = now_mono

        try:
            import cv2 as _cv2

            fh, fw = frame.shape[:2]
            target_w = min(fw, ws_client.stream_width)
            send_frame = (
                _cv2.resize(frame, (target_w, max(1, int(fh * (target_w / max(1, fw))))))
                if target_w < fw
                else frame
            )
            quality = int(os.getenv("EDGE_LIVE_STREAM_JPEG_QUALITY", "70"))
            ok_jpg, buf = _cv2.imencode(".jpg", send_frame, [int(_cv2.IMWRITE_JPEG_QUALITY), quality])
            if ok_jpg:
                ws_client.send_live_frame(
                    {
                        "type": "live_frame",
                        "jpeg_b64": base64.b64encode(buf.tobytes()).decode("ascii"),
                        "on_screen": detections,
                        "person_count": len(detections),
                        "fps": round(float(fps), 1) if fps is not None else round(ws_client.stream_fps, 1),
                        "resolution": f"{fw}x{fh}",
                        "timestamp": datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None).isoformat() + "Z",
                    }
                )
        except Exception:
            logger.debug("Access-control live frame push skipped", exc_info=True)

    def stop(self) -> None:
        if not self._running:
            return
        if self.recorder is not None:
            try:
                self.recorder.flush()
            except Exception:
                pass
        if self.ws_client:
            self.ws_client.stop()
        if self.upstream:
            self.upstream.stop()
        if self.downstream:
            self.downstream.stop()
        if self.db:
            self.db.flush_sync_metadata()
        if self._server:
            self._server.should_exit = True
        if self._server_thread:
            self._server_thread.join(timeout=3)
        self._running = False
        logger.info("Sync engine stopped")
