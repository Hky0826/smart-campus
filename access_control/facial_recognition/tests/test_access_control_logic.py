import unittest

import numpy as np

from access_control.facial_recognition.src.config import AccessControlConfig
from access_control.facial_recognition.src.face.alignment import AlignmentResult
from access_control.facial_recognition.src.face.matching import FaceTemplate
from access_control.facial_recognition.src.face.pad import PADResult
from access_control.facial_recognition.src.face.quality import FaceQualityResult
from access_control.facial_recognition.src.face.spoofing import SpoofResult
from access_control.facial_recognition.src.face.types import AuthenticationResult, DetectedFace
from access_control.facial_recognition.src.pipelines.access_control import AccessControlPipeline


LANDMARKS = np.array([[30, 35], [60, 35], [45, 50], [34, 65], [56, 65]], dtype=np.float32)


class FakePAD:
    def __init__(self, state="live", score=0.95):
        self.state = state
        self.score = score
        self.model_version = "fake"
        self.threshold = 0.75

    def check(self, frame, face):
        return PADResult(self.state, self.score, self.model_version, self.threshold)


class FakeDetector:
    def __init__(self, faces):
        self.faces = faces

    def detect(self, frame):
        return self.faces


class FakeEmbedder:
    def __init__(self, vectors):
        vectors = np.asarray(vectors, dtype=np.float32)
        self.vectors = [vectors] if vectors.ndim == 1 else list(vectors)
        self.index = 0

    def embed(self, face_image):
        vector = self.vectors[min(self.index, len(self.vectors) - 1)]
        self.index += 1
        return vector


class FakeRepository:
    def __init__(self, templates):
        self.templates = templates
        self.events = []

    def load_templates(self):
        return self.templates

    def log_auth_event(self, user_id, status, confidence):
        self.events.append((user_id, status, confidence))


class FailingLogRepository(FakeRepository):
    def log_auth_event(self, user_id, status, confidence, image_path=None):
        raise RuntimeError("database unavailable")


class FakeSpoof:
    def __init__(self, state="live"):
        self.state = state
        self.calls = 0
        self.resets = 0

    def check(self, frame, face):
        self.calls += 1
        return SpoofResult(self.state, 0.9, "test")

    def reset(self):
        self.resets += 1


class FakeClock:
    def __init__(self, now=100.0):
        self.now = now

    def monotonic(self):
        return self.now

    def advance(self, seconds=0.1):
        self.now += seconds


class AlwaysQuality:
    def check(self, frame, face):
        return FaceQualityResult(True, overall_score=0.9)


class PassAligner:
    def align(self, frame, face):
        return AlignmentResult(True, np.zeros((112, 112, 3), dtype=np.uint8), np.eye(2, 3, dtype=np.float32))


class FailAligner:
    def align(self, frame, face):
        return AlignmentResult(False, failure_reason="invalid_landmarks")


def face(x1=10, y1=10, x2=80, y2=80, landmarks=LANDMARKS):
    shifted = None if landmarks is None else np.asarray(landmarks, dtype=np.float32) + [x1 - 10, y1 - 10]
    return DetectedFace([x1, y1, x2, y2], 0.9, shifted)


