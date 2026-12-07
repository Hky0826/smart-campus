"""Visualization tools for rendering detection, track IDs, and recognized identities."""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, List

import numpy as np

if os.environ.get("QT_QPA_PLATFORM", "wayland").lower() in {"", "wayland", "wayland-egl"}:
    os.environ["QT_QPA_PLATFORM"] = "xcb"

try:
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None

logger = logging.getLogger(__name__)


def draw_pipeline_result(
    frame: np.ndarray,
    results: List[Dict[str, Any]],
    mirror: bool = False,
    hud_text: str | None = None,
) -> np.ndarray:
    """Draw bounding boxes, track IDs, and recognized user names on frame."""
    if cv2 is None or frame is None or frame.size == 0:
        return frame

    canvas = frame.copy()
    if mirror:
        canvas = cv2.flip(canvas, 1)

    h, w = canvas.shape[:2]

    for item in results:
        bbox = item.get("bbox", [0, 0, 0, 0])
        x1, y1, x2, y2 = [int(round(v)) for v in bbox]
        if mirror:
            # Adjust coordinates for mirrored frame
            x1, x2 = w - x2, w - x1

        track_id = item.get("track_id", 0)
        identity = item.get("identity", "unknown")
        user_id = item.get("user_id")
        status = item.get("status", "unknown")
        similarity = item.get("similarity", 0.0)

        is_recognized = status == "recognized" and identity != "unknown"

        # Color: Green for recognized person, Cyan for tracking person
        color = (0, 255, 0) if is_recognized else (255, 191, 0)

        # Draw Person Bounding Box
        cv2.rectangle(canvas, (x1, y1), (x2, y2), color, 2)

        # Draw Face Bounding Box if available
        face_bbox = item.get("face_bbox")
        if face_bbox and len(face_bbox) == 4 and any(face_bbox):
            fx1, fy1, fx2, fy2 = [int(round(v)) for v in face_bbox]
            if mirror:
                fx1, fx2 = w - fx2, w - fx1
            cv2.rectangle(canvas, (fx1, fy1), (fx2, fy2), (255, 0, 255), 2)

        # Label text
        if is_recognized:
            label = f"ID:{track_id} | {identity} ({user_id}) [{similarity:.2f}]"
        else:
            label = f"ID:{track_id} | Searching face..."

        # Draw text background
        (text_w, text_h), baseline = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
        text_y1 = max(y1 - text_h - 6, 0)
        cv2.rectangle(canvas, (x1, text_y1), (x1 + text_w + 4, text_y1 + text_h + 6), color, -1)
        cv2.putText(
            canvas,
            label,
            (x1 + 2, text_y1 + text_h + 2),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.5,
            (0, 0, 0),
            1,
            cv2.LINE_AA,
        )

    if hud_text:
        (tw, th), _ = cv2.getTextSize(hud_text, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 1)
        cv2.rectangle(canvas, (8, 8), (18 + tw, 18 + th), (0, 0, 0), -1)
        cv2.putText(canvas, hud_text, (13, 13 + th), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 0), 1, cv2.LINE_AA)

    return canvas


def show_pipeline_result(
    window_name: str,
    frame: np.ndarray,
    result: Dict[str, Any],
    mirror: bool = True,
    hud_text: str | None = None,
) -> bool:
    """Show pipeline output window. Returns False if user pressed ESC or 'q'."""
    if cv2 is None:
        return True

    rendered = draw_pipeline_result(frame, result.get("results", []), mirror=mirror, hud_text=hud_text)
    cv2.imshow(window_name, rendered)
    key = cv2.waitKey(1) & 0xFF
    return key not in (27, ord("q"))


def render_mosaic_grid(
    tiles: List[Dict[str, Any]],
    tile_width: int = 480,
    tile_height: int = 360,
    mirror: bool = False,
) -> np.ndarray:
    """Render multiple camera frames + overlays into an NxM mosaic canvas for Hub --display mode.

    Each tile dict supports: ``name``, ``frame`` (np.ndarray | None), ``results`` (list),
    ``online`` (bool), ``hud_text`` (str | None), ``error`` (str | None).
    """
    import math

    count = max(1, len(tiles))
    cols = max(1, math.ceil(math.sqrt(count)))
    rows = max(1, math.ceil(count / cols))
    canvas = np.zeros((rows * tile_height, cols * tile_width, 3), dtype=np.uint8)
    canvas[:] = (18, 22, 32)

    if not tiles:
        if cv2 is not None:
            cv2.putText(
                canvas,
                "Surveillance Hub: Waiting for cameras...",
                (24, tile_height // 2),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.7,
                (180, 195, 215),
                2,
                cv2.LINE_AA,
            )
        return canvas

    for idx, tile in enumerate(tiles):
        r = idx // cols
        c = idx % cols
        y0, x0 = r * tile_height, c * tile_width
        frame = tile.get("frame")
        name = str(tile.get("name") or f"Camera {idx + 1}")
        hud = tile.get("hud_text") or name

        if frame is not None and getattr(frame, "size", 0) > 0:
            annotated = draw_pipeline_result(
                frame,
                tile.get("results") or [],
                mirror=mirror,
                hud_text=hud,
            )
            if cv2 is not None:
                resized = cv2.resize(annotated, (tile_width, tile_height))
            else:
                resized = np.zeros((tile_height, tile_width, 3), dtype=np.uint8)
        else:
            resized = np.full((tile_height, tile_width, 3), (24, 30, 44), dtype=np.uint8)
            if cv2 is not None:
                status_text = "RECONNECTING..." if not tile.get("online") else "WAITING FOR FRAME..."
                cv2.putText(
                    resized,
                    name[:32],
                    (16, 36),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.65,
                    (226, 232, 240),
                    2,
                    cv2.LINE_AA,
                )
                cv2.putText(
                    resized,
                    status_text,
                    (16, tile_height // 2),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.6,
                    (100, 180, 255),
                    1,
                    cv2.LINE_AA,
                )
                err = tile.get("error")
                if err:
                    cv2.putText(
                        resized,
                        str(err)[:48],
                        (16, tile_height // 2 + 28),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.45,
                        (120, 130, 245),
                        1,
                        cv2.LINE_AA,
                    )

        if cv2 is not None:
            cv2.rectangle(resized, (0, 0), (tile_width - 1, tile_height - 1), (55, 65, 81), 1)
        canvas[y0 : y0 + tile_height, x0 : x0 + tile_width] = resized

    return canvas


def close_display() -> None:
    if cv2 is not None:
        try:
            cv2.destroyAllWindows()
        except Exception:
            pass
