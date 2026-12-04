from __future__ import annotations

from datetime import datetime, timezone
import json
import numpy as np

from access_control.facial_recognition.src.recorder import EdgeClipRecorder
from access_control.facial_recognition.src.sync import EdgeWebSocketClient, SQLiteEdgeDB, SyncEngine


def test_access_control_clip_recorder_and_sqlite_queue(tmp_path):
    db = SQLiteEdgeDB(tmp_path / "edge.db")
    rec = EdgeClipRecorder(
        tmp_path / "clips",
        segment_seconds=5,
        target_fps=5.0,
        on_clip_finalized=db.enqueue_clip,
    )
    frame = np.zeros((120, 160, 3), dtype=np.uint8)
    base_utc = datetime(2026, 12, 4, 12, 0, 0, tzinfo=timezone.utc)

    assert rec.process_frame(frame, [], now_utc=base_utc, now_mono=10.0) is None
    assert rec.process_frame(
        frame,
        [{"track_id": 3, "user_id": 99, "confidence": 0.92, "bbox": [5, 5, 45, 85]}],
        now_utc=base_utc,
        now_mono=11.5,
    ) is None
    clip = rec.process_frame(
        frame,
        [{"track_id": 3, "user_id": 99, "confidence": 0.95, "bbox": [6, 6, 46, 86]}],
        now_utc=base_utc,
        now_mono=15.2,
    )
    assert clip is not None
    pending = db.get_pending_clips(limit=5)
    assert len(pending) == 1
    assert pending[0]["sync_key"] == clip.sync_key
    appearances = json.loads(pending[0]["appearances_json"])
    assert appearances[0]["user_id"] == 99
    assert appearances[0]["first_seen_offset_sec"] == 1.5

    db.mark_clip_synced(clip.sync_key)
    assert db.get_pending_clips(limit=5) == []


def test_edge_ws_client_stream_commands_and_detection_extraction():
    actions = []
    ws = EdgeWebSocketClient(
        cloud_url="https://example.test",
        device_id="ENTRY-PI5",
        device_secret="secret-0123456789abcdef0123456789abcdef",
        on_deactivate=lambda uid: None,
        on_trigger_sync=lambda: None,
    )
    ws._on_surveillance_action = lambda act, msg: actions.append((act, msg))

    assert ws.streaming_active is False
    ws._handle_message(json.dumps({"type": "start_stream", "fps": 6, "width": 800}))
    assert ws.streaming_active is True
    assert ws.stream_fps == 6.0
    assert ws.stream_width == 800

    ws._handle_message(json.dumps({"type": "stop_stream"}))
    assert ws.streaming_active is False

    dets = SyncEngine._extract_detections(
        {"user_id": "42", "track_id": 5, "similarity": 0.88, "bbox": [10, 20, 100, 120]}
    )
    assert len(dets) == 1
    assert dets[0]["user_id"] == 42
    assert dets[0]["recognition_status"] == "RECOGNIZED"
    assert dets[0]["confidence"] == 0.88
