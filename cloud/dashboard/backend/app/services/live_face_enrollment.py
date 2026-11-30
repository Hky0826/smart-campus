"""Hybrid 3D-Yaw + Roll-Derotated-Pitch live face enrollment engine.

Shared by both the Admin Dashboard (/api/iam/users/{id}/enroll-live/*) and the
Self-Service User Face ID Portal (/api/self-enroll/live/*).

Why hybrid?
- For **Yaw (Left / Right)**: OpenCV `cv2.solvePnP(..., SOLVEPNP_SQPNP)` on YuNet's
  5 landmarks is highly accurate because the eye and mouth pairs span a wide
  horizontal baseline.
- For **Pitch (Up / Down)**: 5-point PnP suffers from planar depth ambiguity on
  small vertical tilts, whereas the **roll-derotated nose-to-eye-mouth ratio**
  calibrated against the user's own `front` baseline is strictly monotonic and
  responsive to comfortable 10-15° chin tilts without needing awkward extreme angles.
- **Cross-axis isolation**:
  - Up / Down require facing forward (`|dyaw| <= 12°`), so turning left/right can
    never falsely trigger Up or Down.
  - Left / Right require a reasonably level chin (`|dpitch_ratio| <= 0.11`).
- **Stability hold (`REQUIRED_HOLD_FRAMES = 2`)**: Prevents single-frame twitches
  from triggering accidental captures while staying snappy (~0.6s hold).
"""
from __future__ import annotations

import time
from typing import Any

import cv2
import numpy as np

from app.facial_recognition.alignment import extract_aligned_face

LIVE_GUIDED_POSES: tuple[str, ...] = (
    "front",
    "left_30",
    "right_30",
    "slightly_up",
    "slightly_down",
)

ALL_VALID_LIVE_POSES: frozenset[str] = frozenset({
    "front",
    "left_30",
    "right_30",
    "left_60",
    "right_60",
    "slightly_up",
    "slightly_down",
})

MIN_FACE_SIZE_PX = 75
MIN_BLUR_VARIANCE = 15.0

# Yaw thresholds (degrees from 3D SQPNP)
FRONT_MAX_YAW_DEG = 10.0
FRONT_MAX_ROLL_DEG = 14.0
YAW_TURN_MIN_DEG = 15.0        # comfortable ~15-35 deg left/right turn
YAW_DEEP_MIN_DEG = 28.0        # optional 60-deg pose

# Pitch thresholds (roll-derotated nose-to-eye-mouth ratio + bbox vertical shift)
FRONT_MIN_PITCH_RATIO = 0.36
FRONT_MAX_PITCH_RATIO = 0.64
PITCH_UP_DELTA_RATIO = 0.050    # nose moves UP toward eyes -> ratio decreases
PITCH_DOWN_DELTA_RATIO = 0.060  # clear downward nose-to-mouth shift
PITCH_DOWN_COMBO_RATIO = 0.032  # moderate ratio shift when confirmed by bbox drop
DOWN_EYE_BOX_DELTA = 0.045      # eyes drop lower in face bbox when chin tilts down
DOWN_NOSE_BOX_DELTA = 0.055     # nose drops lower in face bbox when chin tilts down

# Cross-axis isolation limits
MAX_CROSS_PITCH_RATIO_FOR_YAW = 0.12
MAX_CROSS_YAW_FOR_PITCH_DEG = 14.5
MAX_ROLL_DEG = 18.0

# Consecutive matching frames required before snapping a pose
REQUIRED_HOLD_FRAMES = 2

# Canonical 3D face model (mm) in camera-facing coordinates:
# +X = viewer right (subject's left), +Y = down, +Z = into face (away from camera)
_FACE_MODEL_3D = np.array(
    [
        [-32.0, -32.0, 20.0],  # 0: subject's right eye (viewer left)
        [32.0, -32.0, 20.0],   # 1: subject's left eye (viewer right)
        [0.0, 0.0, 0.0],       # 2: nose tip (closest to camera)
        [-25.0, 32.0, 18.0],   # 3: subject's right mouth corner (viewer left)
        [25.0, 32.0, 18.0],    # 4: subject's left mouth corner (viewer right)
    ],
    dtype=np.float64,
)

