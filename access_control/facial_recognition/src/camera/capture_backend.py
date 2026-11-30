"""Unified camera capture backend supporting Raspberry Pi 5 CSI (IMX219) and V4L2/USB."""

from __future__ import annotations

import glob
import logging
import os
import re
import threading
import time
from typing import Any, Optional, Tuple

logger = logging.getLogger(__name__)

DEFAULT_WIDTH = int(os.getenv("EDGE_CAMERA_WIDTH", "1280"))
DEFAULT_HEIGHT = int(os.getenv("EDGE_CAMERA_HEIGHT", "720"))
DEFAULT_FPS = int(os.getenv("EDGE_CAMERA_FPS", "30"))
DEFAULT_PIXEL_FORMAT = os.getenv("EDGE_CAMERA_FORMAT", "RGB888").strip().upper()
DEFAULT_SWAP_RB = os.getenv("EDGE_CAMERA_SWAP_RB", "false").strip().lower() in {"1", "true", "yes", "on"}
DEFAULT_EXPOSURE_VALUE = float(os.getenv("EDGE_CAMERA_EV", "0.0"))
DEFAULT_BRIGHTNESS = float(os.getenv("EDGE_CAMERA_BRIGHTNESS", "0.0"))
DEFAULT_CONTRAST = float(os.getenv("EDGE_CAMERA_CONTRAST", "1.0"))
DEFAULT_AUTO_EXPOSURE = os.getenv("EDGE_CAMERA_AUTO_EXPOSURE", "true").strip().lower() in {"1", "true", "yes", "on"}
DEFAULT_AE_METERING_MODE = int(os.getenv("EDGE_CAMERA_AE_METERING_MODE", "0"))  # 0 = CentreWeighted
DEFAULT_AE_EXPOSURE_MODE = int(os.getenv("EDGE_CAMERA_AE_EXPOSURE_MODE", "0"))  # 0 = Normal auto-exposure
DEFAULT_AE_CONSTRAINT_MODE = int(os.getenv("EDGE_CAMERA_AE_CONSTRAINT_MODE", "0"))  # 0 = Normal (avoids crushing backlit faces)
DEFAULT_AE_TARGET_LUMA = float(os.getenv("EDGE_CAMERA_AE_TARGET_LUMA", "128.0"))
DEFAULT_AE_TOLERANCE = float(os.getenv("EDGE_CAMERA_AE_TOLERANCE", "20.0"))
DEFAULT_AE_INTERVAL_SECONDS = float(os.getenv("EDGE_CAMERA_AE_INTERVAL_SECONDS", "0.75"))
DEFAULT_AE_MIN_EV = float(os.getenv("EDGE_CAMERA_AE_MIN_EV", "-1.8"))
DEFAULT_AE_MAX_EV = float(os.getenv("EDGE_CAMERA_AE_MAX_EV", "1.8"))
DEFAULT_AE_MAX_CLIP_RATIO = float(os.getenv("EDGE_CAMERA_AE_MAX_CLIP_RATIO", "0.12"))
DEFAULT_AE_MAX_STEP = float(os.getenv("EDGE_CAMERA_AE_MAX_STEP", "0.15"))
DEFAULT_AE_EMA_ALPHA = float(os.getenv("EDGE_CAMERA_AE_EMA_ALPHA", "0.35"))
DEFAULT_AE_FACE_ROI_TTL = float(os.getenv("EDGE_CAMERA_AE_FACE_ROI_TTL", "1.5"))

try:
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None


def sys_platform_is_linux() -> bool:
    """Check if current operating system is Linux."""
    return os.name == "posix" and hasattr(os, "uname") and os.uname().sysname.lower() == "linux"


def is_picamera2_available() -> bool:
    """Check if picamera2 library can be imported."""
    try:
        import picamera2  # noqa: F401
        return True
    except (ImportError, Exception):
        return False


