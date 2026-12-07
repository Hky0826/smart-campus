"""Central multi-camera Surveillance Hub (1:N) manager.

Loads the Hailo NPU models and encrypted SQLite repository once per processor and
orchestrates multiple independent camera feeds (RTSP/IP CCTV, V4L2/USB, or video files)
with isolated per-camera tracking, identity persistence, clip recording, and multiplexed
cloud WebSocket live streaming.
"""

from __future__ import annotations

import base64
import logging
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import numpy as np

try:
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None

from .config import CameraSourceConfig, SurveillanceConfig, load_local_cameras_config
from .database import SurveillanceUserRepository
from .pipeline import SurveillancePipeline, load_shared_models
from .sync import SurveillanceSyncEngine
from .utils.camera import CameraReader

logger = logging.getLogger(__name__)


def _sanitize_dir_name(raw: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in (raw or "cam"))
    return cleaned[:64] or "cam"


class ManagedCameraSlot:
    """Isolated runtime state for one camera managed by a SurveillanceHubManager."""

    def __init__(
        self,
        cam_config: CameraSourceConfig,
        *,
        pipeline: SurveillancePipeline,
        recorder: Optional[Any] = None,
        reader_factory: Optional[Callable[[CameraSourceConfig], Any]] = None,
        reconnect_backoff_max: float = 30.0,
    ) -> None:
        self.config = cam_config
        self.pipeline = pipeline
        self.recorder = recorder
        self._reader_factory = reader_factory or self._default_reader_factory
        self._reconnect_backoff_max = max(2.0, float(reconnect_backoff_max))

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._reader: Optional[Any] = None

        self._latest_frame: Optional[np.ndarray] = None
        self._frame_seq: int = 0
        self._last_processed_seq: int = 0
        self._last_result: Dict[str, Any] = {"results": [], "person_count": 0, "track_count": 0}
        self._online: bool = False
        self._last_error: Optional[str] = None
        self._cam_fps: float = 0.0
        self._ai_fps: float = 0.0
        self._last_infer_mono: float = 0.0
        self._last_live_push_mono: float = 0.0

    @staticmethod
    def _default_reader_factory(cfg: CameraSourceConfig) -> CameraReader:
        return CameraReader(
            cfg.source,
            width=cfg.width,
            height=cfg.height,
            swap_rb=cfg.swap_rb,
        )

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._capture_loop,
            name=f"hub-cam-{_sanitize_dir_name(self.config.device_id)[:20]}",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None
        self._release_reader()
        if self.recorder is not None:
            try:
                self.recorder.flush()
            except Exception:
                logger.exception("Failed flushing recorder for camera %s", self.config.device_id)
        with self._lock:
            self._online = False

    def _release_reader(self) -> None:
        reader = self._reader
        self._reader = None
        if reader is not None:
            try:
                reader.release()
            except Exception:
                pass

    def _capture_loop(self) -> None:
        backoff = 1.0
        last_frame_t = time.perf_counter()

        while not self._stop_event.is_set():
            reader = self._reader_factory(self.config)
            self._reader = reader
            try:
                opened = bool(reader.open())
            except Exception as exc:
                opened = False
                with self._lock:
                    self._online = False
                    self._last_error = f"open_failed: {exc}"

            if not opened:
                self._release_reader()
                with self._lock:
                    self._online = False
                    if not self._last_error:
                        self._last_error = f"Unable to open camera source for {self.config.device_id}"
                logger.warning(
                    "Hub camera %s (%s) open failed; retrying in %.1fs",
                    self.config.device_id,
                    self.config.name,
                    backoff,
                )
                self._stop_event.wait(backoff)
                backoff = min(backoff * 2.0, self._reconnect_backoff_max)
                continue

            backoff = 1.0
            consecutive_misses = 0
            with self._lock:
                self._online = True
                self._last_error = None
            logger.info("Hub camera %s (%s) stream opened", self.config.device_id, self.config.name)

            while not self._stop_event.is_set():
                try:
                    ok, frame = reader.read_latest()
                    if not ok or frame is None:
                        ok, frame = reader.read()
                except Exception as exc:
                    with self._lock:
                        self._last_error = f"read_error: {exc}"
                    break

                if ok and frame is not None:
                    consecutive_misses = 0
                    now = time.perf_counter()
                    dt = max(now - last_frame_t, 1e-6)
                    last_frame_t = now
                    inst_fps = 1.0 / dt
                    with self._lock:
                        self._latest_frame = frame
                        self._frame_seq += 1
                        self._online = True
                        self._last_error = None
                        self._cam_fps = inst_fps if self._cam_fps == 0.0 else (0.8 * self._cam_fps + 0.2 * inst_fps)
                else:
                    consecutive_misses += 1
                    if consecutive_misses >= 60:
                        with self._lock:
                            self._online = False
                            self._last_error = "stream_stalled"
                        logger.warning(
                            "Hub camera %s stream stalled after %s empty reads; reconnecting",
                            self.config.device_id,
                            consecutive_misses,
                        )
                        break
                    self._stop_event.wait(0.02)

            self._release_reader()
            if not self._stop_event.is_set():
                self._stop_event.wait(backoff)
                backoff = min(backoff * 2.0, self._reconnect_backoff_max)

    def inject_frame_for_test(self, frame: np.ndarray) -> None:
        """Directly supply a frame (used by unit tests without spawning capture threads)."""
        with self._lock:
            self._latest_frame = frame
            self._frame_seq += 1
            self._online = True
            self._last_error = None

    def take_next_frame(self, now_mono: float) -> Optional[np.ndarray]:
        """Return the latest unprocessed frame if available and within fps_limit."""
        with self._lock:
            if self._latest_frame is None or self._frame_seq == self._last_processed_seq:
                return None
            if self.config.fps_limit and self.config.fps_limit > 0:
                min_interval = 1.0 / self.config.fps_limit
                if (now_mono - self._last_infer_mono) < min_interval:
                    return None
            self._last_processed_seq = self._frame_seq
            self._last_infer_mono = now_mono
            return self._latest_frame

    def record_inference_result(self, result: Dict[str, Any], elapsed_sec: float) -> None:
        fps = 1.0 / max(elapsed_sec, 1e-6)
        with self._lock:
            self._last_result = result
            self._ai_fps = fps if self._ai_fps == 0.0 else (0.7 * self._ai_fps + 0.3 * fps)

    def should_push_live(self, now_mono: float, target_fps: float) -> bool:
        min_interval = 1.0 / max(1.0, float(target_fps))
        with self._lock:
            if (now_mono - self._last_live_push_mono) >= min_interval:
                self._last_live_push_mono = now_mono
                return True
            return False

    def health_dict(self, *, stream_active: bool = False) -> Dict[str, Any]:
        with self._lock:
            return {
                "device_id": self.config.device_id,
                "online": bool(self._online),
                "fps": round(self._cam_fps, 1),
                "ai_fps": round(self._ai_fps, 1),
                "error": self._last_error,
                "stream_active": bool(stream_active),
            }

    def tile_snapshot(self) -> Dict[str, Any]:
        with self._lock:
            person_count = int(self._last_result.get("person_count") or 0)
            hud = f"{self.config.name} | {self._cam_fps:.1f} FPS | AI {self._ai_fps:.1f} | P:{person_count}"
            return {
                "device_id": self.config.device_id,
                "name": self.config.name,
                "frame": self._latest_frame,
                "results": list(self._last_result.get("results") or []),
                "online": bool(self._online),
                "error": self._last_error,
                "hud_text": hud,
            }


