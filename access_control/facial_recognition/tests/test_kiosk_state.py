import datetime as dt
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from access_control.facial_recognition.src.api.kiosk import (
    KioskStateStore,
    KioskTimingConfig,
    _try_issue_registered_token,
)
from access_control.facial_recognition.src.config import RuntimeConfig
from access_control.facial_recognition.src.face.matching import FaceTemplate, TemplateMatcher
from access_control.facial_recognition.src.face.types import AuthenticationResult
from access_control.facial_recognition.src.pipelines.access_audio import EdgeAuthToken


class KioskStateTests(unittest.TestCase):
    def test_chatbot_owner_matching_uses_pose_specific_templates(self):
        token = EdgeAuthToken(
            access_token="jwt",
            session_id=7,
            user_id=42,
            roles=("STUDENT",),
            expires_at=dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1),
        )
        template = FaceTemplate(
            user_id="42",
            identity="42",
            template_name="left_30",
            embedding=np.array([1.0, 0.0], dtype=np.float32),
        )
        pipeline = SimpleNamespace(
            repository=SimpleNamespace(load_templates=lambda: [template]),
            matcher=TemplateMatcher(0.8),
            config=SimpleNamespace(recognition_threshold=0.8, pad_threshold=0.75),
        )
        config = RuntimeConfig(
            sync_cloud_url="https://cloud.example",
            sync_device_id="entry-gate-01",
            sync_device_secret="device-secret",
        )

        with patch(
            "access_control.facial_recognition.src.api.kiosk.EdgeAuthTokenClient"
        ) as token_client_type:
            token_client_type.return_value.issue_token.return_value = token
            result = _try_issue_registered_token(
                pipeline,
                np.array([1.0, 0.0], dtype=np.float32),
                config,
                pad_score=0.9,
            )

        self.assertIs(result, token)
        token_client_type.assert_called_once_with(
            "https://cloud.example",
            "entry-gate-01",
            "device-secret",
            allow_insecure_loopback=True,
            pad_threshold=0.75,
        )
        token_client_type.return_value.issue_token.assert_called_once_with("42", pad_score=0.9, pad_model_version="minifasnet-v2")

    def test_chatbot_owner_matching_does_not_issue_token_without_valid_pad_score(self):
        template = FaceTemplate(
            user_id="42",
            identity="42",
            template_name="left_30",
            embedding=np.array([1.0, 0.0], dtype=np.float32),
        )
        pipeline = SimpleNamespace(
            repository=SimpleNamespace(load_templates=lambda: [template]),
            matcher=TemplateMatcher(0.8),
            config=SimpleNamespace(recognition_threshold=0.8, pad_threshold=0.75),
        )
        config = RuntimeConfig(
            sync_cloud_url="https://cloud.example",
            sync_device_id="entry-gate-01",
            sync_device_secret="device-secret",
        )

        with patch("access_control.facial_recognition.src.api.kiosk.EdgeAuthTokenClient") as token_client_type:
            result = _try_issue_registered_token(
                pipeline,
                np.array([1.0, 0.0], dtype=np.float32),
                config,
                pad_score=0.05,
            )

        self.assertIsNone(result)
        token_client_type.assert_not_called()

    def test_retry_access_result_keeps_attempt_verifying(self):
        store = KioskStateStore(RuntimeConfig(sync_device_id="door-1", sync_device_name="Door 1"))

        store.start_access_attempt()
        attempt = store.complete_access_attempt(
            {
                "access_granted": False,
                "authentication_result": AuthenticationResult.RETRY_INSUFFICIENT_SAMPLES.value,
                "reason": "Candidate identity is not consistent across frames",
                "face_count": 1,
                "sample_count": 4,
            }
        )

        self.assertEqual(attempt.access_decision, "VERIFYING")
        self.assertIsNone(attempt.completed_at)
        self.assertEqual(attempt.reason, "Candidate identity is not consistent across frames")

    def test_different_access_user_does_not_lock_chat_session_before_absence_timeout(self):
        store = KioskStateStore(RuntimeConfig(sync_device_id="door-1", sync_device_name="Door 1"))
        token = EdgeAuthToken(
            access_token="secret",
            session_id=123,
            user_id=10,
            email="owner",
            roles=("STAFF",),
            expires_at=dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1),
        )
        store.start_chat_session(token, full_name="Original Owner")
        store.append_chat_exchange("Where is the lab?", "Second floor.", [])

        store.start_access_attempt()
        store.complete_access_attempt(
            {
                "access_granted": True,
                "user_id": 20,
                "similarity": 0.91,
                "face_count": 1,
            }
        )

        state = store.state("ok")

        self.assertIsNotNone(state.active_chat_session)
        self.assertFalse(state.active_chat_session.locked)
        self.assertEqual(state.active_chat_session.presence_state, "OWNER_PRESENT")
        self.assertEqual(state.active_chat_session.email, "owner")
        self.assertEqual(state.active_chat_session.full_name, "Original Owner")
        self.assertEqual(state.active_chat_session.roles, ["STAFF"])
        self.assertEqual(len(state.active_chat_session.conversation_history), 3)
        self.assertIsNone(state.active_chat_session.owner_absent_since)

    def test_owner_presence_expires_session_after_absence_timeout(self):
        store = KioskStateStore(
            RuntimeConfig(sync_device_id="door-1", sync_device_name="Door 1"),
            timings=KioskTimingConfig(
                owner_missing_grace_seconds=1,
                owner_absent_lock_seconds=1,
                owner_absent_terminate_seconds=1,
            ),
        )
        token = EdgeAuthToken(
            access_token="secret",
            session_id=123,
            user_id=10,
            email="owner",
            roles=("STAFF",),
            expires_at=dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1),
        )
        store.start_chat_session(token, full_name="Original Owner")

        first_missing = store.update_owner_presence(False)
        self.assertFalse(first_missing.ended)
        self.assertIsNotNone(first_missing.session)
        self.assertFalse(first_missing.session.locked)

        store._chat_session.owner_absent_since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=4)
        expired = store.update_owner_presence(False)

        self.assertTrue(expired.ended)
        self.assertIsNone(store.state("ok").active_chat_session)
        self.assertFalse(store.state("ok").chat_recoverable)

    def test_default_absence_deadline_expires_on_state_refresh(self):
        now = dt.datetime(2026, 9, 8, tzinfo=dt.timezone.utc)
        store = KioskStateStore(RuntimeConfig(), clock=lambda: now)
        store.start_chat_session(owner_embedding=np.array([1.0, 0.0]))
        missing = store.update_owner_presence(False)
        self.assertEqual(missing.session.presence_state, "OWNER_TEMPORARILY_MISSING")
        now += dt.timedelta(seconds=9.9)
        self.assertIsNotNone(store.state("ok").active_chat_session)
        now += dt.timedelta(seconds=0.1)
        self.assertIsNone(store.state("ok").active_chat_session)
        self.assertFalse(store.state("ok").chat_recoverable)

    def test_returning_owner_resets_absence_deadline(self):
        now = dt.datetime(2026, 9, 8, tzinfo=dt.timezone.utc)
        store = KioskStateStore(RuntimeConfig(), clock=lambda: now)
        store.start_chat_session(owner_embedding=np.array([1.0, 0.0]))
        store.update_owner_presence(False)
        now += dt.timedelta(seconds=9)
        store.update_owner_presence(True)
        now += dt.timedelta(seconds=2)
        self.assertIsNotNone(store.state("ok").active_chat_session)
        self.assertIsNone(store.current_chat_session().owner_absent_since)

    def test_chat_live_config_endpoint(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from access_control.facial_recognition.src.api.kiosk import create_kiosk_router

        config = RuntimeConfig(
            sync_cloud_url="http://127.0.0.1:8000",
            sync_device_id="ENTRY-A8F3D155",
            sync_device_secret="secret",
        )
        app = FastAPI()
        app.include_router(
            create_kiosk_router(
                runtime_config=lambda: config,
                access_pipeline=lambda: None,
                chatbot_client=lambda: None,
                sync_status=lambda: "ok",
            )
        )
        client = TestClient(app)

        # Visitor / no active session
        resp = client.get("/kiosk/chat/live-config")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("ws://127.0.0.1:8000/api/chatbot/live/ws", data["ws_url"])
        self.assertEqual(data["roles"], ["VISITOR"])
        self.assertEqual(data["device_id"], "ENTRY-A8F3D155")

    def test_recent_access_auth_caching_and_invalidation(self):
        now = dt.datetime(2026, 9, 8, 12, 0, 0, tzinfo=dt.timezone.utc)
        store = KioskStateStore(
            RuntimeConfig(sync_device_id="door-1", sync_device_name="Door 1"),
            timings=KioskTimingConfig(recent_auth_reuse_seconds=15, recent_auth_absence_clear_seconds=3.0),
            clock=lambda: now,
        )
        emb = np.array([1.0, 0.0, 0.0], dtype=np.float32)

        # Grant caches recent auth
        attempt = store.complete_access_attempt(
            {
                "access_granted": True,
                "user_id": 42,
                "identity": "Ali Rahman",
                "similarity": 0.88,
                "face_count": 1,
                "track_id": 7,
                "pad_score": 0.92,
                "pad_model_version": "minifasnet-v2",
                "bboxes": [[10, 20, 110, 140]],
            },
            owner_embedding=emb,
        )
        self.assertEqual(attempt.identity, "Ali Rahman")
        recent = store.get_fresh_recent_auth()
        self.assertIsNotNone(recent)
        self.assertEqual(recent.user_id, 42)
        self.assertEqual(recent.identity, "Ali Rahman")
        self.assertEqual(recent.owner_track_id, "7")
        self.assertAlmostEqual(recent.pad_score, 0.92)

        # Brief 1s absence does not immediately clear recent auth
        now += dt.timedelta(seconds=1.0)
        store.complete_access_attempt(
            {"access_granted": False, "authentication_result": AuthenticationResult.RETRY_NO_FACE.value, "face_count": 0}
        )
        self.assertIsNotNone(store.get_fresh_recent_auth())

        # Absence >= 3s clears recent auth
        now += dt.timedelta(seconds=2.5)
        store.complete_access_attempt(
            {"access_granted": False, "authentication_result": AuthenticationResult.RETRY_NO_FACE.value, "face_count": 0}
        )
        self.assertIsNone(store.get_fresh_recent_auth())

        # Re-grant then DENY immediately clears recent auth
        store.complete_access_attempt(
            {"access_granted": True, "user_id": 42, "identity": "Ali Rahman", "face_count": 1, "pad_score": 0.9},
            owner_embedding=emb,
        )
        self.assertIsNotNone(store.get_fresh_recent_auth())
        store.complete_access_attempt(
            {"access_granted": False, "authentication_result": AuthenticationResult.DENY_NO_MATCH.value, "face_count": 1}
        )
        self.assertIsNone(store.get_fresh_recent_auth())

    def test_chat_start_endpoint_reuses_recent_grant(self):
        import cv2
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from access_control.facial_recognition.src.api.kiosk import create_kiosk_router

        emb = np.array([1.0, 0.0], dtype=np.float32)
        template = FaceTemplate(user_id="42", identity="Ali Rahman", template_name="front", embedding=emb)
        token = EdgeAuthToken(
            access_token="jwt-reused",
            session_id=99,
            user_id=42,
            full_name="Ali Rahman",
            given_name="Ali",
            roles=("STAFF",),
            expires_at=dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1),
        )

        class _FakePipeline:
            def __init__(self):
                self.repository = SimpleNamespace(load_templates=lambda: [template])
                self.matcher = TemplateMatcher(0.8)
                self.config = SimpleNamespace(recognition_threshold=0.8, pad_threshold=0.75)
                self.chat_started_notified = False

            def process_frame(self, _frame):
                return {
                    "access_granted": True,
                    "authentication_result": AuthenticationResult.GRANT.value,
                    "user_id": 42,
                    "identity": "Ali Rahman",
                    "similarity": 0.95,
                    "face_count": 1,
                    "track_id": 5,
                    "pad_score": 0.91,
                    "pad_model_version": "minifasnet-v2",
                    "bboxes": [[50, 50, 150, 180]],
                }

            def get_last_granted_embedding(self, _track_id=None):
                return emb.copy()

            def notify_chat_started(self):
                self.chat_started_notified = True

        pipeline = _FakePipeline()
        config = RuntimeConfig(
            sync_cloud_url="https://cloud.example",
            sync_device_id="door-1",
            sync_device_secret="secret",
        )
        app = FastAPI()
        app.include_router(
            create_kiosk_router(
                runtime_config=lambda: config,
                access_pipeline=lambda: pipeline,
                chatbot_client=lambda: None,
                sync_status=lambda: "ok",
            )
        )
        client = TestClient(app)

        # Before any grant -> reused=False
        resp_before = client.post("/kiosk/chat/start")
        self.assertEqual(resp_before.status_code, 200)
        self.assertFalse(resp_before.json()["reused"])
        self.assertIsNone(resp_before.json()["session"])

        # Perform access frame -> GRANT
        ok, buf = cv2.imencode(".jpg", np.zeros((64, 64, 3), dtype=np.uint8))
        self.assertTrue(ok)
        resp_access = client.post("/kiosk/access/frame", files={"file": ("f.jpg", buf.tobytes(), "image/jpeg")})
        self.assertEqual(resp_access.status_code, 200)
        self.assertEqual(resp_access.json()["attempt"]["access_decision"], "GRANTED")

        # Now POST /kiosk/chat/start immediately reuses the GRANT without re-verifying camera!
        with patch("access_control.facial_recognition.src.api.kiosk.EdgeAuthTokenClient") as token_client_cls:
            token_client_cls.return_value.issue_token.return_value = token
            resp_start = client.post("/kiosk/chat/start")

        self.assertEqual(resp_start.status_code, 200)
        body = resp_start.json()
        self.assertTrue(body["reused"])
        self.assertIsNotNone(body["session"])
        self.assertEqual(body["session"]["full_name"], "Ali Rahman")
        self.assertEqual(body["session"]["authenticated_user_id"], 42)
        self.assertEqual(body["session"]["roles"], ["STAFF"])
        self.assertTrue(pipeline.chat_started_notified)


if __name__ == "__main__":
    unittest.main()
