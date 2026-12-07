"""Unit and integration tests for multi-camera Surveillance Hub (1:N) mode."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from surveillance.config import CameraSourceConfig, SurveillanceConfig, load_local_cameras_config
from surveillance.database import SurveillanceUserRepository
from surveillance.hub import SurveillanceHubManager
from surveillance.models.yunet import YuNetDetectedFace
from surveillance.sync import SurveillanceWebSocketClient, UpstreamSyncClient
from surveillance.utils.visualization import render_mosaic_grid


class _StubPersonDetector:
    def __init__(self) -> None:
        self.calls = 0

    def detect(self, frame: np.ndarray):
        self.calls += 1
        return np.array([[40.0, 40.0, 200.0, 260.0, 0.92]], dtype=np.float32)


class _StubFaceDetector:
    def detect(self, frame: np.ndarray):
        return [
            YuNetDetectedFace(
                bbox=(20.0, 20.0, 120.0, 140.0),
                score=0.95,
                landmarks=np.array(
                    [[45, 55], [95, 55], [70, 82], [52, 110], [88, 110]],
                    dtype=np.float32,
                ),
            )
        ]


class _StubEmbedder:
    def __init__(self, vec: np.ndarray) -> None:
        self.vec = vec / np.linalg.norm(vec)

    def embed(self, face: np.ndarray) -> np.ndarray:
        return self.vec.copy()


class _FakeReader:
    def __init__(self, cfg: CameraSourceConfig) -> None:
        self.cfg = cfg
        self.opened = False
        self.released = False

    def open(self) -> bool:
        self.opened = True
        return True

    def read_latest(self):
        return True, np.zeros((320, 320, 3), dtype=np.uint8)

    def read(self):
        return True, np.zeros((320, 320, 3), dtype=np.uint8)

    def release(self) -> None:
        self.released = True


class TestSurveillanceHub(unittest.TestCase):
    def _seed_user(self, repo: SurveillanceUserRepository, user_id: int, vec: np.ndarray) -> None:
        unit = (vec / np.linalg.norm(vec)).astype(np.float32)
        repo.apply_delta(
            [
                {
                    "user_id": user_id,
                    "is_active": 1,
                    "embeddings": [
                        {
                            "model_name": "arcface_r50",
                            "template_name": "front",
                            "embedding": unit.tobytes(),
                        }
                    ],
                }
            ]
        )

    def test_shared_models_isolated_per_camera_tracking_and_db_attribution(self) -> None:
        with TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "hub.db"
            cfg = SurveillanceConfig(
                mode="hub",
                database_path=db_path,
                snapshot_enabled=False,
                clip_recording_enabled=False,
                sync_enabled=False,
                recognition_threshold=0.5,
            )
            repo = SurveillanceUserRepository(db_path)
            vec = np.ones((512,), dtype=np.float32)
            self._seed_user(repo, 42, vec)

            p_det = _StubPersonDetector()
            f_det = _StubFaceDetector()
            emb = _StubEmbedder(vec)

            hub = SurveillanceHubManager(
                cfg,
                person_detector=p_det,
                face_detector=f_det,
                embedder=emb,
                repository=repo,
                reader_factory=lambda c: _FakeReader(c),
                enable_recorder=False,
            )
            try:
                res = hub.apply_camera_configs(
                    [
                        CameraSourceConfig(device_id="SURV-CAM-A", name="Lobby", source="rtsp://10.0.0.1/s1"),
                        CameraSourceConfig(device_id="SURV-CAM-B", name="Corridor", source="rtsp://10.0.0.2/s1"),
                    ],
                    auto_start=False,
                )
                self.assertEqual(res["added"], ["SURV-CAM-A", "SURV-CAM-B"])

                slots = hub.get_slots()
                self.assertEqual(len(slots), 2)
                # Shared model instances, isolated tracker/identity state
                self.assertIs(slots[0].pipeline.person_detector, slots[1].pipeline.person_detector)
                self.assertIsNot(slots[0].pipeline.tracker, slots[1].pipeline.tracker)
                self.assertIsNot(slots[0].pipeline.identity_manager, slots[1].pipeline.identity_manager)

                frame = np.full((320, 320, 3), 120, dtype=np.uint8)
                slots[0].inject_frame_for_test(frame)
                slots[1].inject_frame_for_test(frame)

                # Fair round-robin processes CAM-A then CAM-B
                step1 = hub.process_next_slot_once()
                step2 = hub.process_next_slot_once()
                self.assertIsNotNone(step1)
                self.assertIsNotNone(step2)
                self.assertEqual(step1[0], "SURV-CAM-A")
                self.assertEqual(step2[0], "SURV-CAM-B")
                self.assertEqual(p_det.calls, 2)

                logs = repo.get_unsynced_surveillance_logs()
                self.assertEqual(len(logs), 2)
                self.assertEqual({l["camera_device_id"] for l in logs}, {"SURV-CAM-A", "SURV-CAM-B"})
                self.assertTrue(all(l["user_id"] == 42 for l in logs))
            finally:
                hub.stop()
                repo.close()

    def test_hot_reload_adds_restarts_and_removes_cameras(self) -> None:
        with TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "hub_reload.db"
            cfg = SurveillanceConfig(
                mode="hub",
                database_path=db_path,
                snapshot_enabled=False,
                clip_recording_enabled=False,
                sync_enabled=False,
            )
            repo = SurveillanceUserRepository(db_path)
            vec = np.ones((512,), dtype=np.float32)
            hub = SurveillanceHubManager(
                cfg,
                person_detector=_StubPersonDetector(),
                face_detector=_StubFaceDetector(),
                embedder=_StubEmbedder(vec),
                repository=repo,
                reader_factory=lambda c: _FakeReader(c),
                enable_recorder=False,
            )
            try:
                r1 = hub.apply_camera_configs(
                    [
                        {"device_id": "CAM-1", "device_name": "Lobby", "stream_source": "rtsp://1/a", "is_active": True},
                        {"device_id": "CAM-2", "device_name": "Hall", "stream_source": "rtsp://2/a", "is_active": True},
                    ],
                    auto_start=False,
                )
                self.assertEqual(r1["added"], ["CAM-1", "CAM-2"])

                # Update CAM-1 URL (restart), remove CAM-2, add CAM-3
                r2 = hub.apply_camera_configs(
                    [
                        {"device_id": "CAM-1", "device_name": "Lobby", "stream_source": "rtsp://1/b", "is_active": True},
                        {"device_id": "CAM-3", "device_name": "Gate", "stream_source": "rtsp://3/a", "is_active": True},
                    ],
                    auto_start=False,
                )
                self.assertEqual(r2["added"], ["CAM-3"])
                self.assertEqual(r2["restarted"], ["CAM-1"])
                self.assertEqual(r2["removed"], ["CAM-2"])
                self.assertEqual([s.config.device_id for s in hub.get_slots()], ["CAM-1", "CAM-3"])
            finally:
                hub.stop()
                repo.close()

    def test_upstream_replay_uses_child_camera_id_with_hub_hmac_auth(self) -> None:
        with TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "hub_upstream.db"
            repo = SurveillanceUserRepository(db_path)
            try:
                repo.log_surveillance_event(
                    user_id=7,
                    recognition_status="RECOGNIZED",
                    confidence_score=0.91,
                    camera_device_id="SURV-CHILD-1",
                )
                repo.log_surveillance_event(
                    user_id=8,
                    recognition_status="RECOGNIZED",
                    confidence_score=0.88,
                    camera_device_id="SURV-CHILD-2",
                )
                client = UpstreamSyncClient(
                    repository=repo,
                    cloud_url="https://cloud.example",
                    device_id="HUB-MAIN-01",
                    device_name="Central Hub",
                    local_ip="127.0.0.1",
                    device_secret="secret-0123456789abcdef0123456789abcdef",
                )

                captured = {}

                class _FakeResp:
                    status_code = 200

                    def json(self):
                        return {"successful_indices": [0, 1]}

                def _fake_signed_request(**kwargs):
                    captured.update(kwargs)
                    return _FakeResp()

                with patch("surveillance.sync._signed_request", side_effect=_fake_signed_request):
                    client.replay_pending_surveillance_logs()

                # Signed as Hub, but each log carries its child camera device_id
                self.assertEqual(captured["device_id"], "HUB-MAIN-01")
                log_device_ids = [entry["device_id"] for entry in captured["payload"]["logs"]]
                self.assertEqual(log_device_ids, ["SURV-CHILD-1", "SURV-CHILD-2"])
                self.assertEqual(repo.get_unsynced_surveillance_logs(), [])
            finally:
                repo.close()

    def test_websocket_multiplexes_per_camera_streams(self) -> None:
        ws = SurveillanceWebSocketClient(
            cloud_url="https://cloud.example",
            device_id="HUB-01",
            device_secret="secret-0123456789abcdef0123456789abcdef",
            on_trigger_sync=lambda: None,
        )
        ws.handle_control_message({"type": "start_stream", "camera_device_id": "CAM-A", "fps": 6, "width": 800})
        ws.handle_control_message({"type": "start_stream", "camera_device_id": "CAM-B", "fps": 4, "width": 640})

        self.assertTrue(ws.streaming_active)
        self.assertTrue(ws.is_camera_streaming("CAM-A"))
        self.assertTrue(ws.is_camera_streaming("CAM-B"))
        self.assertEqual(ws.get_stream_params("CAM-A")["width"], 800)

        ws.handle_control_message({"type": "stop_stream", "camera_device_id": "CAM-A"})
        self.assertFalse(ws.is_camera_streaming("CAM-A"))
        self.assertTrue(ws.is_camera_streaming("CAM-B"))
        self.assertTrue(ws.streaming_active)

        ws.handle_control_message({"type": "stop_stream", "camera_device_id": "CAM-B"})
        self.assertFalse(ws.streaming_active)

    def test_local_cameras_json_loader_and_mosaic_grid(self) -> None:
        with TemporaryDirectory() as tmpdir:
            cfg_file = Path(tmpdir) / "cameras.json"
            cfg_file.write_text(
                json.dumps(
                    {
                        "cameras": [
                            {"device_id": "CAM-1", "name": "Lobby", "source": "rtsp://10.0.0.1/1"},
                            {"device_id": "CAM-2", "name": "Hall", "source": "rtsp://10.0.0.2/1", "fps_limit": 5},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            loaded = load_local_cameras_config(cfg_file)
            self.assertEqual(len(loaded), 2)
            self.assertEqual(loaded[1].fps_limit, 5.0)

        frame = np.zeros((240, 320, 3), dtype=np.uint8)
        canvas = render_mosaic_grid(
            [
                {"name": "Lobby", "frame": frame, "results": [], "online": True},
                {"name": "Corridor", "frame": None, "results": [], "online": False, "error": "timeout"},
                {"name": "Gate", "frame": frame, "results": [], "online": True},
            ],
            tile_width=320,
            tile_height=240,
        )
        # 3 tiles -> 2x2 grid = 480x640
        self.assertEqual(canvas.shape, (480, 640, 3))


if __name__ == "__main__":
    unittest.main()