def detect_csi_cameras() -> list[dict[str, Any]]:
    """Query libcamera via Picamera2 to detect connected CSI sensors (e.g. IMX219)."""
    if not is_picamera2_available():
        return []
    try:
        from picamera2 import Picamera2
        info = Picamera2.global_camera_info()
        if isinstance(info, list):
            logger.info("Picamera2 detected %d CSI camera(s): %s", len(info), info)
            return info
    except Exception as exc:
        logger.debug("Picamera2 camera detection query failed: %s", exc)
    return []


def detect_v4l2_devices() -> list[str]:
    """Scan and return available Linux /dev/video* capture device paths."""
    if not sys_platform_is_linux():
        return []

    devices = glob.glob("/dev/video*")
    # Sort naturally by video index: /dev/video0, /dev/video1, ..., /dev/video10
    def _video_idx(path: str) -> int:
        digits = re.findall(r"\d+", path)
        return int(digits[-1]) if digits else 999

    devices.sort(key=_video_idx)

    # Filter/prioritize UVC USB webcams over raw RP1 ISP nodes if sysfs is available
    uvc_devices: list[str] = []
    other_devices: list[str] = []

    for dev in devices:
        dev_name = os.path.basename(dev)
        driver_path = f"/sys/class/video4linux/{dev_name}/device/driver"
        name_path = f"/sys/class/video4linux/{dev_name}/name"
        is_uvc = False
        try:
            if os.path.islink(driver_path) and "uvcvideo" in os.readlink(driver_path):
                is_uvc = True
        except OSError:
            pass

        if not is_uvc:
            try:
                if os.path.isfile(name_path):
                    with open(name_path, "r", encoding="utf-8", errors="ignore") as f:
                        name_content = f.read().lower()
                        # RP1 raw CSI nodes on RPi 5 typically contain rp1-csi2 or pisp
                        if "rp1" in name_content or "pisp" in name_content:
                            continue  # Skip raw RP1 subnodes to avoid V4L2 format errors
            except OSError:
                pass

        if is_uvc:
            uvc_devices.append(dev)
        else:
            other_devices.append(dev)

    return uvc_devices + other_devices