# In-memory session store keyed by user_id
live_enrollment_sessions: dict[int, dict[str, Any]] = {}
live_enrollment_progress: dict[int, int] = {}


def start_live_session(user_id: int) -> dict[str, Any]:
    session = {
        "crops": {},
        "blurs": {},
        "baseline_yaw_deg": 0.0,
        "baseline_pitch_ratio": 0.52,
        "baseline_eye_in_box": 0.365,
        "baseline_nose_in_box": 0.568,
        "has_baseline": False,
        "hold_pose": None,
        "hold_count": 0,
        "hold_best_crop": None,
        "hold_best_blur": -1.0,
        "hold_yaw_samples": [],
        "hold_pitch_ratio_samples": [],
        "hold_eye_box_samples": [],
        "hold_nose_box_samples": [],
        "started_at": time.time(),
    }
    live_enrollment_sessions[user_id] = session
    live_enrollment_progress.pop(user_id, None)
    return session


def get_live_session(user_id: int) -> dict[str, Any] | None:
    return live_enrollment_sessions.get(user_id)


def clear_live_session(user_id: int) -> None:
    live_enrollment_sessions.pop(user_id, None)
    live_enrollment_progress.pop(user_id, None)


def _reset_hold(session: dict[str, Any], target_pose: str | None = None) -> None:
    session["hold_pose"] = target_pose
    session["hold_count"] = 0
    session["hold_best_crop"] = None
    session["hold_best_blur"] = -1.0
    session["hold_yaw_samples"] = []
    session["hold_pitch_ratio_samples"] = []
    session["hold_eye_box_samples"] = []
    session["hold_nose_box_samples"] = []


def estimate_head_pose(img_shape: tuple[int, ...], landmarks: Any) -> tuple[float, float, float]:
    """Compute (yaw_deg, pitch_ratio, roll_deg) from YuNet's 5 landmarks.

    Conventions (for raw unmirrored camera frames):
      - yaw_deg     > 0 : user turned head to their own LEFT
      - yaw_deg     < 0 : user turned head to their own RIGHT
      - pitch_ratio     : roll-derotated (nose_y - eye_y) / (mouth_y - eye_y)
                          decreases when looking UP, increases when looking DOWN
      - roll_deg        : head tilt sideways
    """
    h, w = int(img_shape[0]), int(img_shape[1])
    pts2d = np.asarray(landmarks, dtype=np.float64).reshape(5, 2).copy()

    # Ensure viewer-left eye is index 0 and viewer-left mouth corner is index 3
    if pts2d[0, 0] > pts2d[1, 0]:
        pts2d[[0, 1]] = pts2d[[1, 0]]
    if pts2d[3, 0] > pts2d[4, 0]:
        pts2d[[3, 4]] = pts2d[[4, 3]]

    roll_rad = float(np.arctan2(pts2d[1, 1] - pts2d[0, 1], pts2d[1, 0] - pts2d[0, 0]))
    roll_deg = float(np.degrees(roll_rad))

    # Roll-derotate all 5 landmarks around eye midpoint for pure vertical pitch_ratio
    eye_mid = (pts2d[0] + pts2d[1]) / 2.0
    c, s = float(np.cos(-roll_rad)), float(np.sin(-roll_rad))
    rot_2d = np.array([[c, -s], [s, c]], dtype=np.float64)
    derot = (pts2d - eye_mid) @ rot_2d.T
    eye_y = (derot[0, 1] + derot[1, 1]) / 2.0
    nose_y = derot[2, 1]
    mouth_y = (derot[3, 1] + derot[4, 1]) / 2.0
    denom_pitch = float(mouth_y - eye_y)
    pitch_ratio = float((nose_y - eye_y) / denom_pitch) if abs(denom_pitch) > 1e-3 else 0.52

    # 3D SQPNP for accurate yaw_deg
    focal = float(max(w, h, 320))
    camera_matrix = np.array(
        [[focal, 0.0, w / 2.0], [0.0, focal, h / 2.0], [0.0, 0.0, 1.0]],
        dtype=np.float64,
    )
    dist_coeffs = np.zeros((4, 1), dtype=np.float64)
    ok, rvec, _tvec = cv2.solvePnP(
        _FACE_MODEL_3D,
        pts2d,
        camera_matrix,
        dist_coeffs,
        flags=cv2.SOLVEPNP_SQPNP,
    )
    if ok:
        rot_mat, _ = cv2.Rodrigues(rvec)
        nose_dir = rot_mat @ np.array([0.0, 0.0, -1.0], dtype=np.float64)
        z_forward = max(1e-4, float(-nose_dir[2]))
        yaw_deg = float(np.degrees(np.arctan2(float(nose_dir[0]), z_forward)))
    else:
        yaw_deg = 0.0

    return yaw_deg, pitch_ratio, roll_deg


