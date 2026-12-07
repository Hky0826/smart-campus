"""Surveillance pipeline orchestrator coordinating YOLOX-M, YuNet, AuraFace, and ByteTrack."""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import numpy as np

try:
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None

from .config import SurveillanceConfig
from .database import SurveillanceUserRepository
from .sync import SurveillanceSyncEngine
from .models.auraface import AuraFaceEmbedder
from .models.scrfd import SCRFDFaceDetector
from .models.yolox import YOLOXPersonDetector
from .models.yunet import YuNetFaceDetector
from .tracking.association import IdentityManager, TrackIdentity
from .tracking.bytetrack import ByteTracker, STrack
from .utils.alignment import FaceAligner
from .utils.matching import TemplateMatcher, FaceTemplate
from .utils.timing import StageTimer

logger = logging.getLogger(__name__)


class SurveillancePipeline:
    """Coordinated surveillance monitoring pipeline.

    Coordinates:
    1. YOLOX-M: Person Detection
    2. ByteTrack: Multi-Object Tracking with persistent track IDs
    3. YuNet: Face Detection within person tracks
    4. AuraFace: 512-d Face Embedding & Template Matching
    5. Identity Persistence: Preserves recognized identity over active track lifetime without redundant re-recognition.
    """

    def __init__(
        self,
        person_detector: YOLOXPersonDetector,
        face_detector: YuNetFaceDetector,
        embedder: AuraFaceEmbedder,
        repository: SurveillanceUserRepository,
        config: Optional[SurveillanceConfig] = None,
        aligner: Optional[FaceAligner] = None,
        matcher: Optional[TemplateMatcher] = None,
        tracker: Optional[ByteTracker] = None,
        identity_manager: Optional[IdentityManager] = None,
        camera_device_id: Optional[str] = None,
    ) -> None:
        self.config = config or SurveillanceConfig()
        self.camera_device_id = (camera_device_id or "").strip() or None
        self.person_detector = person_detector
        self.face_detector = face_detector
        self.embedder = embedder
        self.repository = repository
        self.aligner = aligner or FaceAligner()
        self.matcher = matcher or TemplateMatcher(self.config.recognition_threshold)
        self.tracker = tracker or ByteTracker(
            track_high_thresh=self.config.track_high_thresh,
            track_low_thresh=self.config.track_low_thresh,
            new_track_thresh=self.config.new_track_thresh,
            track_buffer=self.config.track_buffer,
            match_thresh=self.config.match_thresh,
        )
        self.identity_manager = identity_manager or IdentityManager(
            recheck_enabled=self.config.recheck_enabled,
            recheck_interval_frames=self.config.recheck_interval_frames,
            recheck_interval_seconds=self.config.recheck_interval_seconds,
            recheck_confidence_mode=self.config.recheck_confidence_mode,
            recheck_allow_identity_switch=self.config.recheck_allow_identity_switch,
            recheck_switch_margin=self.config.recheck_switch_margin,
            recheck_switch_confirmations=self.config.recheck_switch_confirmations,
            recheck_stop_above_similarity=self.config.recheck_stop_above_similarity,
        )
        self.frame_count = 0
        self._cached_templates: Optional[List[FaceTemplate]] = None
        self._cached_db_stamp: Optional[tuple[int, int, int, int]] = None

    def _current_db_stamp(self) -> Optional[tuple[int, int, int, int]]:
        db_path = getattr(self.repository, "db_path", None)
        if not db_path:
            return None
        path = Path(db_path)
        if not path.exists():
            return None
        try:
            db_st = path.stat()
            wal_path = path.with_name(f"{path.name}-wal")
            if wal_path.exists():
                wal_st = wal_path.stat()
                return (db_st.st_mtime_ns, db_st.st_size, wal_st.st_mtime_ns, wal_st.st_size)
            return (db_st.st_mtime_ns, db_st.st_size, 0, 0)
        except OSError:
            return None

    def load_templates(self, force_reload: bool = False) -> List[FaceTemplate]:
        """Loads user templates from SQLite DB, reloading when DB/WAL files change."""
        current_stamp = self._current_db_stamp()
        stamp_changed = current_stamp is not None and current_stamp != self._cached_db_stamp
        if self._cached_templates is None or force_reload or stamp_changed:
            try:
                self._cached_templates = self.repository.load_templates()
                self._cached_db_stamp = current_stamp
            except Exception:
                logger.exception("Failed to load user face templates from database")
                if self._cached_templates is None:
                    self._cached_templates = []
        return self._cached_templates

    def process_frame(self, frame: np.ndarray) -> Dict[str, Any]:
        """Processes a single video frame through the full surveillance pipeline."""
        timer = StageTimer()
        self.frame_count += 1

        if frame is None or frame.size == 0:
            timer.total()
            return {
                "success": False,
                "mode": "surveillance",
                "person_count": 0,
                "results": [],
                "active_tracks": [],
                "error": "empty_frame",
                "metrics": timer.metrics,
            }

        h, w = frame.shape[:2]

        # Stage 1: Person Detection (YOLOX-M)
        try:
            person_dets = self.person_detector.detect(frame)
        except Exception:
            logger.exception("Person detection (YOLOX-M) failed")
            timer.total()
            return {
                "success": False,
                "mode": "surveillance",
                "person_count": 0,
                "results": [],
                "active_tracks": [],
                "error": "person_detection_failed",
                "metrics": timer.metrics,
            }
        timer.mark("person_detection")

        # Stage 2: Multi-Object Tracking (ByteTrack)
        try:
            active_stracks = self.tracker.update(person_dets)
        except Exception:
            logger.exception("Multi-object tracking (ByteTrack) failed")
            timer.total()
            return {
                "success": False,
                "mode": "surveillance",
                "person_count": len(person_dets),
                "results": [],
                "active_tracks": [],
                "error": "tracking_failed",
                "metrics": timer.metrics,
            }
        timer.mark("bytetrack")

        # Stage 3: Sync & Manage Active Track Identities
        active_track_ids: Set[int] = {t.track_id for t in active_stracks}
        self.identity_manager.update_active_tracks(active_track_ids, frame_id=self.frame_count)

        templates = self.load_templates()
        results: List[Dict[str, Any]] = []
        recognition_latency_ms = 0.0

        for strack in active_stracks:
            track_id = strack.track_id
            person_bbox = [int(round(v)) for v in strack.tlbr]
            # Clip bbox to image bounds
            x1, y1, x2, y2 = person_bbox
            x1, y1 = max(0, min(w, x1)), max(0, min(h, y1))
            x2, y2 = max(0, min(w, x2)), max(0, min(h, y2))
            person_bbox = [x1, y1, x2, y2]

            identity_rec = self.identity_manager.get_identity(track_id)
            was_recognized = identity_rec.is_recognized
            identity_source = "track" if was_recognized else "recognition"
            rec_error: Optional[str] = None
            now_mono = time.monotonic()

            face_bbox_out: Optional[List[int]] = None
            # Run recognition on new tracks AND periodically re-verify recognized tracks
            if self.identity_manager.should_recognize(track_id, frame_id=self.frame_count, now_mono=now_mono):
                rec_start = time.perf_counter()
                if was_recognized:
                    self.identity_manager.record_recheck_attempt(
                        track_id,
                        frame_id=self.frame_count,
                        now_mono=now_mono,
                    )
                person_crop = frame[y1:y2, x1:x2] if (x2 > x1 and y2 > y1) else None

                # Run Face Detection (YuNet) strictly within the person crop; never fall back
                # to full frame, which could hijack another person's face onto this track.
                try:
                    faces = (
                        self.face_detector.detect(person_crop)
                        if (person_crop is not None and person_crop.size > 0)
                        else []
                    )
                except Exception:
                    logger.exception("Face detection (YuNet) failed for track %s", track_id)
                    faces = []
                    rec_error = "face_detection_failed"

                if faces:
                    # Select best face candidate by score
                    best_face = max(faces, key=lambda f: f.score)
                    if best_face.score >= self.config.face_detection_threshold:
                        # Translate face bbox relative to full frame
                        fx1, fy1, fx2, fy2 = best_face.bbox
                        face_bbox = (fx1 + x1, fy1 + y1, fx2 + x1, fy2 + y1)
                        face_lms = best_face.landmarks.copy() if best_face.landmarks is not None else None
                        if face_lms is not None:
                            face_lms[:, 0] += x1
                            face_lms[:, 1] += y1

                        face_bbox_out = [int(round(v)) for v in face_bbox]
                        align_res = self.aligner.align(frame, face_bbox, face_lms)
                        if align_res.success and align_res.aligned_face is not None:
                            try:
                                embedding = self.embedder.embed(align_res.aligned_face)
                                match_res = self.matcher.match(
                                    embedding,
                                    templates,
                                    threshold=self.config.recognition_threshold,
                                )
                                if match_res.matched and match_res.user_id:
                                    identity_rec = self.identity_manager.associate_identity(
                                        track_id=track_id,
                                        user_id=match_res.user_id,
                                        identity=match_res.identity,
                                        similarity=match_res.similarity,
                                        matched_template=match_res.matched_template,
                                        frame_id=self.frame_count,
                                        now_mono=now_mono,
                                    )
                                    identity_source = "recheck" if was_recognized else "recognition"
                                    timestamp = datetime.now(timezone.utc).isoformat()
                                    self._maybe_log_event(frame, person_bbox, identity_rec, timestamp)
                                    if not was_recognized:
                                        logger.info(
                                            "Track %s RECOGNIZED: user=%s (%s) confidence=%.4f (threshold=%.2f)",
                                            track_id,
                                            match_res.identity,
                                            match_res.user_id,
                                            match_res.similarity,
                                            self.config.recognition_threshold,
                                        )
                                else:
                                    if not was_recognized:
                                        logger.info(
                                            "Track %s UNKNOWN: face confidence=%.4f below threshold=%.2f",
                                            track_id,
                                            match_res.similarity,
                                            self.config.recognition_threshold,
                                        )
                            except Exception:
                                logger.exception("Face embedding / matching failed for track %s", track_id)
                                rec_error = "embedding_failed"
                        else:
                            rec_error = f"alignment_failed:{align_res.failure_reason}"

                recognition_latency_ms += (time.perf_counter() - rec_start) * 1000.0

            # Build result dictionary for track
            status = identity_rec.status
            display_identity = identity_rec.identity if status == "recognized" else "unknown"

            track_item = {
                "track_id": track_id,
                "bbox": person_bbox,
                "face_bbox": face_bbox_out,
                "detection_confidence": float(strack.score),
                "identity": display_identity,
                "user_id": identity_rec.user_id if status == "recognized" else None,
                "similarity": float(identity_rec.similarity),
                "confidence": float(identity_rec.similarity) if status == "recognized" else None,
                "peak_similarity": float(identity_rec.peak_similarity),
                "current_similarity": float(identity_rec.current_similarity),
                "check_count": int(identity_rec.check_count),
                "matched_template": identity_rec.matched_template if status == "recognized" else None,
                "status": status,
                "identity_source": identity_source,
                "frame_id": self.frame_count,
            }
            if rec_error:
                track_item["recognition_error"] = rec_error

            results.append(track_item)

        # Fallback: If 0 person tracks were found by YOLOX, run YuNet face detection directly on full frame
        if not results:
            try:
                fallback_faces = self.face_detector.detect(frame)
                for face in fallback_faces:
                    if face.score >= self.config.face_detection_threshold:
                        fb_bbox = [int(round(v)) for v in face.bbox]
                        results.append({
                            "track_id": 0,
                            "bbox": fb_bbox,
                            "face_bbox": fb_bbox,
                            "detection_confidence": float(face.score),
                            "identity": "face_detected",
                            "user_id": None,
                            "similarity": float(face.score),
                            "status": "face_only",
                            "identity_source": "fallback_detection",
                            "frame_id": self.frame_count,
                        })
            except Exception:
                logger.debug("Fallback full-frame face detection failed")

        timer.metrics["recognition_latency_ms"] = round(recognition_latency_ms, 2)
        timer.total()

        return {
            "success": True,
            "mode": "surveillance",
            "person_count": len(person_dets),
            "track_count": len(active_stracks),
            "results": results,
            "active_tracks": [
                {
                    "track_id": t["track_id"],
                    "bbox": t["bbox"],
                    "identity": t["identity"],
                    "user_id": t["user_id"],
                    "status": t["status"],
                }
                for t in results
            ],
            "metrics": timer.metrics,
        }

    def _maybe_log_event(
        self,
        frame: np.ndarray,
        bbox: List[int],
        identity_rec: TrackIdentity,
        timestamp: str,
    ) -> None:
        """Logs initial surveillance recognition (or upgrades unsynced log on significant confidence gain)."""
        if identity_rec.event_logged:
            # Upgrade the pending unsynced SQLite log in-place if re-check improved confidence by >= 0.05
            if (
                identity_rec.logged_log_id is not None
                and identity_rec.similarity >= (identity_rec.logged_similarity + 0.05)
                and hasattr(self.repository, "update_unsynced_surveillance_log")
            ):
                better_img: Optional[str] = None
                if self.config.snapshot_enabled and cv2 is not None:
                    better_img = self._save_snapshot(frame, bbox, identity_rec, timestamp)
                updated = self.repository.update_unsynced_surveillance_log(
                    identity_rec.logged_log_id,
                    confidence_score=identity_rec.similarity,
                    matched_template=identity_rec.matched_template,
                    bbox=bbox,
                    image_path=better_img,
                )
                if updated:
                    identity_rec.logged_similarity = identity_rec.similarity
            return

        image_path: Optional[str] = None
        if self.config.snapshot_enabled and cv2 is not None:
            image_path = self._save_snapshot(frame, bbox, identity_rec, timestamp)

        try:
            log_kwargs: Dict[str, Any] = {
                "user_id": identity_rec.user_id,
                "recognition_status": "RECOGNIZED",
                "confidence_score": identity_rec.similarity,
                "matched_template": identity_rec.matched_template,
                "face_count": 1,
                "bbox": bbox,
                "image_path": image_path,
                "timestamp": timestamp,
            }
            if self.camera_device_id is not None:
                log_kwargs["camera_device_id"] = self.camera_device_id
            log_id = self.repository.log_surveillance_event(**log_kwargs)
            identity_rec.event_logged = True
            identity_rec.logged_log_id = log_id
            identity_rec.logged_similarity = identity_rec.similarity
        except Exception:
            logger.exception("Failed to log surveillance recognition event")

    def _save_snapshot(
        self,
        frame: np.ndarray,
        bbox: List[int],
        identity_rec: TrackIdentity,
        timestamp: str,
    ) -> Optional[str]:
        if cv2 is None or frame is None or frame.size == 0:
            return None

        h, w = frame.shape[:2]
        x1, y1, x2, y2 = bbox
        x1, y1 = max(0, min(w, x1)), max(0, min(h, y1))
        x2, y2 = max(0, min(w, x2)), max(0, min(h, y2))
        if x2 <= x1 or y2 <= y1:
            return None

        crop = frame[y1:y2, x1:x2]
        if crop.size == 0:
            return None

        try:
            snap_dir = Path(self.config.snapshot_dir) / datetime.now(timezone.utc).strftime("%Y%m%d")
            snap_dir.mkdir(parents=True, exist_ok=True)
            safe_ts = timestamp.replace("-", "").replace(":", "").replace(".", "").replace("+", "")
            cam_prefix = (
                "".join(ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in self.camera_device_id)[:32] + "_"
                if self.camera_device_id
                else ""
            )
            filename = f"{cam_prefix}{safe_ts}_track_{identity_rec.track_id}_user_{identity_rec.user_id}.jpg"
            file_path = snap_dir / filename
            if cv2.imwrite(str(file_path), crop):
                return str(file_path)
        except Exception:
            logger.exception("Failed to save snapshot file")

        return None


