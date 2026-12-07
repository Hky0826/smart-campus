"""Continuous & manual MP4 footage recorder for Access Control edge devices.

Re-exports the canonical implementation from ``shared.edge_common.recorder``
under the Access Control class names for backwards compatibility.
"""

from shared.edge_common.recorder import (
    ClipAppearance as EdgeClipAppearance,
    FinalizedClip as EdgeFinalizedClip,
    SurveillanceClipRecorder as EdgeClipRecorder,
    _SegmentWriter as _EdgeSegmentWriter,
)

__all__ = [
    "EdgeClipAppearance",
    "EdgeClipRecorder",
    "EdgeFinalizedClip",
    "_EdgeSegmentWriter",
]
