"""Tests for continuous face re-verification, confidence refinement, and anti-flicker identity correction."""

from __future__ import annotations

from pathlib import Path
import numpy as np

from surveillance.config import SurveillanceConfig
from surveillance.database import SurveillanceUserRepository
from surveillance.models.yunet import YuNetDetectedFace
from surveillance.pipeline import SurveillancePipeline
from surveillance.tracking.association import IdentityManager


class _MockPersonDetector:
    def __init__(self, detections):
        self.detections = detections

    def detect(self, frame):
        return self.detections


class _MockFaceDetector:
    def __init__(self, faces):
        self.faces = faces

    def detect(self, frame):
        return self.faces


class _DynamicEmbedder:
    def __init__(self, embedding):
        self.embedding = embedding

    def embed(self, aligned_face):
        return self.embedding


def _unit(vec):
    arr = np.asarray(vec, dtype=np.float32)
    return arr / np.linalg.norm(arr)


def test_identity_manager_continuous_recheck_refines_peak_confidence_and_switches():
    mgr = IdentityManager(
        recheck_enabled=True,
        recheck_interval_frames=5,
        recheck_interval_seconds=2.0,
        recheck_confidence_mode="peak",
        recheck_allow_identity_switch=True,
        recheck_switch_margin=0.05,
        recheck_switch_confirmations=2,
        recheck_stop_above_similarity=0.98,
    )

    # Frame 1: initial match at 0.65
    assert mgr.should_recognize(1, frame_id=1, now_mono=10.0) is True
    rec = mgr.associate_identity(1, "101", "Alice", 0.65, matched_template="side", frame_id=1, now_mono=10.0)
    assert rec.similarity == 0.65
    assert rec.peak_similarity == 0.65
    assert rec.check_count == 1
    assert rec.last_update_action == "initial"

    # Frame 3 (< 5 frames and < 2.0s elapsed) -> throttled
    assert mgr.should_recognize(1, frame_id=3, now_mono=10.5) is False

    # Frame 6 (>= 5 frames elapsed) -> recheck due!
    assert mgr.should_recognize(1, frame_id=6, now_mono=10.8) is True
    rec = mgr.associate_identity(1, "101", "Alice", 0.88, matched_template="front", frame_id=6, now_mono=10.8)
    assert rec.similarity == 0.88
    assert rec.peak_similarity == 0.88
    assert rec.current_similarity == 0.88
    assert rec.matched_template == "front"
    assert rec.check_count == 2
    assert rec.last_update_action == "refined"

    # Frame 11: person turns sideways (lower 0.72 match) -> peak stays 0.88, current_similarity is 0.72
    assert mgr.should_recognize(1, frame_id=11, now_mono=11.5) is True
    rec = mgr.associate_identity(1, "101", "Alice", 0.72, matched_template="side", frame_id=11, now_mono=11.5)
    assert rec.similarity == 0.88
    assert rec.peak_similarity == 0.88
    assert rec.current_similarity == 0.72
    assert rec.matched_template == "front"

    # Single noisy mismatch for user 202 below switch margin (0.88 + 0.05 = 0.93) does NOT switch
    rec = mgr.associate_identity(1, "202", "Bob", 0.75, matched_template="front", frame_id=16, now_mono=12.5)
    assert rec.user_id == "101"
    assert rec.last_update_action == "kept"

    # Second consecutive re-check confirming user 202 -> switches cleanly and resets event_logged!
    rec.event_logged = True
    rec = mgr.associate_identity(1, "202", "Bob", 0.80, matched_template="front", frame_id=21, now_mono=13.5)
    assert rec.user_id == "202"
    assert rec.identity == "Bob"
    assert rec.last_update_action == "switched"
    assert rec.event_logged is False


def test_pipeline_continuous_recheck_upgrades_confidence_and_unsynced_log_without_duplicates(tmp_path):
    db_path = Path(tmp_path) / "surv_recheck.db"
    repo = SurveillanceUserRepository(db_path)

    # Register user 99 with basis vector e0
    e0 = np.zeros((512,), dtype=np.float32)
    e0[0] = 1.0
    e1 = np.zeros((512,), dtype=np.float32)
    e1[1] = 1.0
    repo.apply_delta(
        [
            {
                "user_id": 99,
                "is_active": 1,
                "embeddings": [
                    {
                        "template_name": "front",
                        "model_name": "auraface",
                        "embedding": e0.tobytes(),
                    }
                ],
            }
        ]
    )

    config = SurveillanceConfig(
        database_path=db_path,
        snapshot_enabled=False,
        person_detection_threshold=0.3,
        recognition_threshold=0.5,
        recheck_enabled=True,
        recheck_interval_frames=3,
        recheck_interval_seconds=60.0,
    )

    person_det = _MockPersonDetector([np.array([100, 100, 300, 500, 0.95], dtype=np.float32)])
    face_det = _MockFaceDetector(
        [
            YuNetDetectedFace(
                bbox=(120, 110, 220, 210),
                score=0.95,
                landmarks=np.array([[140, 140], [180, 140], [160, 160], [145, 190], [175, 190]]),
            )
        ]
    )
    # Initial embedding has cosine similarity ~0.70 with e0
    embedder = _DynamicEmbedder(_unit(0.70 * e0 + 0.714 * e1))

    pipeline = SurveillancePipeline(
        person_detector=person_det,
        face_detector=face_det,
        embedder=embedder,
        repository=repo,
        config=config,
    )

    frame = np.zeros((640, 640, 3), dtype=np.uint8)

    # Frame 1: Initial match around ~0.70
    r1 = pipeline.process_frame(frame)
    it1 = r1["results"][0]
    assert it1["user_id"] == "99"
    assert it1["identity_source"] == "recognition"
    assert 0.65 <= it1["similarity"] <= 0.75
    assert it1["confidence"] == it1["similarity"]

    # Frames 2 & 3: Throttled -> cached track identity
    r2 = pipeline.process_frame(frame)
    assert r2["results"][0]["identity_source"] == "track"
    r3 = pipeline.process_frame(frame)
    assert r3["results"][0]["identity_source"] == "track"

    # Frame 4 (delta=3 frames): Clear frontal face arrives (~0.97 similarity) -> recheck upgrades confidence!
    embedder.embedding = _unit(0.97 * e0 + 0.243 * e1)
    r4 = pipeline.process_frame(frame)
    it4 = r4["results"][0]
    assert it4["user_id"] == "99"
    assert it4["identity_source"] == "recheck"
    assert it4["similarity"] >= 0.95
    assert it4["peak_similarity"] >= 0.95
    assert it4["check_count"] == 2

    # Unsynced SQLite log should still have ONLY 1 row (no duplicate spam!), upgraded to >= 0.95
    logs = repo.get_unsynced_surveillance_logs()
    assert len(logs) == 1
    assert logs[0]["confidence_score"] >= 0.95

    # Frame 7 (recheck due) with occluded face -> preserves recognized identity!
    face_det.faces = []
    pipeline.process_frame(frame)  # frame 5
    pipeline.process_frame(frame)  # frame 6
    r7 = pipeline.process_frame(frame)  # frame 7
    assert r7["results"][0]["user_id"] == "99"
    assert r7["results"][0]["status"] == "recognized"
    assert r7["results"][0]["similarity"] >= 0.95