class AccessControlLogicTests(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((120, 120, 3), dtype=np.uint8)
        self.clock = FakeClock()

    def pipeline(
        self,
        faces,
        vectors,
        templates,
        *,
        samples=1,
        max_samples=None,
        stable_frames=1,
        spoof="live",
        aligner=None,
        pad_smooth_frames=None,
        pad_required=None,
        pad_deny_streak=1,
        no_match_deny_grace_seconds=0.0,
        pad_detector=None,
    ):
        config_kwargs = {
            "recognition_threshold": 0.75,
            "recognition_delay_seconds": 0.0,
            "min_embedding_samples": samples,
            "max_embedding_samples": max_samples if max_samples is not None else max(samples, 3),
            "no_match_deny_grace_seconds": no_match_deny_grace_seconds,
            "min_stable_frames": stable_frames,
            "min_stable_duration_ms": 0,
            "pad_smooth_frames": pad_smooth_frames if pad_smooth_frames is not None else stable_frames,
            "pad_deny_streak": pad_deny_streak,
        }
        if pad_required is not None:
            config_kwargs["pad_required"] = pad_required
        config = AccessControlConfig(**config_kwargs)
        return AccessControlPipeline(
            FakeDetector(faces), FakeEmbedder(vectors), FakeRepository(templates), config,
            aligner=aligner or PassAligner(), spoof_detector=FakeSpoof(spoof),
            pad_detector=pad_detector or FakePAD(spoof),
            quality_checker=AlwaysQuality(), clock=self.clock.monotonic,
        )

    def test_access_control_uses_onnx_models(self):
        self.assertEqual(AccessControlConfig().detector_model_path.name, "face_detection_yunet_2023mar_int8bq.onnx")
        self.assertEqual(AccessControlConfig().embedding_model_path.name, "face_recognition_sface_2021dec.onnx")

    def test_multiple_faces_selects_closest_face(self):
        small_face = face(10, 10, 40, 40)
        large_face = face(20, 20, 100, 100)
        template = FaceTemplate("user_001", np.array([1.0, 0.0]), "front")
        pipeline = self.pipeline([small_face, large_face], [1, 0], [template])
        result = pipeline.process_frame(self.frame)
        self.assertEqual(result["face_count"], 1)
        self.assertEqual(result["bbox"], [20, 20, 100, 100])
        self.assertEqual(result["bboxes"], [[20, 20, 100, 100]])
        self.assertEqual(result["authentication_result"], AuthenticationResult.GRANT.value)

    def test_unstable_track_retries_before_liveness(self):
        pipeline = self.pipeline([face()], [1, 0], [], stable_frames=2)
        result = pipeline.process_frame(self.frame)
        self.assertEqual(result["authentication_result"], AuthenticationResult.RETRY_UNSTABLE_TRACK.value)

    def test_invalid_landmarks_retry_alignment(self):
        pipeline = self.pipeline([face(landmarks=None)], [1, 0], [], aligner=FailAligner())
        result = pipeline.process_frame(self.frame)
        self.assertEqual(result["authentication_result"], AuthenticationResult.RETRY_ALIGNMENT.value)

    def test_describe_faces_skips_alignment_failure_without_raising(self):
        pipeline = self.pipeline([face(landmarks=None)], [1, 0], [], aligner=FailAligner())

        result = pipeline.describe_faces(self.frame, include_embeddings=True)

        self.assertEqual(result["face_count"], 1)
        self.assertFalse(result["faces"][0]["alignment_passed"])
        self.assertNotIn("embedding", result["faces"][0])

    def test_spoof_is_not_reported_as_identity_failure(self):
        pipeline = self.pipeline([face()], [1, 0], [], spoof="spoof")
        result = pipeline.process_frame(self.frame)
        self.assertEqual(result["authentication_result"], AuthenticationResult.DENY_SPOOF.value)
        self.assertFalse(result["spoofing_passed"])

    def test_collects_multiple_frames_before_grant(self):
        template = FaceTemplate("user_001", np.array([1.0, 0.0]), "front")
        pipeline = self.pipeline([face()], [[1, 0], [0.99, 0.01], [0.98, 0.02]], [template], samples=3)
        results = []
        for _ in range(3):
            results.append(pipeline.process_frame(self.frame))
            self.clock.advance()
        self.assertEqual(results[0]["authentication_result"], AuthenticationResult.RETRY_INSUFFICIENT_SAMPLES.value)
        self.assertEqual(results[1]["authentication_result"], AuthenticationResult.RETRY_INSUFFICIENT_SAMPLES.value)
        self.assertEqual(results[2]["authentication_result"], AuthenticationResult.GRANT.value)
        self.assertEqual(results[2]["sample_count"], 3)

    def test_detector_miss_preserves_track_history(self):
        template = FaceTemplate("user_001", np.array([1.0, 0.0]))
        detector = FakeDetector([face()])
        pipeline = self.pipeline(detector.faces, [1, 0], [template], samples=2)
        pipeline.detector = detector
        first = pipeline.process_frame(self.frame)
        detector.faces = []
        missed = pipeline.process_frame(self.frame)
        detector.faces = [face()]
        resumed = pipeline.process_frame(self.frame)
        self.assertEqual(first["sample_count"], 1)
        self.assertEqual(missed["authentication_result"], AuthenticationResult.RETRY_NO_FACE.value)
        self.assertEqual(resumed["authentication_result"], AuthenticationResult.GRANT.value)

    def test_track_replacement_resets_samples_and_liveness(self):
        template = FaceTemplate("user_001", np.array([1.0, 0.0]))
        detector = FakeDetector([face()])
        pipeline = self.pipeline(detector.faces, [1, 0], [template], samples=2)
        pipeline.detector = detector
        first = pipeline.process_frame(self.frame)
        detector.faces = [face(85, 20, 115, 70)]
        replaced = pipeline.process_frame(self.frame)
        self.assertEqual(first["sample_count"], 1)
        self.assertEqual(replaced["sample_count"], 1)
        self.assertNotEqual(first.get("track_id"), replaced.get("track_id"))

    def test_access_control_filters_templates(self):
        templates = [
            FaceTemplate("user_001", np.array([1.0, 0.0]), "front"),
            FaceTemplate("user_001", np.array([0.0, 1.0]), "low_light"),
            FaceTemplate("user_002", np.array([0.5, 0.5]), "right_60"),
        ]
        detector = FakeDetector([face()])
        # Match against right_60 which should be filtered out. Since max_embedding_samples is 3,
        # we process 3 frames to reach terminal state.
        pipeline = self.pipeline(detector.faces, [0.5, 0.5], templates, samples=1)
        pipeline.process_frame(self.frame)
        pipeline.process_frame(self.frame)
        result = pipeline.process_frame(self.frame)
        self.assertEqual(result["authentication_result"], AuthenticationResult.DENY_NO_MATCH.value)

        # Match against low_light which is not filtered out, so it should grant (as user_001 has low_light)
        pipeline = self.pipeline(detector.faces, [0.0, 1.0], templates, samples=1)
        result = pipeline.process_frame(self.frame)
        self.assertEqual(result["authentication_result"], AuthenticationResult.GRANT.value)

    def test_access_grant_survives_auth_log_failure(self):
        config = AccessControlConfig(
            recognition_threshold=0.75,
            recognition_delay_seconds=0.0,
            min_embedding_samples=1,
            max_embedding_samples=3,
            min_stable_frames=1,
            min_stable_duration_ms=0,
            pad_smooth_frames=1,
            snapshot_enabled=False,
        )
        pipeline = AccessControlPipeline(
            FakeDetector([face()]),
            FakeEmbedder([1, 0]),
            FailingLogRepository([FaceTemplate("user_001", np.array([1.0, 0.0]), "front")]),
            config,
            aligner=PassAligner(),
            spoof_detector=FakeSpoof("live"),
            pad_detector=FakePAD("live"),
            quality_checker=AlwaysQuality(),
            clock=self.clock.monotonic,
        )

        result = pipeline.process_frame(self.frame)

        self.assertEqual(result["authentication_result"], AuthenticationResult.GRANT.value)

    def test_no_match_waits_for_grace_window_before_denying(self):
        template = FaceTemplate("user_001", np.array([1.0, 0.0]), "front")
        pipeline = self.pipeline(
            [face()],
            [0.0, 1.0],
            [template],
            samples=1,
            max_samples=3,
            no_match_deny_grace_seconds=2.0,
        )
        for _ in range(4):
            res = pipeline.process_frame(self.frame)
            self.assertEqual(res["authentication_result"], AuthenticationResult.RETRY_INSUFFICIENT_SAMPLES.value)
            self.clock.advance(0.4)

        # Total elapsed = 1.6s (< 2.0s), still retrying even though sample_count == 3
        self.assertEqual(pipeline.repository.events, [])

        # Advance past 2.0s grace window -> terminal DENY_NO_MATCH
        self.clock.advance(0.5)
        denied = pipeline.process_frame(self.frame)
        self.assertEqual(denied["authentication_result"], AuthenticationResult.DENY_NO_MATCH.value)
        self.assertEqual(len(pipeline.repository.events), 1)
        self.assertEqual(pipeline.repository.events[0][1], "FAILED")

    def test_pad_spoof_requires_consecutive_streak_and_resets_on_live(self):
        template = FaceTemplate("user_001", np.array([1.0, 0.0]), "front")
        pad = FakePAD(state="spoof", score=0.2)
        pipeline = self.pipeline(
            [face()],
            [1.0, 0.0],
            [template],
            samples=2,
            max_samples=5,
            pad_smooth_frames=1,
            pad_required=True,
            pad_deny_streak=3,
            pad_detector=pad,
        )

        # Two spoof frames stay in retry
        for _ in range(2):
            res = pipeline.process_frame(self.frame)
            self.assertEqual(res["authentication_result"], AuthenticationResult.RETRY_UNSTABLE_TRACK.value)
            self.clock.advance(0.1)

        # A live frame resets the spoof streak
        pad.state = "live"
        pad.score = 0.95
        res_live = pipeline.process_frame(self.frame)
        self.assertEqual(res_live["authentication_result"], AuthenticationResult.RETRY_INSUFFICIENT_SAMPLES.value)
        self.clock.advance(0.1)

        # Now require 3 fresh consecutive spoof frames to emit DENY_SPOOF
        pad.state = "spoof"
        pad.score = 0.2
        self.assertEqual(pipeline.process_frame(self.frame)["authentication_result"], AuthenticationResult.RETRY_UNSTABLE_TRACK.value)
        self.clock.advance(0.1)
        self.assertEqual(pipeline.process_frame(self.frame)["authentication_result"], AuthenticationResult.RETRY_UNSTABLE_TRACK.value)
        self.clock.advance(0.1)
        final = pipeline.process_frame(self.frame)
        self.assertEqual(final["authentication_result"], AuthenticationResult.DENY_SPOOF.value)
        self.assertFalse(final["spoofing_passed"])

    def test_default_config_sets_lenient_denial_windows(self):
        cfg = AccessControlConfig()
        self.assertGreaterEqual(cfg.max_embedding_samples, 25)
        self.assertGreaterEqual(cfg.no_match_deny_grace_seconds, 2.5)
        self.assertGreaterEqual(cfg.pad_smooth_frames, 5)
        self.assertGreaterEqual(cfg.pad_deny_streak, 3)
        self.assertGreaterEqual(cfg.spoof_frames, 20)


if __name__ == "__main__":
    unittest.main()
