"""Continuous & event-triggered MP4 footage recorder for surveillance nodes.

Re-exports the canonical implementation from ``shared.edge_common.recorder``.
"""

from shared.edge_common.recorder import (
    ClipAppearance,
    FinalizedClip,
    SurveillanceClipRecorder,
    _SegmentWriter,
)

__all__ = [
    "ClipAppearance",
    "FinalizedClip",
    "SurveillanceClipRecorder",
    "_SegmentWriter",
]