class SurveillanceHubManager:
    """Orchestrates N ManagedCameraSlots sharing one NPU model bundle and one cloud sync engine."""

    def __init__(
        self,
        config: Optional[SurveillanceConfig] = None,
        *,
        person_detector: Optional[Any] = None,
        face_detector: Optional[Any] = None,
        embedder: Optional[Any] = None,
        repository: Optional[SurveillanceUserRepository] = None,
        sync_engine: Optional[SurveillanceSyncEngine] = None,
        reader_factory: Optional[Callable[[CameraSourceConfig], Any]] = None,
        enable_recorder: Optional[bool] = None,
    ) -> None:
        self.config = config or SurveillanceConfig(mode="hub")
        self.repository = repository or SurveillanceUserRepository(
            self.config.database_path,
            encryption_key=self.config.database_encryption_key,
        )
        if person_detector is None or face_detector is None or embedder is None:
            p_det, f_det, emb = load_shared_models(self.config)
            self.person_detector = person_detector or p_det
            self.face_detector = face_detector or f_det
            self.embedder = embedder or emb
        else:
            self.person_detector = person_detector
            self.face_detector = face_detector
            self.embedder = embedder

        self._reader_factory = reader_factory
        self._enable_recorder = (
            self.config.clip_recording_enabled if enable_recorder is None else bool(enable_recorder)
        )
        self._slots_lock = threading.RLock()
        self._slots: Dict[str, ManagedCameraSlot] = {}
        self._slot_order: List[str] = []
        self._rr_cursor: int = 0

        self._stop_event = threading.Event()
        self._scheduler_thread: Optional[threading.Thread] = None

        self.sync_engine = sync_engine or SurveillanceSyncEngine.from_config(
            self.config,
            self.repository,
            on_cameras_updated=self.apply_camera_configs,
            camera_health_fn=self.get_camera_health_snapshot,
        )

    def _normalize_camera_configs(self, raw_items: Iterable[Any]) -> List[CameraSourceConfig]:
        normalized: List[CameraSourceConfig] = []
        seen: set[str] = set()
        for idx, item in enumerate(raw_items):
            if isinstance(item, CameraSourceConfig):
                cfg = item
            elif isinstance(item, dict):
                dev_id = str(item.get("device_id") or f"HUB-CAM-{idx + 1}").strip()
                src = str(item.get("source") or item.get("stream_source") or "").strip()
                if not src:
                    continue
                name = str(item.get("name") or item.get("device_name") or dev_id).strip()
                enabled = bool(item.get("enabled", item.get("is_active", True)))
                swap_rb = item.get("swap_rb")
                if swap_rb is not None:
                    swap_rb = bool(swap_rb)
                fps_limit_raw = item.get("fps_limit")
                fps_limit = float(fps_limit_raw) if fps_limit_raw is not None else None
                cfg = CameraSourceConfig(
                    device_id=dev_id,
                    name=name,
                    source=src,
                    enabled=enabled,
                    swap_rb=swap_rb,
                    width=int(item.get("width") or 640),
                    height=int(item.get("height") or 480),
                    fps_limit=fps_limit,
                )
            else:
                continue

            if not cfg.enabled or not cfg.source or cfg.device_id in seen:
                continue
            seen.add(cfg.device_id)
            normalized.append(cfg)
            if len(normalized) >= self.config.hub_max_cameras:
                break
        return normalized

    def _build_slot(self, cam_cfg: CameraSourceConfig) -> ManagedCameraSlot:
        pipeline = SurveillancePipeline(
            person_detector=self.person_detector,
            face_detector=self.face_detector,
            embedder=self.embedder,
            repository=self.repository,
            config=self.config,
            camera_device_id=cam_cfg.device_id,
        )
        recorder = None
        if self._enable_recorder:
            from .recorder import SurveillanceClipRecorder

            cam_clip_dir = Path(self.config.clip_dir) / _sanitize_dir_name(cam_cfg.device_id)
            cam_id = cam_cfg.device_id
            recorder = SurveillanceClipRecorder(
                cam_clip_dir,
                mode=self.config.clip_recording_mode,
                segment_seconds=self.config.clip_segment_seconds,
                pre_roll_seconds=self.config.clip_pre_roll_seconds,
                post_roll_seconds=self.config.clip_post_roll_seconds,
                target_fps=self.config.clip_fps,
                on_clip_finalized=lambda clip, cid=cam_id: self.repository.enqueue_clip(clip, camera_device_id=cid),
            )
        return ManagedCameraSlot(
            cam_cfg,
            pipeline=pipeline,
            recorder=recorder,
            reader_factory=self._reader_factory,
            reconnect_backoff_max=self.config.hub_reconnect_backoff_max_seconds,
        )

    def apply_camera_configs(self, raw_items: Iterable[Any], *, auto_start: bool = True) -> Dict[str, List[str]]:
        """Hot-reload managed cameras: start added, restart changed, stop removed."""
        desired_list = self._normalize_camera_configs(raw_items)
        desired_map = {c.device_id: c for c in desired_list}

        added: List[str] = []
        restarted: List[str] = []
        removed: List[str] = []
        to_stop: List[ManagedCameraSlot] = []
        to_start: List[ManagedCameraSlot] = []

        with self._slots_lock:
            for existing_id in list(self._slots.keys()):
                if existing_id not in desired_map:
                    to_stop.append(self._slots.pop(existing_id))
                    removed.append(existing_id)

            for dev_id, new_cfg in desired_map.items():
                current = self._slots.get(dev_id)
                if current is None:
                    slot = self._build_slot(new_cfg)
                    self._slots[dev_id] = slot
                    to_start.append(slot)
                    added.append(dev_id)
                elif (
                    current.config.source != new_cfg.source
                    or current.config.width != new_cfg.width
                    or current.config.height != new_cfg.height
                    or current.config.swap_rb != new_cfg.swap_rb
                ):
                    to_stop.append(current)
                    slot = self._build_slot(new_cfg)
                    self._slots[dev_id] = slot
                    to_start.append(slot)
                    restarted.append(dev_id)
                else:
                    # Metadata-only update (name / fps_limit) without dropping stream
                    current.config = new_cfg

            self._slot_order = [c.device_id for c in desired_list if c.device_id in self._slots]

        for slot in to_stop:
            slot.stop()
        if auto_start:
            for slot in to_start:
                slot.start()

        if added or restarted or removed:
            logger.info(
                "Hub camera hot-reload applied: added=%s restarted=%s removed=%s total=%s",
                added,
                restarted,
                removed,
                len(self._slot_order),
            )
        return {"added": added, "restarted": restarted, "removed": removed}

    def get_slots(self) -> List[ManagedCameraSlot]:
        with self._slots_lock:
            return [self._slots[cid] for cid in self._slot_order if cid in self._slots]

    def get_camera_health_snapshot(self) -> List[Dict[str, Any]]:
        ws = self.sync_engine.ws_client if self.sync_engine is not None else None
        out: List[Dict[str, Any]] = []
        for slot in self.get_slots():
            streaming = bool(ws is not None and ws.connected and ws.is_camera_streaming(slot.config.device_id))
            out.append(slot.health_dict(stream_active=streaming))
        return out

    def handle_surveillance_action(self, action: str, msg: Dict[str, Any]) -> None:
        if action != "manual_record":
            return
        duration = int(msg.get("duration_seconds") or 30)
        target_cam = str(msg.get("camera_device_id") or "").strip()
        with self._slots_lock:
            if target_cam and target_cam in self._slots:
                targets = [self._slots[target_cam]]
            elif not target_cam:
                targets = list(self._slots.values())
            else:
                targets = []
        for slot in targets:
            if slot.recorder is not None:
                slot.recorder.trigger_manual_recording(duration)

    def process_next_slot_once(self) -> Optional[Tuple[str, Dict[str, Any]]]:
        """Execute one fair round-robin inference step across active camera slots."""
        with self._slots_lock:
            order = list(self._slot_order)
            if not order:
                return None
            n = len(order)
            start_idx = self._rr_cursor % n
            chosen_slot: Optional[ManagedCameraSlot] = None
            chosen_frame: Optional[np.ndarray] = None
            now_mono = time.perf_counter()
            for offset in range(n):
                idx = (start_idx + offset) % n
                cid = order[idx]
                slot = self._slots.get(cid)
                if slot is None:
                    continue
                frame = slot.take_next_frame(now_mono)
                if frame is not None:
                    chosen_slot = slot
                    chosen_frame = frame
                    self._rr_cursor = (idx + 1) % n
                    break

        if chosen_slot is None or chosen_frame is None:
            return None

        t0 = time.perf_counter()
        try:
            result = chosen_slot.pipeline.process_frame(chosen_frame)
        except Exception:
            logger.exception("Hub inference failed for camera %s", chosen_slot.config.device_id)
            return None
        elapsed = time.perf_counter() - t0
        chosen_slot.record_inference_result(result, elapsed)

        detections = result.get("results") or []
        if chosen_slot.recorder is not None:
            try:
                chosen_slot.recorder.process_frame(chosen_frame, detections)
            except Exception:
                logger.exception("Hub clip recorder failed for camera %s", chosen_slot.config.device_id)

        self._maybe_push_live_frame(chosen_slot, chosen_frame, detections)
        return chosen_slot.config.device_id, result

    def _maybe_push_live_frame(
        self,
        slot: ManagedCameraSlot,
        frame: np.ndarray,
        detections: List[Dict[str, Any]],
    ) -> None:
        ws_client = self.sync_engine.ws_client if self.sync_engine is not None else None
        if ws_client is None or not ws_client.connected or cv2 is None:
            return
        params = ws_client.get_stream_params(slot.config.device_id)
        if params is None:
            return
        target_fps = min(self.config.live_stream_max_fps, float(params.get("fps") or 5.0))
        if not slot.should_push_live(time.perf_counter(), target_fps):
            return

        fh, fw = frame.shape[:2]
        target_w = min(fw, int(params.get("width") or 640))
        send_frame = (
            cv2.resize(frame, (target_w, max(1, int(fh * (target_w / max(1, fw))))))
            if target_w < fw
            else frame
        )
        ok_jpg, buf = cv2.imencode(
            ".jpg",
            send_frame,
            [int(cv2.IMWRITE_JPEG_QUALITY), int(self.config.live_stream_jpeg_quality)],
        )
        if not ok_jpg:
            return

        on_screen = []
        for d in detections:
            uid_raw = d.get("user_id")
            try:
                uid_val = int(uid_raw) if uid_raw is not None and str(uid_raw).strip() != "" else None
            except (TypeError, ValueError):
                uid_val = None
            conf_raw = d.get("similarity") if d.get("similarity") is not None else d.get("confidence")
            on_screen.append(
                {
                    "track_id": d.get("track_id"),
                    "user_id": uid_val,
                    "recognition_status": "RECOGNIZED" if uid_val is not None else "UNKNOWN",
                    "confidence": round(float(conf_raw), 3) if conf_raw is not None else None,
                    "bbox": d.get("bbox"),
                }
            )
        health = slot.health_dict(stream_active=True)
        ws_client.send_live_frame(
            {
                "type": "live_frame",
                "camera_device_id": slot.config.device_id,
                "jpeg_b64": base64.b64encode(buf.tobytes()).decode("ascii"),
                "on_screen": on_screen,
                "person_count": len(on_screen),
                "fps": health["fps"],
                "resolution": f"{fw}x{fh}",
                "timestamp": datetime.now(timezone.utc).replace(tzinfo=None).isoformat() + "Z",
            },
            camera_device_id=slot.config.device_id,
        )

    def _scheduler_loop(self) -> None:
        min_cycle = 1.0 / max(1.0, self.config.hub_inference_target_fps)
        while not self._stop_event.is_set():
            t0 = time.perf_counter()
            step = self.process_next_slot_once()
            if step is None:
                self._stop_event.wait(0.01)
            else:
                elapsed = time.perf_counter() - t0
                remaining = min_cycle - elapsed
                if remaining > 0.001:
                    self._stop_event.wait(remaining)

    def start(self, *, start_sync: bool = True) -> None:
        self._stop_event.clear()
        if self.config.cameras_config_path:
            local_cams = load_local_cameras_config(self.config.cameras_config_path)
            if local_cams:
                logger.info("Loaded %s local hub cameras from %s", len(local_cams), self.config.cameras_config_path)
                self.apply_camera_configs(local_cams)

        if start_sync and self.sync_engine is not None:
            self.sync_engine.start()
            if self.sync_engine.ws_client is not None:
                self.sync_engine.ws_client._on_surveillance_action = self.handle_surveillance_action

        if self._scheduler_thread is None or not self._scheduler_thread.is_alive():
            self._scheduler_thread = threading.Thread(
                target=self._scheduler_loop,
                name="surveillance-hub-scheduler",
                daemon=True,
            )
            self._scheduler_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._scheduler_thread is not None:
            self._scheduler_thread.join(timeout=3.0)
            self._scheduler_thread = None
        with self._slots_lock:
            slots = list(self._slots.values())
            self._slots.clear()
            self._slot_order.clear()
        for slot in slots:
            slot.stop()
        if self.sync_engine is not None:
            self.sync_engine.stop()

    def get_mosaic_tiles(self) -> List[Dict[str, Any]]:
        return [slot.tile_snapshot() for slot in self.get_slots()]


def run_surveillance_hub(
    config: SurveillanceConfig,
    *,
    display: bool = False,
    window_name: str = "Smart Campus Surveillance Hub",
    mirror: bool = False,
) -> None:
    """Run the central multi-camera Surveillance Hub until interrupted (or display closed)."""
    from .utils.visualization import close_display, render_mosaic_grid

    hub = SurveillanceHubManager(config)
    hub.start(start_sync=True)
    logger.info(
        "Surveillance Hub started (display=%s, max_cameras=%s, target_fps=%.1f)",
        display,
        config.hub_max_cameras,
        config.hub_inference_target_fps,
    )
    try:
        while True:
            if display and cv2 is not None:
                canvas = render_mosaic_grid(hub.get_mosaic_tiles(), mirror=mirror)
                cv2.imshow(window_name, canvas)
                key = cv2.waitKey(33) & 0xFF
                if key in (27, ord("q")):
                    break
            else:
                time.sleep(0.25)
    except KeyboardInterrupt:
        logger.info("Surveillance Hub interrupted by user")
    finally:
        hub.stop()
        if display:
            close_display()