def load_shared_models(
    config: Optional[SurveillanceConfig] = None,
) -> Tuple[YOLOXPersonDetector, Any, AuraFaceEmbedder]:
    """Load the Hailo person detector, face detector, and face embedder once for reuse."""
    cfg = config or SurveillanceConfig()
    person_detector = YOLOXPersonDetector(
        hef_path=cfg.person_detector_model_path,
        confidence_threshold=cfg.person_detection_threshold,
    )
    if "scrfd" in cfg.face_detector_model_path.name.lower():
        face_detector: Any = SCRFDFaceDetector(
            hef_path=cfg.face_detector_model_path,
            confidence_threshold=cfg.face_detection_threshold,
        )
    else:
        face_detector = YuNetFaceDetector(
            hef_path=cfg.face_detector_model_path,
            confidence_threshold=cfg.face_detection_threshold,
        )
    embedder = AuraFaceEmbedder(
        hef_path=cfg.face_embedder_model_path,
    )
    return person_detector, face_detector, embedder


def build_surveillance_pipeline(
    config: Optional[SurveillanceConfig] = None,
    *,
    camera_device_id: Optional[str] = None,
) -> SurveillancePipeline:
    """Builds SurveillancePipeline with config and models."""
    cfg = config or SurveillanceConfig()
    repository = SurveillanceUserRepository(cfg.database_path, encryption_key=cfg.database_encryption_key)
    person_detector, face_detector, embedder = load_shared_models(cfg)

    return SurveillancePipeline(
        person_detector=person_detector,
        face_detector=face_detector,
        embedder=embedder,
        repository=repository,
        config=cfg,
        camera_device_id=camera_device_id,
    )


