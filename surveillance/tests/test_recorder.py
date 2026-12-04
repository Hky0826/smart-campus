from __future__ import annotations

from datetime import datetime, timezone
import numpy as np

from surveillance.recorder import SurveillanceClipRecorder


def test_continuous_recorder_indexes_appearances_and_rolls_segments(tmp_path):
    finalized = []
    rec = SurveillanceClipRecorder(
        tmp_path / "clips",
        mode="CONTINUOUS",
        segment_seconds=5,
        target_fps=5.0,
        on_clip_finalized=finalized.append,
    )

    frame = np.zeros((120, 160, 3), dtype=np.uint8)
    base_utc = datetime(2026, 12, 4, 10, 0, 0, tzinfo=timezone.utc)

    # Frame at t=0.0s (empty scene)
    assert rec.process_frame(frame, [], now_utc=base_utc, now_mono=100.0) is None
    # Frame at t=1.0s (track 7 starts as UNKNOWN)
    assert rec.process_frame(
        frame,
        [{"track_id": 7, "user_id": None, "confidence": None, "bbox": [10, 10, 50, 90]}],
        now_utc=base_utc,
        now_mono=101.0,
    ) is None
    # Frame at t=2.5s (track 7 recognized as user 42 -> inherits first_seen=1.0s!)
    assert rec.process_frame(
        frame,
        [{"track_id": 7, "user_id": 42, "confidence": 0.89, "bbox": [12, 10, 52, 90]}],
        now_utc=base_utc,
        now_mono=102.5,
    ) is None
    # Frame at t=5.2s (>= segment_seconds=5) -> finalizes clip!
    clip = rec.process_frame(
        frame,
        [{"track_id": 7, "user_id": 42, "confidence": 0.93, "bbox": [14, 10, 54, 90]}],
        now_utc=base_utc,
        now_mono=105.2,
    )

    assert clip is not None
    assert len(finalized) == 1
    assert clip.trigger_type == "CONTINUOUS"
    assert clip.recognized_count == 1
    assert clip.has_unknown is False
    assert len(clip.appearances) == 1
    app = clip.appearances[0]
    assert app["user_id"] == 42
    assert app["first_seen_offset_sec"] == 1.0
    assert app["last_seen_offset_sec"] == 5.2
    assert app["max_confidence"] == 0.93
