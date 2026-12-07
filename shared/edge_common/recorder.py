"""Continuous & event-triggered MP4 footage recorder with per-person timestamp indexing.

Supports:
- CONTINUOUS mode (default): records rolling MP4 segments (default 60s) continuously
  and indexes every person's exact first_seen_offset_sec / last_seen_offset_sec.
- MOTION_PERSON mode: keeps an in-memory pre-roll ring buffer and records clips only
  while people are detected plus a post-roll tail.
- Manual evidence clip triggers on top of either mode.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
import logging
from pathlib import Path
import shutil
import subprocess
import threading
import time
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple
import uuid

import numpy as np

try:
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None

logger = logging.getLogger(__name__)


@dataclass
class ClipAppearance:
    track_id: Optional[int]
    user_id: Optional[int]
    recognition_status: str  # "RECOGNIZED" | "UNKNOWN"
    first_seen_offset_sec: float
    last_seen_offset_sec: float
    max_confidence: Optional[float] = None
    bbox_sample: Optional[List[float]] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "track_id": self.track_id,
            "user_id": self.user_id,
            "recognition_status": self.recognition_status,
            "first_seen_offset_sec": round(float(self.first_seen_offset_sec), 2),
            "last_seen_offset_sec": round(float(self.last_seen_offset_sec), 2),
            "max_confidence": round(float(self.max_confidence), 4) if self.max_confidence is not None else None,
            "bbox_sample": self.bbox_sample,
        }


@dataclass
class FinalizedClip:
    sync_key: str
    start_time: str
    end_time: str
    duration_seconds: float
    file_path: str
    thumbnail_path: Optional[str]
    file_size_bytes: int
    fps: float
    resolution: str
    person_count: int
    recognized_count: int
    has_unknown: bool
    trigger_type: str
    appearances: List[Dict[str, Any]] = field(default_factory=list)


class _SegmentWriter:
    """Writes BGR frames to a browser-playable H.264 MP4 (via ffmpeg) with OpenCV fallback."""

    def __init__(self, output_path: Path, width: int, height: int, fps: float) -> None:
        self.output_path = output_path
        self.width = int(width)
        self.height = int(height)
        self.fps = max(1.0, float(fps))
        self.frame_count = 0
        self._proc: Optional[subprocess.Popen] = None
        self._cv_writer: Any = None
        self._closed = False
        self._open()

    def _open(self) -> None:
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg:
            cmd = [
                ffmpeg,
                "-y",
                "-loglevel",
                "error",
                "-f",
                "rawvideo",
                "-vcodec",
                "rawvideo",
                "-pix_fmt",
                "bgr24",
                "-s",
                f"{self.width}x{self.height}",
                "-r",
                f"{self.fps:.2f}",
                "-i",
                "-",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-crf",
                "28",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                str(self.output_path),
            ]
            try:
                self._proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                )
                return
            except OSError:
                self._proc = None

        if cv2 is not None:
            for fourcc_name in ("avc1", "mp4v"):
                writer = cv2.VideoWriter(
                    str(self.output_path),
                    cv2.VideoWriter_fourcc(*fourcc_name),
                    self.fps,
                    (self.width, self.height),
                )
                if writer.isOpened():
                    self._cv_writer = writer
                    return
                writer.release()

    def write(self, frame: np.ndarray) -> None:
        if self._closed or frame is None or frame.size == 0:
            return
        fh, fw = frame.shape[:2]
        if fw != self.width or fh != self.height:
            if cv2 is not None:
                frame = cv2.resize(frame, (self.width, self.height))
            else:
                return
        if self._proc is not None and self._proc.stdin is not None:
            try:
                self._proc.stdin.write(frame.tobytes())
                self.frame_count += 1
                return
            except (BrokenPipeError, OSError):
                self._proc = None
        if self._cv_writer is not None:
            self._cv_writer.write(frame)
            self.frame_count += 1

    def close(self) -> int:
        if self._closed:
            return self.output_path.stat().st_size if self.output_path.exists() else 0
        self._closed = True
        if self._proc is not None:
            try:
                if self._proc.stdin:
                    self._proc.stdin.close()
                self._proc.wait(timeout=15)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None
        if self._cv_writer is not None:
            try:
                self._cv_writer.release()
            except Exception:
                pass
            self._cv_writer = None
        return self.output_path.stat().st_size if self.output_path.exists() else 0


class SurveillanceClipRecorder:
    """Records continuous or event-triggered MP4 segments and indexes per-person timestamps."""

    def __init__(
        self,
        clip_dir: str | Path,
        *,
        mode: str = "CONTINUOUS",
        segment_seconds: int = 60,
        pre_roll_seconds: int = 5,
        post_roll_seconds: int = 5,
        target_fps: float = 10.0,
        on_clip_finalized: Optional[Callable[[FinalizedClip], None]] = None,
    ) -> None:
        self.clip_dir = Path(clip_dir)
        self.mode = (mode or "CONTINUOUS").strip().upper()
        self.segment_seconds = max(5, int(segment_seconds))
        self.pre_roll_seconds = max(0, int(pre_roll_seconds))
        self.post_roll_seconds = max(1, int(post_roll_seconds))
        self.target_fps = max(1.0, float(target_fps))
        self.on_clip_finalized = on_clip_finalized

        self._lock = threading.Lock()
        self._min_frame_interval = 1.0 / self.target_fps
        self._last_written_mono = 0.0

        max_pre_frames = max(1, int(self.pre_roll_seconds * self.target_fps))
        self._pre_roll: Deque[Tuple[float, np.ndarray]] = deque(maxlen=max_pre_frames)

        self._writer: Optional[_SegmentWriter] = None
        self._clip_start_utc: Optional[datetime] = None
        self._clip_start_mono: float = 0.0
        self._last_person_mono: float = 0.0
        self._trigger_type: str = self.mode if self.mode in {"CONTINUOUS", "MOTION_PERSON"} else "CONTINUOUS"
        self._manual_until_mono: float = 0.0
        self._thumbnail_path: Optional[Path] = None
        self._thumbnail_saved: bool = False
        self._resolution: str = ""
        # Keyed by ("user", user_id) for recognized or ("track", track_id) for unknown
        self._appearances: Dict[Tuple[str, Any], ClipAppearance] = {}

    def trigger_manual_recording(self, duration_seconds: int = 30) -> None:
        """Force recording for at least `duration_seconds` with trigger_type=MANUAL."""
        with self._lock:
            now_mono = time.monotonic()
            self._manual_until_mono = max(self._manual_until_mono, now_mono + max(5, int(duration_seconds)))
            if self._writer is not None:
                self._trigger_type = "MANUAL"

    def process_frame(
        self,
        frame: np.ndarray,
        detections: List[Dict[str, Any]],
        *,
        now_utc: Optional[datetime] = None,
        now_mono: Optional[float] = None,
    ) -> Optional[FinalizedClip]:
        """Ingest a camera frame and its recognition results; returns FinalizedClip when a segment closes."""
        if frame is None or frame.size == 0:
            return None

        ts_utc = now_utc or datetime.now(timezone.utc)
        ts_mono = time.monotonic() if now_mono is None else float(now_mono)

        with self._lock:
            # Throttle writes to target_fps so CPU & disk usage remain bounded
            if self._last_written_mono > 0 and (ts_mono - self._last_written_mono) < self._min_frame_interval * 0.85:
                if self._writer is not None and detections:
                    self._update_appearances(detections, ts_mono)
                return None
            self._last_written_mono = ts_mono

            has_people = len(detections) > 0
            manual_active = ts_mono < self._manual_until_mono
            if has_people:
                self._last_person_mono = ts_mono

            should_record = self.mode == "CONTINUOUS" or has_people or manual_active

            if self._writer is None:
                if not should_record:
                    if self.pre_roll_seconds > 0:
                        self._pre_roll.append((ts_mono, frame.copy()))
                    return None
                trigger = "MANUAL" if manual_active else ("CONTINUOUS" if self.mode == "CONTINUOUS" else "MOTION_PERSON")
                self._start_segment(frame, ts_utc, ts_mono, trigger)

            assert self._writer is not None
            self._writer.write(frame)

            if detections:
                self._update_appearances(detections, ts_mono)
                if not self._thumbnail_saved:
                    self._save_thumbnail(frame)
            elif not self._thumbnail_saved and self._writer.frame_count >= 1:
                self._save_thumbnail(frame)

            elapsed = ts_mono - self._clip_start_mono
            should_finalize = False
            if elapsed >= self.segment_seconds:
                should_finalize = True
            elif (
                self.mode != "CONTINUOUS"
                and not manual_active
                and not has_people
                and (ts_mono - self._last_person_mono) >= self.post_roll_seconds
            ):
                should_finalize = True

            if should_finalize:
                return self._finalize_segment(ts_utc, ts_mono)
            return None

    def flush(self, *, now_utc: Optional[datetime] = None, now_mono: Optional[float] = None) -> Optional[FinalizedClip]:
        """Finalize any currently open clip (e.g. on service shutdown)."""
        with self._lock:
            if self._writer is None:
                return None
            return self._finalize_segment(
                now_utc or datetime.now(timezone.utc),
                time.monotonic() if now_mono is None else float(now_mono),
            )

    def _start_segment(
        self,
        frame: np.ndarray,
        ts_utc: datetime,
        ts_mono: float,
        trigger: str,
    ) -> None:
        h, w = frame.shape[:2]
        self._resolution = f"{w}x{h}"
        day_dir = self.clip_dir / ts_utc.strftime("%Y-%m-%d")
        day_dir.mkdir(parents=True, exist_ok=True)
        clip_id_str = f"{ts_utc.strftime('%H%M%S')}_{uuid.uuid4().hex[:8]}"
        mp4_path = day_dir / f"clip_{clip_id_str}.mp4"
        self._thumbnail_path = day_dir / f"clip_{clip_id_str}.jpg"
        self._thumbnail_saved = False
        self._writer = _SegmentWriter(mp4_path, w, h, self.target_fps)
        self._trigger_type = trigger
        self._appearances = {}

        if self.mode != "CONTINUOUS" and self._pre_roll:
            first_mono = self._pre_roll[0][0]
            pre_offset = max(0.0, ts_mono - first_mono)
            self._clip_start_mono = first_mono
            self._clip_start_utc = datetime.fromtimestamp(ts_utc.timestamp() - pre_offset, tz=timezone.utc)
            for _, buffered_frame in self._pre_roll:
                self._writer.write(buffered_frame)
            self._pre_roll.clear()
        else:
            self._clip_start_mono = ts_mono
            self._clip_start_utc = ts_utc

    def _save_thumbnail(self, frame: np.ndarray) -> None:
        if cv2 is None or self._thumbnail_path is None:
            return
        try:
            h, w = frame.shape[:2]
            scale = min(1.0, 480.0 / max(1, w))
            thumb = cv2.resize(frame, (int(w * scale), int(h * scale))) if scale < 1.0 else frame
            cv2.imwrite(str(self._thumbnail_path), thumb, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
            self._thumbnail_saved = True
        except Exception:
            logger.debug("Failed to write clip thumbnail", exc_info=True)

    def _update_appearances(self, detections: List[Dict[str, Any]], ts_mono: float) -> None:
        offset = max(0.0, ts_mono - self._clip_start_mono)
        for det in detections:
            uid = det.get("user_id")
            track_id = det.get("track_id")
            status = "RECOGNIZED" if uid is not None else "UNKNOWN"
            conf = det.get("confidence")
            bbox = det.get("bbox")

            key = ("user", int(uid)) if uid is not None else ("track", track_id if track_id is not None else -1)
            existing = self._appearances.get(key)
            if existing is None:
                # If a track previously started as UNKNOWN and just got recognized, upgrade its first_seen!
                if uid is not None and track_id is not None:
                    prev_unknown = self._appearances.pop(("track", track_id), None)
                    first_off = prev_unknown.first_seen_offset_sec if prev_unknown else offset
                else:
                    first_off = offset
                self._appearances[key] = ClipAppearance(
                    track_id=int(track_id) if track_id is not None else None,
                    user_id=int(uid) if uid is not None else None,
                    recognition_status=status,
                    first_seen_offset_sec=first_off,
                    last_seen_offset_sec=offset,
                    max_confidence=float(conf) if conf is not None else None,
                    bbox_sample=[round(float(x), 1) for x in bbox] if isinstance(bbox, (list, tuple)) else None,
                )
            else:
                existing.last_seen_offset_sec = max(existing.last_seen_offset_sec, offset)
                if conf is not None:
                    c_val = float(conf)
                    if existing.max_confidence is None or c_val > existing.max_confidence:
                        existing.max_confidence = c_val

    def _finalize_segment(self, ts_utc: datetime, ts_mono: float) -> Optional[FinalizedClip]:
        writer = self._writer
        self._writer = None
        if writer is None:
            return None

        file_size = writer.close()
        start_utc = self._clip_start_utc or ts_utc
        duration = max(0.1, round(ts_mono - self._clip_start_mono, 2))
        appearances_list = [a.to_dict() for a in self._appearances.values()]
        recognized_count = sum(1 for a in self._appearances.values() if a.recognition_status == "RECOGNIZED")
        has_unknown = any(a.recognition_status == "UNKNOWN" for a in self._appearances.values())

        clip = FinalizedClip(
            sync_key=uuid.uuid4().hex,
            start_time=start_utc.replace(tzinfo=None).isoformat(),
            end_time=ts_utc.replace(tzinfo=None).isoformat(),
            duration_seconds=duration,
            file_path=str(writer.output_path),
            thumbnail_path=str(self._thumbnail_path) if self._thumbnail_saved and self._thumbnail_path else None,
            file_size_bytes=file_size,
            fps=self.target_fps,
            resolution=self._resolution,
            person_count=len(appearances_list),
            recognized_count=recognized_count,
            has_unknown=has_unknown,
            trigger_type=self._trigger_type,
            appearances=appearances_list,
        )
        self._appearances = {}
        self._thumbnail_path = None
        self._thumbnail_saved = False

        if self.on_clip_finalized is not None:
            try:
                self.on_clip_finalized(clip)
            except Exception:
                logger.exception("on_clip_finalized callback failed")
        return clip