def _classify_pose(dyaw: float, dpitch_ratio: float) -> str:
    if abs(dyaw) <= MAX_CROSS_YAW_FOR_PITCH_DEG:
        if dpitch_ratio <= -PITCH_UP_DELTA_RATIO:
            return "slightly_up"
        if dpitch_ratio >= PITCH_DOWN_DELTA_RATIO:
            return "slightly_down"
    if abs(dpitch_ratio) <= MAX_CROSS_PITCH_RATIO_FOR_YAW:
        if dyaw >= YAW_DEEP_MIN_DEG:
            return "left_60"
        if dyaw >= YAW_TURN_MIN_DEG:
            return "left_30"
        if dyaw <= -YAW_DEEP_MIN_DEG:
            return "right_60"
        if dyaw <= -YAW_TURN_MIN_DEG:
            return "right_30"
    if abs(dyaw) <= FRONT_MAX_YAW_DEG and abs(dpitch_ratio) <= 0.08:
        return "front"
    return "transition"


def _evaluate_target_pose(
    target_pose: str,
    yaw_deg: float,
    pitch_ratio: float,
    roll_deg: float,
    base_yaw: float,
    base_pitch_ratio: float,
    deye_box: float = 0.0,
    dnose_box: float = 0.0,
) -> tuple[bool, float, str, str]:
    """Return (matched, alignment_progress_0_to_1, detected_pose, guidance)."""
    dyaw = yaw_deg - base_yaw
    dpitch = pitch_ratio - base_pitch_ratio  # negative = looking UP, positive = looking DOWN
    detected_pose = _classify_pose(dyaw, dpitch)

    if abs(roll_deg) > MAX_ROLL_DEG:
        return False, 0.1, detected_pose, "Keep your head level."

    if target_pose == "front":
        yaw_err = abs(yaw_deg)
        pitch_ok = FRONT_MIN_PITCH_RATIO <= pitch_ratio <= FRONT_MAX_PITCH_RATIO
        if yaw_err <= FRONT_MAX_YAW_DEG and pitch_ok and abs(roll_deg) <= FRONT_MAX_ROLL_DEG:
            return True, 1.0, "front", "Hold still..."
        if yaw_err > FRONT_MAX_YAW_DEG:
            side = "right" if yaw_deg > 0 else "left"
            prog = max(0.1, min(0.85, 1.0 - (yaw_err - FRONT_MAX_YAW_DEG) / 25.0))
            return False, prog, detected_pose, f"Look straight ahead (turn slightly {side})."
        if pitch_ratio < FRONT_MIN_PITCH_RATIO:
            return False, 0.45, detected_pose, "Lower your chin slightly."
        return False, 0.45, detected_pose, "Raise your chin slightly."

    if target_pose == "left_30":
        if abs(dpitch) > MAX_CROSS_PITCH_RATIO_FOR_YAW:
            return False, 0.2, detected_pose, "Keep your chin level while turning left."
        if dyaw >= YAW_TURN_MIN_DEG:
            return True, 1.0, "left_30", "Hold still..."
        if dyaw < -6.0:
            return False, 0.05, detected_pose, "Turn the other way — to your LEFT."
        prog = max(0.05, min(0.9, dyaw / YAW_TURN_MIN_DEG))
        return False, prog, detected_pose, "Turn slightly left."

    if target_pose == "right_30":
        if abs(dpitch) > MAX_CROSS_PITCH_RATIO_FOR_YAW:
            return False, 0.2, detected_pose, "Keep your chin level while turning right."
        if dyaw <= -YAW_TURN_MIN_DEG:
            return True, 1.0, "right_30", "Hold still..."
        if dyaw > 6.0:
            return False, 0.05, detected_pose, "Turn the other way — to your RIGHT."
        prog = max(0.05, min(0.9, (-dyaw) / YAW_TURN_MIN_DEG))
        return False, prog, detected_pose, "Turn slightly right."

    if target_pose == "left_60":
        if abs(dpitch) > MAX_CROSS_PITCH_RATIO_FOR_YAW:
            return False, 0.2, detected_pose, "Keep your chin level while turning left."
        if dyaw >= YAW_DEEP_MIN_DEG:
            return True, 1.0, "left_60", "Hold still..."
        prog = max(0.05, min(0.9, dyaw / YAW_DEEP_MIN_DEG))
        return False, prog, detected_pose, "Turn further left."

    if target_pose == "right_60":
        if abs(dpitch) > MAX_CROSS_PITCH_RATIO_FOR_YAW:
            return False, 0.2, detected_pose, "Keep your chin level while turning right."
        if dyaw <= -YAW_DEEP_MIN_DEG:
            return True, 1.0, "right_60", "Hold still..."
        prog = max(0.05, min(0.9, (-dyaw) / YAW_DEEP_MIN_DEG))
        return False, prog, detected_pose, "Turn further right."

    if target_pose == "slightly_up":
        if abs(dyaw) > MAX_CROSS_YAW_FOR_PITCH_DEG:
            return False, 0.15, detected_pose, "Face forward first, then tilt UP."
        if dpitch <= -PITCH_UP_DELTA_RATIO:
            return True, 1.0, "slightly_up", "Hold still..."
        if dpitch > 0.03:
            return False, 0.05, detected_pose, "Tilt your chin UP (not down)."
        prog = max(0.05, min(0.9, (-dpitch) / PITCH_UP_DELTA_RATIO))
        return False, prog, detected_pose, "Tilt your chin slightly UP."

    if target_pose == "slightly_down":
        if abs(dyaw) > MAX_CROSS_YAW_FOR_PITCH_DEG:
            return False, 0.15, detected_pose, "Face forward first, then tilt DOWN."
        down_by_ratio = dpitch >= PITCH_DOWN_DELTA_RATIO
        down_by_combo = (
            dpitch >= PITCH_DOWN_COMBO_RATIO
            and deye_box >= DOWN_EYE_BOX_DELTA
            and dnose_box >= DOWN_NOSE_BOX_DELTA
        )
        if down_by_ratio or down_by_combo:
            return True, 1.0, "slightly_down", "Hold still..."
        if dpitch < -0.025 and deye_box < 0.01:
            return False, 0.05, detected_pose, "Tilt your chin DOWN (not up)."
        prog_ratio = dpitch / PITCH_DOWN_DELTA_RATIO
        prog_box = min(deye_box / DOWN_EYE_BOX_DELTA, dnose_box / DOWN_NOSE_BOX_DELTA)
        prog = max(0.05, min(0.9, max(prog_ratio * 0.85, prog_box)))
        return False, prog, detected_pose, "Tilt your chin slightly DOWN."

    return False, 0.0, detected_pose, "Look at the camera."