class _AsyncInferenceWorker:
    """Runs SurveillancePipeline.process_frame() in a background thread so live display stays smooth."""

    def __init__(self, pipeline: SurveillancePipeline) -> None:
        self._pipeline = pipeline
        self._cond = threading.Condition()
        self._stop = False
        self._pending_frame: Optional[np.ndarray] = None
        self._latest_result: Dict[str, Any] = {"results": [], "person_count": 0, "track_count": 0}
        self._ai_fps: float = 0.0
        self._thread = threading.Thread(target=self._run, name="surveillance-ai-worker", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def submit(self, frame: np.ndarray) -> None:
        with self._cond:
            self._pending_frame = frame
            self._cond.notify()

    def latest(self) -> Tuple[Dict[str, Any], float]:
        with self._cond:
            return self._latest_result, self._ai_fps

    def stop(self) -> None:
        with self._cond:
            self._stop = True
            self._cond.notify_all()
        self._thread.join(timeout=2.0)

    def _run(self) -> None:
        while True:
            with self._cond:
                while self._pending_frame is None and not self._stop:
                    self._cond.wait(timeout=0.2)
                if self._stop:
                    return
                frame = self._pending_frame
                self._pending_frame = None
            t0 = time.perf_counter()
            try:
                res = self._pipeline.process_frame(frame)
            except Exception:
                logger.exception("Async surveillance inference failed on frame")
                continue
            dt = max(time.perf_counter() - t0, 1e-6)
            fps = 1.0 / dt
            with self._cond:
                self._latest_result = res
                self._ai_fps = fps if self._ai_fps == 0.0 else (0.7 * self._ai_fps + 0.3 * fps)


def main() -> None:
    """CLI runner to execute surveillance camera pipeline with live OpenCV display."""
    import argparse
    from .utils.camera import CameraReader
    from .utils.visualization import show_pipeline_result, close_display
    from .utils.logging import configure_logging

    parser = argparse.ArgumentParser(description="Run surveillance monitoring pipeline")
    parser.add_argument(
        "--mode",
        choices=["standalone", "hub"],
        default=None,
        help="Operating mode: 'standalone' (1 processor = 1 camera, default) or 'hub' (1 processor = N cameras)",
    )
    parser.add_argument(
        "--cameras-config",
        default=None,
        help="Path to local JSON cameras config file for hub mode (fallback/offline override)",
    )
    parser.add_argument("--camera", default=None, help="Camera index, 'adb' (Android Camera2), HTTP/RTSP URL, or video file")
    parser.add_argument("--database", default=None, help="SQLite database path")
    display_group = parser.add_mutually_exclusive_group()
    display_group.add_argument(
        "--display",
        dest="display",
        action="store_true",
        default=None,
        help="Show OpenCV window with overlays (default on in standalone, off in hub mode)",
    )
    display_group.add_argument(
        "--no-display",
        dest="display",
        action="store_false",
        help="Run headless without OpenCV display window",
    )
    parser.add_argument("--window-name", default="Smart Campus Surveillance", help="OpenCV display window title")
    parser.add_argument("--mirror", dest="mirror", action="store_true", default=True, help="Mirror displayed frame")
    parser.add_argument("--no-mirror", dest="mirror", action="store_false", help="Do not mirror displayed frame")
    swap_group = parser.add_mutually_exclusive_group()
    swap_group.add_argument("--swap-rb", dest="swap_rb", action="store_true", default=None, help="Swap Red/Blue channels")
    swap_group.add_argument("--no-swap-rb", dest="swap_rb", action="store_false", help="Disable Red/Blue channel swap")
    args = parser.parse_args()

    defaults = SurveillanceConfig()
    resolved_mode = (args.mode or defaults.mode or "standalone").strip().lower()
    if resolved_mode not in {"standalone", "hub"}:
        resolved_mode = "standalone"
    show_display = args.display if args.display is not None else (resolved_mode != "hub")

    config = SurveillanceConfig(
        mode=resolved_mode,
        cameras_config_path=(
            Path(args.cameras_config).expanduser() if args.cameras_config else defaults.cameras_config_path
        ),
        camera=args.camera or defaults.camera,
        database_path=Path(args.database).expanduser() if args.database else defaults.database_path,
    )
    configure_logging(config.log_level)

    if resolved_mode == "hub":
        from .hub import run_surveillance_hub

        run_surveillance_hub(
            config,
            display=bool(show_display),
            window_name=args.window_name,
            mirror=bool(args.mirror),
        )
        return

    pipeline = build_surveillance_pipeline(config)
    camera = CameraReader(config.camera, swap_rb=args.swap_rb)

    if not camera.open():
        logger.error("Could not open camera source: %s", config.camera)
        return

    sync_engine = SurveillanceSyncEngine.from_config(config, pipeline.repository)
    sync_engine.start()

    recorder = None
    if config.clip_recording_enabled:
        from .recorder import SurveillanceClipRecorder

        recorder = SurveillanceClipRecorder(
            config.clip_dir,
            mode=config.clip_recording_mode,
            segment_seconds=config.clip_segment_seconds,
            pre_roll_seconds=config.clip_pre_roll_seconds,
            post_roll_seconds=config.clip_post_roll_seconds,
            target_fps=config.clip_fps,
            on_clip_finalized=pipeline.repository.enqueue_clip,
        )

    def _handle_surveillance_action(action: str, msg: Dict[str, Any]) -> None:
        if action == "manual_record" and recorder is not None:
            recorder.trigger_manual_recording(int(msg.get("duration_seconds") or 30))

    if sync_engine.ws_client is not None:
        sync_engine.ws_client._on_surveillance_action = _handle_surveillance_action

    worker = _AsyncInferenceWorker(pipeline) if show_display else None
    if worker is not None:
        worker.start()

    logger.info("Starting surveillance pipeline loop. Press 'q' or 'ESC' on display window to stop.")
    cam_fps = 0.0
    last_t = time.perf_counter()
    last_qr_check = 0.0
    last_live_push = 0.0
    try:
        while True:
            ok, frame = camera.read_latest()
            if not ok or frame is None:
                ok, frame = camera.read()
                if not ok or frame is None:
                    time.sleep(0.005)
                    continue

            now = time.perf_counter()
            if config.sync_enabled and not sync_engine.device_secret:
                if now - last_qr_check >= 0.5:
                    last_qr_check = now
                    from .sync import scan_qr_and_claim_frame
                    claimed = scan_qr_and_claim_frame(frame, pipeline.repository, sync_engine)
                    if claimed and claimed.get("success"):
                        logger.info("Surveillance camera paired via QR as %s", claimed.get("device_id"))
                time.sleep(0.05)
                continue

            dt = max(now - last_t, 1e-6)
            last_t = now
            inst_fps = 1.0 / dt
            cam_fps = inst_fps if cam_fps == 0.0 else (0.8 * cam_fps + 0.2 * inst_fps)

            if show_display and worker is not None:
                worker.submit(frame)
                result, ai_fps = worker.latest()
                hud = f"LIVE {cam_fps:.1f} FPS | AI {ai_fps:.1f} FPS | Persons: {result.get('person_count', 0)}"
                if not show_pipeline_result(args.window_name, frame, result, mirror=args.mirror, hud_text=hud):
                    break
            else:
                result = pipeline.process_frame(frame)

            detections = result.get("results") or []
            if recorder is not None:
                recorder.process_frame(frame, detections)

            ws_client = sync_engine.ws_client
            if ws_client is not None and ws_client.connected and ws_client.streaming_active and cv2 is not None:
                min_interval = 1.0 / max(1.0, min(config.live_stream_max_fps, ws_client.stream_fps))
                if (now - last_live_push) >= min_interval:
                    last_live_push = now
                    fh, fw = frame.shape[:2]
                    target_w = min(fw, ws_client.stream_width)
                    send_frame = (
                        cv2.resize(frame, (target_w, max(1, int(fh * (target_w / max(1, fw))))))
                        if target_w < fw
                        else frame
                    )
                    ok_jpg, buf = cv2.imencode(
                        ".jpg",
                        send_frame,
                        [int(cv2.IMWRITE_JPEG_QUALITY), int(config.live_stream_jpeg_quality)],
                    )
                    if ok_jpg:
                        import base64 as _b64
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
                        ws_client.send_live_frame(
                            {
                                "type": "live_frame",
                                "jpeg_b64": _b64.b64encode(buf.tobytes()).decode("ascii"),
                                "on_screen": on_screen,
                                "person_count": len(on_screen),
                                "fps": round(cam_fps, 1),
                                "resolution": f"{fw}x{fh}",
                                "timestamp": datetime.now(timezone.utc).replace(tzinfo=None).isoformat() + "Z",
                            }
                        )
    finally:
        if recorder is not None:
            recorder.flush()
        if worker is not None:
            worker.stop()
        sync_engine.stop()
        camera.release()
        if show_display:
            close_display()


if __name__ == "__main__":
    main()