class AdaptiveExposureController:
    """Face-aware, EMA-smoothed closed-loop ExposureValue (EV) trimmer.

    Works alongside libcamera's hardware AEC (`AeEnable=True`). When a fresh face
    bounding box is provided via `set_face_roi()`, meters luminance and highlight
    clipping directly on the face region so bright windows/lamps in the background
    do not crush the face into a dark silhouette. Uses EMA smoothing, wider deadband,
    damped steps, and ISP settling intervals to prevent brightness oscillation.
    """

    def __init__(
        self,
        initial_ev: float = DEFAULT_EXPOSURE_VALUE,
        target_luma: float = DEFAULT_AE_TARGET_LUMA,
        tolerance: float = DEFAULT_AE_TOLERANCE,
        min_ev: float = DEFAULT_AE_MIN_EV,
        max_ev: float = DEFAULT_AE_MAX_EV,
        max_step: float = DEFAULT_AE_MAX_STEP,
        min_delta: float = 0.05,
        interval_seconds: float = DEFAULT_AE_INTERVAL_SECONDS,
        max_clip_ratio: float = DEFAULT_AE_MAX_CLIP_RATIO,
        ema_alpha: float = DEFAULT_AE_EMA_ALPHA,
        face_roi_ttl: float = DEFAULT_AE_FACE_ROI_TTL,
    ) -> None:
        self.target_luma = float(target_luma)
        self.tolerance = float(tolerance)
        self.min_ev = float(min_ev)
        self.max_ev = float(max_ev)
        self.max_step = float(max_step)
        self.min_delta = float(min_delta)
        self.interval_seconds = max(0.0, float(interval_seconds))
        self.max_clip_ratio = float(max_clip_ratio)
        self.ema_alpha = max(0.05, min(1.0, float(ema_alpha)))
        self.face_roi_ttl = max(0.1, float(face_roi_ttl))
        self.current_ev = max(self.min_ev, min(self.max_ev, float(initial_ev)))
        self._last_adjust_ts = 0.0
        self._ema_luma: Optional[float] = None
        self._using_face_roi = False
        self._roi_lock = threading.Lock()
        self._face_roi: Optional[Tuple[int, int, int, int]] = None
        self._face_roi_ts = 0.0

    def set_face_roi(
        self,
        bbox: Optional[list[int] | tuple[int, int, int, int]],
        now: Optional[float] = None,
    ) -> None:
        """Update the active face ROI `[x1, y1, x2, y2]` in frame coordinates."""
        ts = time.monotonic() if now is None else float(now)
        with self._roi_lock:
            if bbox is None or len(bbox) < 4:
                self._face_roi = None
                self._face_roi_ts = 0.0
                return
            try:
                x1, y1, x2, y2 = int(bbox[0]), int(bbox[1]), int(bbox[2]), int(bbox[3])
            except (TypeError, ValueError):
                return
            if x2 > x1 and y2 > y1:
                self._face_roi = (x1, y1, x2, y2)
                self._face_roi_ts = ts

    def _active_face_roi(self, now: float) -> Optional[Tuple[int, int, int, int]]:
        with self._roi_lock:
            if self._face_roi is None:
                return None
            if (now - self._face_roi_ts) > self.face_roi_ttl:
                self._face_roi = None
                return None
            return self._face_roi

    @staticmethod
    def _to_luma(arr: Any) -> Any:
        import numpy as np

        if arr.ndim == 3 and arr.shape[2] >= 3:
            # BGR luminance approximation (Rec. 601)
            return (
                0.114 * arr[:, :, 0].astype(np.float32)
                + 0.587 * arr[:, :, 1].astype(np.float32)
                + 0.299 * arr[:, :, 2].astype(np.float32)
            )
        return arr.astype(np.float32)

    @classmethod
    def measure_frame_luma(
        cls,
        frame: Any,
        face_roi: Optional[Tuple[int, int, int, int]] = None,
    ) -> Tuple[float, float]:
        """Return (metered_luma, highlight_clip_ratio) in [0..255] and [0..1].

        When a valid `face_roi` is provided, meters primarily on the face region
        (using a median/mean blend to resist specular glints) and measures highlight
        clipping strictly on the face ROI so bright backgrounds don't darken faces.
        """
        import numpy as np

        arr = np.asarray(frame)
        if arr.ndim < 2 or arr.size == 0:
            return 128.0, 0.0

        h, w = arr.shape[:2]
        # Fast strided downsampling (~64x48) for center/scene context
        step_y = max(1, h // 48)
        step_x = max(1, w // 64)
        sample = arr[::step_y, ::step_x]
        luma = cls._to_luma(sample)

        sh, sw = luma.shape[:2]
        y0, y1 = sh // 5, max(sh // 5 + 1, (4 * sh) // 5)
        x0, x1 = sw // 5, max(sw // 5 + 1, (4 * sw) // 5)
        center_luma = luma[y0:y1, x0:x1]
        center_mean = float(center_luma.mean())

        if face_roi is not None:
            fx1 = max(0, min(w - 1, int(face_roi[0])))
            fy1 = max(0, min(h - 1, int(face_roi[1])))
            fx2 = max(fx1 + 1, min(w, int(face_roi[2])))
            fy2 = max(fy1 + 1, min(h, int(face_roi[3])))
            if (fx2 - fx1) >= 20 and (fy2 - fy1) >= 20:
                # Inset slightly (10%) to focus on skin/facial features rather than hair/background corners
                pad_x = int((fx2 - fx1) * 0.10)
                pad_y = int((fy2 - fy1) * 0.10)
                crop = arr[fy1 + pad_y : max(fy1 + pad_y + 1, fy2 - pad_y), fx1 + pad_x : max(fx1 + pad_x + 1, fx2 - pad_x)]
                if crop.size > 0:
                    fstep_y = max(1, crop.shape[0] // 32)
                    fstep_x = max(1, crop.shape[1] // 32)
                    face_luma = cls._to_luma(crop[::fstep_y, ::fstep_x])
                    face_metric = 0.6 * float(np.median(face_luma)) + 0.4 * float(face_luma.mean())
                    metered_luma = 0.85 * face_metric + 0.15 * center_mean
                    face_clip_ratio = float((face_luma >= 245.0).mean())
                    return metered_luma, face_clip_ratio

        # Fallback when no face is detected: center-weighted scene metering
        mean_luma = 0.7 * center_mean + 0.3 * float(luma.mean())
        clip_ratio = float((luma >= 245.0).mean())
        return mean_luma, clip_ratio

    def compute_next_ev(self, frame: Any, now: Optional[float] = None) -> Optional[float]:
        """Compute updated ExposureValue if adjustment is needed; return None if unchanged."""
        ts = time.monotonic() if now is None else float(now)
        if self._last_adjust_ts > 0.0 and (ts - self._last_adjust_ts) < self.interval_seconds:
            return None

        face_roi = self._active_face_roi(ts)
        has_face = face_roi is not None
        if has_face != self._using_face_roi:
            # Reset EMA when switching between face metering and idle scene metering
            self._ema_luma = None
            self._using_face_roi = has_face

        raw_luma, clip_ratio = self.measure_frame_luma(frame, face_roi=face_roi)
        if self._ema_luma is None:
            self._ema_luma = raw_luma
        else:
            self._ema_luma = self.ema_alpha * raw_luma + (1.0 - self.ema_alpha) * self._ema_luma
        metered_luma = self._ema_luma

        delta = 0.0

        # Priority 1: Highlight clipping protection (on face ROI when face is present, else scene)
        if clip_ratio > self.max_clip_ratio:
            excess_clip = clip_ratio - self.max_clip_ratio
            clip_step = min(self.max_step, max(0.06, excess_clip * 1.0))
            delta = -clip_step
        # Priority 2: Metered luminance outside deadband
        elif metered_luma > (self.target_luma + self.tolerance):
            error = metered_luma - self.target_luma
            delta = -min(self.max_step, max(0.05, (error / 128.0) * 0.32))
        elif metered_luma < (self.target_luma - self.tolerance) and clip_ratio < (self.max_clip_ratio * 0.6):
            error = self.target_luma - metered_luma
            delta = min(self.max_step, max(0.05, (error / 128.0) * 0.32))

        if abs(delta) < self.min_delta:
            return None

        next_ev = round(max(self.min_ev, min(self.max_ev, self.current_ev + delta)), 2)
        if abs(next_ev - self.current_ev) < self.min_delta:
            return None

        self._last_adjust_ts = ts
        self.current_ev = next_ev
        return next_ev


class Picamera2Capture:
    """OpenCV VideoCapture-compatible wrapper around picamera2 for Raspberry Pi 5 CSI cameras."""

    def __init__(
        self,
        camera_idx: int = 0,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
        fps: int = DEFAULT_FPS,
        pixel_format: str = DEFAULT_PIXEL_FORMAT,
        swap_rb: bool = DEFAULT_SWAP_RB,
        exposure_value: float = DEFAULT_EXPOSURE_VALUE,
        brightness: float = DEFAULT_BRIGHTNESS,
        contrast: float = DEFAULT_CONTRAST,
        auto_exposure: bool = DEFAULT_AUTO_EXPOSURE,
        ae_metering_mode: int = DEFAULT_AE_METERING_MODE,
        ae_exposure_mode: int = DEFAULT_AE_EXPOSURE_MODE,
        ae_constraint_mode: int = DEFAULT_AE_CONSTRAINT_MODE,
    ) -> None:
        self.camera_idx = int(camera_idx)
        self.width = int(width)
        self.height = int(height)
        self.fps = int(fps)
        self.pixel_format = str(pixel_format).strip().upper()
        self.swap_rb = bool(swap_rb)
        self.exposure_value = float(exposure_value)
        self.brightness = float(brightness)
        self.contrast = float(contrast)
        self.auto_exposure = bool(auto_exposure)
        self.ae_metering_mode = int(ae_metering_mode)
        self.ae_exposure_mode = int(ae_exposure_mode)
        self.ae_constraint_mode = int(ae_constraint_mode)
        self._adaptive_ae: Optional[AdaptiveExposureController] = (
            AdaptiveExposureController(initial_ev=self.exposure_value)
            if self.auto_exposure
            else None
        )
        self._picam2 = None
        self._opened = False
        self._camera_model = "unknown"
        self._open()

    def _open(self) -> None:
        try:
            from picamera2 import Picamera2
            self._picam2 = Picamera2(camera_num=self.camera_idx)
            # Query detected model name if available
            try:
                info = Picamera2.global_camera_info()
                if info and len(info) > self.camera_idx:
                    self._camera_model = info[self.camera_idx].get("Model", "CSI Camera")
            except Exception:
                pass

            # In Picamera2 / libcamera:
            # - 'RGB888' outputs memory byte order [B, G, R], which directly matches OpenCV's native BGR format.
            # - 'BGR888' outputs memory byte order [R, G, B].
            controls: dict[str, Any] = {"AeEnable": self.auto_exposure, "AwbEnable": True}
            if self.fps:
                controls["FrameRate"] = self.fps
            controls["ExposureValue"] = self.exposure_value
            if self.brightness != 0.0:
                controls["Brightness"] = self.brightness
            if self.contrast != 1.0:
                controls["Contrast"] = self.contrast
            if self.auto_exposure:
                if self.ae_metering_mode is not None:
                    controls["AeMeteringMode"] = self.ae_metering_mode
                if self.ae_exposure_mode is not None:
                    controls["AeExposureMode"] = self.ae_exposure_mode
                if self.ae_constraint_mode is not None:
                    controls["AeConstraintMode"] = self.ae_constraint_mode

            video_config = self._picam2.create_video_configuration(
                main={"format": self.pixel_format, "size": (self.width, self.height)},
                controls=controls,
            )
            self._picam2.configure(video_config)
            self._picam2.start()
            if controls:
                try:
                    self._picam2.set_controls(controls)
                except Exception as exc:
                    logger.debug("set_controls failed: %s", exc)
            # Allow AEC (auto-exposure) and AWB (auto-white-balance) to converge
            time.sleep(0.5)
            self._opened = True
            logger.info(
                "Picamera2 CSI camera %d (%s) initialized at %dx%d @ %dfps (format=%s, swap_rb=%s, ae=%s, ev=%.2f, brightness=%.2f)",
                self.camera_idx,
                self._camera_model,
                self.width,
                self.height,
                self.fps,
                self.pixel_format,
                self.swap_rb,
                self.auto_exposure,
                self.exposure_value,
                self.brightness,
            )
        except Exception as exc:
            logger.warning("Failed to open Picamera2 CSI camera %d: %s", self.camera_idx, exc)
            self.release()

    def isOpened(self) -> bool:  # noqa: N802 - OpenCV API compliance
        return self._opened and self._picam2 is not None

    def set_face_roi(self, bbox: Optional[list[int] | tuple[int, int, int, int]]) -> None:
        """Forward the latest detected face bounding box to adaptive auto-exposure."""
        if self._adaptive_ae is not None:
            self._adaptive_ae.set_face_roi(bbox)

    def read(self) -> Tuple[bool, Optional[Any]]:
        if not self.isOpened():
            return False, None
        try:
            frame = self._picam2.capture_array("main")
            if frame is None or frame.size == 0:
                return False, None
            if self.swap_rb:
                frame = frame[:, :, ::-1]
            if self._adaptive_ae is not None:
                next_ev = self._adaptive_ae.compute_next_ev(frame)
                if next_ev is not None:
                    try:
                        self._picam2.set_controls({"ExposureValue": next_ev})
                        self.exposure_value = next_ev
                    except Exception as exc:
                        logger.debug("Adaptive auto-exposure set_controls failed: %s", exc)
            return True, frame
        except Exception as exc:
            logger.error("Picamera2 frame capture failed: %s", exc)
            return False, None

    def release(self) -> None:
        if self._picam2 is not None:
            try:
                self._picam2.stop()
            except Exception:
                pass
            try:
                self._picam2.close()
            except Exception:
                pass
            self._picam2 = None
        self._opened = False

    def get(self, prop_id: int) -> float:
        if cv2 is not None:
            if prop_id == cv2.CAP_PROP_FRAME_WIDTH:
                return float(self.width)
            if prop_id == cv2.CAP_PROP_FRAME_HEIGHT:
                return float(self.height)
            if prop_id == cv2.CAP_PROP_FPS:
                return float(self.fps)
        return 0.0

    def set(self, prop_id: int, value: float) -> bool:
        # Accept width/height/fps property changes gracefully
        return True

    @property
    def camera_model(self) -> str:
        return self._camera_model


def parse_camera_source(source: str | int) -> str | int:
    """Normalize camera string identifiers (e.g. '/dev/video4' -> 4, '0' -> 0)."""
    s = str(source).strip()
    if s.startswith("/dev/video"):
        suffix = s.replace("/dev/video", "")
        if suffix.isdigit():
            return int(suffix)
    if s.isdigit():
        return int(s)
    return source


def get_camera_candidates(
    primary_source: str | int | None = None,
    allow_fallbacks: bool = True,
) -> list[str | int]:
    """Build an ordered list of camera candidates for auto-detection and fallback.

    Priority order when source is 'auto' (or unspecified):
      1. Detected CSI cameras via Picamera2 (e.g. 'csi:0' or 'csi')
      2. Detected V4L2 USB devices (e.g. /dev/video4, /dev/video0)
      3. Standard numeric indices (0, 1)

    When an explicit source is configured (e.g. '/dev/video4', 'csi', 0):
      1. Explicit source is always tested first
      2. If allow_fallbacks is True, other detected/fallback devices are appended
    """
    candidates: list[str | int] = []

    def _add(item: str | int) -> None:
        norm = parse_camera_source(item)
        if norm not in candidates and item not in candidates:
            candidates.append(norm)

    configured_raw = str(primary_source or "").strip()
    is_auto = not configured_raw or configured_raw.lower() in {"auto", "default", "none", "detect"}

    # Probe CSI cameras
    csi_detected = detect_csi_cameras()
    csi_candidates: list[str] = []
    if csi_detected:
        for idx in range(len(csi_detected)):
            csi_candidates.append(f"csi:{idx}")
    elif is_picamera2_available() and sys_platform_is_linux():
        csi_candidates.append("csi:0")

    # If explicit non-auto source was specified, prioritize it
    if not is_auto:
        if configured_raw.lower() in {"csi", "picam", "picamera", "picamera2", "imx219"}:
            _add("csi:0")
        else:
            _add(configured_raw)

    # When auto-detecting, CSI is preferred on Raspberry Pi 5
    if is_auto:
        for csi_dev in csi_candidates:
            _add(csi_dev)

    if not allow_fallbacks and not is_auto:
        return candidates

    # Add discovered V4L2 devices
    for vdev in detect_v4l2_devices():
        _add(vdev)

    # If explicit source was given, add CSI as fallback if not already in list
    for csi_dev in csi_candidates:
        _add(csi_dev)

    # Standard fallback devices
    standard_fallbacks = os.getenv(
        "EDGE_CAMERA_FALLBACKS",
        "/dev/video4,/dev/video0,/dev/video1,/dev/video2,/dev/video3,0,1",
    )
    for item in standard_fallbacks.split(","):
        val = item.strip()
        if val:
            _add(val)

    return candidates


detect_available_cameras = get_camera_candidates


def open_single_capture(
    source: str | int,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    fps: int = DEFAULT_FPS,
    fourcc: str = "MJPG",
    pixel_format: str = DEFAULT_PIXEL_FORMAT,
    swap_rb: bool = DEFAULT_SWAP_RB,
    exposure_value: float = DEFAULT_EXPOSURE_VALUE,
    brightness: float = DEFAULT_BRIGHTNESS,
    contrast: float = DEFAULT_CONTRAST,
    auto_exposure: bool = DEFAULT_AUTO_EXPOSURE,
) -> Optional[Any]:
    """Attempt to open a single camera source (either CSI or OpenCV V4L2/stream)."""
    src_str = str(source).strip().lower()

    # 1. CSI / Picamera2 backend
    if src_str.startswith("csi") or src_str in {"picam", "picamera", "picamera2", "imx219"}:
        camera_idx = 0
        if ":" in src_str:
            parts = src_str.split(":", 1)
            if parts[1].isdigit():
                camera_idx = int(parts[1])
        capture = Picamera2Capture(
            camera_idx=camera_idx,
            width=width,
            height=height,
            fps=fps,
            pixel_format=pixel_format,
            swap_rb=swap_rb,
            exposure_value=exposure_value,
            brightness=brightness,
            contrast=contrast,
            auto_exposure=auto_exposure,
        )
        if capture.isOpened():
            return capture
        capture.release()
        return None

    # 2. OpenCV VideoCapture backend (V4L2, USB, RTSP, Video File)
    if cv2 is None:
        logger.error("OpenCV (cv2) is not installed; cannot open V4L2/USB camera source %s", source)
        return None

    parsed_src = parse_camera_source(source)
    backends: list[Optional[int]] = []

    if isinstance(parsed_src, str) and "!" in parsed_src and hasattr(cv2, "CAP_GSTREAMER"):
        backends.append(cv2.CAP_GSTREAMER)
    if sys_platform_is_linux() and isinstance(parsed_src, int) and hasattr(cv2, "CAP_V4L2"):
        backends.append(cv2.CAP_V4L2)
    backends.append(None)

    for backend in backends:
        try:
            cap = cv2.VideoCapture(parsed_src) if backend is None else cv2.VideoCapture(parsed_src, backend)
        except Exception as exc:
            logger.debug("VideoCapture open exception with backend %s for %s: %s", backend, source, exc)
            continue

        if not cap.isOpened():
            cap.release()
            continue

        if isinstance(parsed_src, int):
            try:
                if fourcc and fourcc.upper() not in {"NONE", "AUTO", "DEFAULT"} and len(fourcc) == 4:
                    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*fourcc.upper()))
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
                cap.set(cv2.CAP_PROP_FPS, fps)
                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                if auto_exposure and hasattr(cv2, "CAP_PROP_AUTO_EXPOSURE"):
                    # V4L2 aperture priority (auto) = 3; DirectShow/MSMF auto = 0.75
                    cap.set(cv2.CAP_PROP_AUTO_EXPOSURE, 3 if sys_platform_is_linux() else 0.75)
            except Exception as prop_err:
                logger.debug("Failed to set camera properties on %s: %s", source, prop_err)
            time.sleep(0.5)

        return cap

    return None


def open_camera_capture(
    source: str | int | None = None,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    fps: int = DEFAULT_FPS,
    allow_fallbacks: bool = True,
    test_frames: int = 3,
    auto_exposure: bool = DEFAULT_AUTO_EXPOSURE,
) -> Tuple[Optional[Any], Optional[str | int]]:
    """Open a camera using auto-detection and graceful fallback.

    Tests candidate sources by reading test frames to ensure working streaming.
    Returns:
      (active_capture_object, active_source_identifier) or (None, None)
    """
    candidates = get_camera_candidates(source, allow_fallbacks=allow_fallbacks)
    logger.info("Probing camera candidates in order: %s", candidates)

    for candidate in candidates:
        capture = open_single_capture(
            candidate,
            width=width,
            height=height,
            fps=fps,
            auto_exposure=auto_exposure,
        )
        if capture is None:
            continue

        # Test frame reading to verify sensor actively returns frames
        verified = False
        for _ in range(max(1, test_frames)):
            ok, frame = capture.read()
            if ok and frame is not None:
                verified = True
                break
            time.sleep(0.05)

        if verified:
            source_desc = f"CSI (index {getattr(capture, 'camera_idx', 0)}, model: {getattr(capture, 'camera_model', 'IMX219')})" if isinstance(capture, Picamera2Capture) else f"OpenCV source: {candidate}"
            logger.info("Successfully connected to active camera: %s", source_desc)
            return capture, candidate

        logger.warning("Camera candidate %s opened but failed frame verification; releasing", candidate)
        capture.release()

    return None, None