def process_live_frame(
    *,
    user_id: int,
    target_pose: str,
    img: np.ndarray,
    detector: Any,
    force_capture: bool = False,
) -> dict[str, Any]:
    """Detect face, estimate hybrid 3D-yaw + roll-derotated pitch, enforce hold stability."""
    session = live_enrollment_sessions.get(user_id)
    if session is None:
        session = start_live_session(user_id)

    if session.get("hold_pose") != target_pose:
        _reset_hold(session, target_pose)

    faces = detector.detect(img)
    if not faces:
        _reset_hold(session, target_pose)
        return {
            "success": False,
            "face_detected": False,
            "holding": False,
            "hold_count": 0,
            "hold_required": REQUIRED_HOLD_FRAMES,
            "guidance": "Position your face inside the oval.",
            "detected_pose": "none",
            "pose_progress": 0.0,
            "yaw_deg": 0.0,
            "pitch_ratio": 0.52,
            "head_dx": 0.0,
            "head_dy": 0.0,
            "blur_score": 0.0,
            "captured_poses": sorted(session["crops"].keys()),
        }

    faces.sort(
        key=lambda f: (f["bbox"][2] - f["bbox"][0]) * (f["bbox"][3] - f["bbox"][1]),
        reverse=True,
    )
    face = faces[0]
    x1, y1, x2, y2 = [int(v) for v in face["bbox"]]
    h_img, w_img = img.shape[:2]
    x1, y1 = max(0, x1), max(0, y1)
    x2, y2 = min(w_img, x2), min(h_img, y2)
    crop = img[y1:y2, x1:x2]

    if crop.size == 0:
        _reset_hold(session, target_pose)
        return {
            "success": False,
            "face_detected": False,
            "holding": False,
            "hold_count": 0,
            "hold_required": REQUIRED_HOLD_FRAMES,
            "guidance": "Center your face inside the frame.",
            "detected_pose": "none",
            "pose_progress": 0.0,
            "yaw_deg": 0.0,
            "pitch_ratio": 0.52,
            "head_dx": 0.0,
            "head_dy": 0.0,
            "blur_score": 0.0,
            "captured_poses": sorted(session["crops"].keys()),
        }

    w, h = x2 - x1, y2 - y1
    gray_crop = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    blur_score = float(cv2.Laplacian(gray_crop, cv2.CV_64F).var())

    yaw_deg, pitch_ratio, roll_deg = estimate_head_pose(img.shape, face["landmarks"])
    lm = np.asarray(face["landmarks"], dtype=np.float64).reshape(5, 2)
    bbox_h = max(1.0, float(y2 - y1))
    eye_in_box = float(((lm[0, 1] + lm[1, 1]) / 2.0 - y1) / bbox_h)
    nose_in_box = float((lm[2, 1] - y1) / bbox_h)

    base_yaw = float(session.get("baseline_yaw_deg", 0.0)) if session.get("has_baseline") else 0.0
    base_pitch_ratio = float(session.get("baseline_pitch_ratio", 0.52)) if session.get("has_baseline") else 0.52
    base_eye_in_box = float(session.get("baseline_eye_in_box", 0.365)) if session.get("has_baseline") else 0.365
    base_nose_in_box = float(session.get("baseline_nose_in_box", 0.568)) if session.get("has_baseline") else 0.568

    dyaw = yaw_deg - base_yaw
    dpitch = pitch_ratio - base_pitch_ratio
    deye_box = eye_in_box - base_eye_in_box
    dnose_box = nose_in_box - base_nose_in_box

    # Mirrored UI dot (-1..1):
    # turning physical left -> dyaw > 0 -> dot moves LEFT (-x)
    # looking UP            -> dpitch < 0 -> dot moves UP (-y)
    # looking DOWN          -> dpitch > 0 / eyes drop in bbox -> dot moves DOWN (+y)
    head_dx = float(np.clip(-dyaw / 22.0, -1.0, 1.0))
    if dpitch >= 0 or deye_box > 0.015:
        down_signal = max(dpitch / 0.055, deye_box / 0.050, dnose_box / 0.070)
        head_dy = float(np.clip(down_signal, -1.0, 1.0))
    else:
        head_dy = float(np.clip(dpitch / 0.070, -1.0, 1.0))

    if not force_capture and (w < MIN_FACE_SIZE_PX or h < MIN_FACE_SIZE_PX):
        _reset_hold(session, target_pose)
        return {
            "success": False,
            "face_detected": True,
            "holding": False,
            "hold_count": 0,
            "hold_required": REQUIRED_HOLD_FRAMES,
            "guidance": "Move closer to the camera.",
            "detected_pose": "too_far",
            "pose_progress": 0.1,
            "yaw_deg": round(yaw_deg, 1),
            "pitch_ratio": round(pitch_ratio, 3),
            "head_dx": round(head_dx, 3),
            "head_dy": round(head_dy, 3),
            "blur_score": round(blur_score, 1),
            "captured_poses": sorted(session["crops"].keys()),
        }

    if not force_capture and blur_score < MIN_BLUR_VARIANCE:
        _reset_hold(session, target_pose)
        return {
            "success": False,
            "face_detected": True,
            "holding": False,
            "hold_count": 0,
            "hold_required": REQUIRED_HOLD_FRAMES,
            "guidance": "Hold still — image is blurry.",
            "detected_pose": "blurry",
            "pose_progress": 0.15,
            "yaw_deg": round(yaw_deg, 1),
            "pitch_ratio": round(pitch_ratio, 3),
            "head_dx": round(head_dx, 3),
            "head_dy": round(head_dy, 3),
            "blur_score": round(blur_score, 1),
            "captured_poses": sorted(session["crops"].keys()),
        }

    matched, align_progress, detected_pose, guidance = _evaluate_target_pose(
        target_pose=target_pose,
        yaw_deg=yaw_deg,
        pitch_ratio=pitch_ratio,
        roll_deg=roll_deg,
        base_yaw=base_yaw,
        base_pitch_ratio=base_pitch_ratio,
        deye_box=deye_box,
        dnose_box=dnose_box,
    )

    if not matched and not force_capture:
        _reset_hold(session, target_pose)
        return {
            "success": False,
            "face_detected": True,
            "holding": False,
            "hold_count": 0,
            "hold_required": REQUIRED_HOLD_FRAMES,
            "guidance": guidance,
            "detected_pose": detected_pose,
            "pose_progress": round(align_progress * 0.5, 3),
            "yaw_deg": round(yaw_deg, 1),
            "pitch_ratio": round(pitch_ratio, 3),
            "head_dx": round(head_dx, 3),
            "head_dy": round(head_dy, 3),
            "blur_score": round(blur_score, 1),
            "captured_poses": sorted(session["crops"].keys()),
        }

    aligned_crop = extract_aligned_face(img, face)
    if aligned_crop is None or aligned_crop.size == 0:
        _reset_hold(session, target_pose)
        return {
            "success": False,
            "face_detected": True,
            "holding": False,
            "hold_count": 0,
            "hold_required": REQUIRED_HOLD_FRAMES,
            "guidance": "Keep your face well-lit and centered.",
            "detected_pose": detected_pose,
            "pose_progress": 0.2,
            "yaw_deg": round(yaw_deg, 1),
            "pitch_ratio": round(pitch_ratio, 3),
            "head_dx": round(head_dx, 3),
            "head_dy": round(head_dy, 3),
            "blur_score": round(blur_score, 1),
            "captured_poses": sorted(session["crops"].keys()),
        }

    aligned_gray = cv2.cvtColor(aligned_crop, cv2.COLOR_BGR2GRAY)
    aligned_blur = float(cv2.Laplacian(aligned_gray, cv2.CV_64F).var())

    if force_capture:
        if target_pose == "front":
            session["baseline_yaw_deg"] = yaw_deg
            session["baseline_pitch_ratio"] = pitch_ratio
            session["baseline_eye_in_box"] = eye_in_box
            session["baseline_nose_in_box"] = nose_in_box
            session["has_baseline"] = True
        session["crops"][target_pose] = aligned_crop
        session["blurs"][target_pose] = aligned_blur
        _reset_hold(session, None)
        return {
            "success": True,
            "face_detected": True,
            "holding": False,
            "hold_count": REQUIRED_HOLD_FRAMES,
            "hold_required": REQUIRED_HOLD_FRAMES,
            "guidance": "Captured!",
            "detected_pose": target_pose,
            "pose_progress": 1.0,
            "yaw_deg": round(yaw_deg, 1),
            "pitch_ratio": round(pitch_ratio, 3),
            "head_dx": round(head_dx, 3),
            "head_dy": round(head_dy, 3),
            "blur_score": round(blur_score, 1),
            "captured_poses": sorted(session["crops"].keys()),
        }

    session["hold_count"] = int(session.get("hold_count", 0)) + 1
    session["hold_yaw_samples"].append(yaw_deg)
    session["hold_pitch_ratio_samples"].append(pitch_ratio)
    session["hold_eye_box_samples"].append(eye_in_box)
    session["hold_nose_box_samples"].append(nose_in_box)
    if session["hold_best_crop"] is None or aligned_blur >= float(session.get("hold_best_blur", -1.0)):
        session["hold_best_crop"] = aligned_crop
        session["hold_best_blur"] = aligned_blur

    hold_count = session["hold_count"]
    if hold_count < REQUIRED_HOLD_FRAMES:
        hold_frac = hold_count / float(REQUIRED_HOLD_FRAMES)
        return {
            "success": False,
            "face_detected": True,
            "holding": True,
            "hold_count": hold_count,
            "hold_required": REQUIRED_HOLD_FRAMES,
            "guidance": "Hold still...",
            "detected_pose": detected_pose,
            "pose_progress": round(0.5 + hold_frac * 0.45, 3),
            "yaw_deg": round(yaw_deg, 1),
            "pitch_ratio": round(pitch_ratio, 3),
            "head_dx": round(head_dx, 3),
            "head_dy": round(head_dy, 3),
            "blur_score": round(blur_score, 1),
            "captured_poses": sorted(session["crops"].keys()),
        }

    if target_pose == "front":
        session["baseline_yaw_deg"] = float(np.median(session["hold_yaw_samples"]))
        session["baseline_pitch_ratio"] = float(np.median(session["hold_pitch_ratio_samples"]))
        session["baseline_eye_in_box"] = float(np.median(session["hold_eye_box_samples"]))
        session["baseline_nose_in_box"] = float(np.median(session["hold_nose_box_samples"]))
        session["has_baseline"] = True

    session["crops"][target_pose] = session["hold_best_crop"]
    session["blurs"][target_pose] = float(session["hold_best_blur"])
    _reset_hold(session, None)

    return {
        "success": True,
        "face_detected": True,
        "holding": False,
        "hold_count": REQUIRED_HOLD_FRAMES,
        "hold_required": REQUIRED_HOLD_FRAMES,
        "guidance": "Captured!",
        "detected_pose": detected_pose,
        "pose_progress": 1.0,
        "yaw_deg": round(yaw_deg, 1),
        "pitch_ratio": round(pitch_ratio, 3),
        "head_dx": round(head_dx, 3),
        "head_dy": round(head_dy, 3),
        "blur_score": round(blur_score, 1),
        "captured_poses": sorted(session["crops"].keys()),
    }


def prepare_crops_for_commit(user_id: int) -> dict[str, np.ndarray]:
    """Build the final pose -> aligned crop dict including synthetic low_light."""
    session = live_enrollment_sessions.get(user_id)
    if not session or not session.get("crops"):
        raise ValueError("No active enrollment session. Start live enrollment first.")

    crops: dict[str, np.ndarray] = dict(session["crops"])
    if "front" not in crops:
        raise ValueError("Please capture a front-facing photo first.")

    front_crop = crops["front"]
    crops["low_light"] = np.clip(front_crop.astype(np.float32) * 0.4, 0, 255).astype(np.uint8)
    return crops
