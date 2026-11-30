"""Tests for Access Control UX improvements: seamless chat auth reuse, coaching copy, mode priority, and face ROI forwarding."""

from __future__ import annotations

import datetime as dt
from unittest.mock import MagicMock

from PySide6.QtCore import QCoreApplication

from access_control.ui.access_control_gui.controllers.access_controller import (
    AccessController,
    _format_identity_name,
    _friendly_access_reason,
)
from access_control.ui.access_control_gui.controllers.chatbot_controller import ChatbotController

_APP = QCoreApplication.instance() or QCoreApplication([])


def _make_controller():
    api = MagicMock()
    camera = MagicMock()
    chat = ChatbotController(api)
    chat.triggerLiveGreeting = MagicMock()
    access = AccessController(api, camera, chat)
    access._sync_voice_loop = MagicMock()
    access._run_worker = MagicMock()
    access._state = {
        "active_chat_session": None,
        "active_access_attempt": None,
        "timings": {"owner_absent_terminate_seconds": 10, "access_result_hold_seconds": 4},
    }
    return access, api, camera, chat


def test_open_chat_attempts_recent_access_reuse_first():
    access, api, _camera, chat = _make_controller()

    access.openChat()
    assert access.chatExpanded is True
    assert access.chatVerificationActive is False
    access._run_worker.assert_called_once_with("chat-start", api.start_chat_from_access)

    # Simulate backend returning reused session from recent GRANT
    access._on_worker_success(
        "chat-start",
        {
            "reused": True,
            "session": {
                "session_id": "sess-reused-1",
                "full_name": "Ali Rahman",
                "given_name": "Ali",
                "presence_state": "OWNER_PRESENT",
                "conversation_history": [],
            },
            "bboxes": [[100, 80, 260, 280]],
        },
    )

    assert access.chatVerificationActive is False
    assert access.sessionName == "Ali Rahman"
    assert access.mode == "chat-active"
    chat.triggerLiveGreeting.assert_called_once_with("Ali")


def test_open_chat_falls_back_to_verification_when_not_reused():
    access, _api, _camera, _chat = _make_controller()
    access.startChatVerification = MagicMock()

    access.openChat()
    access._on_worker_success("chat-start", {"reused": False, "session": None, "bboxes": []})

    access.startChatVerification.assert_called_once()


def test_derive_mode_prioritizes_chat_active_over_recent_access_grant():
    access, _api, _camera, _chat = _make_controller()
    now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    access._chat_expanded = True
    access._state = {
        "active_access_attempt": {
            "attempt_id": "a1",
            "access_decision": "GRANTED",
            "identity": "Ali Rahman",
            "face_count": 1,
            "completed_at": now_iso,
        },
        "active_chat_session": {
            "session_id": "sess-1",
            "full_name": "Ali Rahman",
            "presence_state": "OWNER_PRESENT",
            "locked": False,
            "conversation_history": [],
        },
        "timings": {"access_result_hold_seconds": 4},
    }

    assert access._derive_mode() == "chat-active"


def test_face_boxes_forward_largest_roi_to_camera():
    access, _api, camera, _chat = _make_controller()
    access._on_worker_success(
        "access-frame",
        {
            "attempt": {
                "attempt_id": "a1",
                "access_decision": "VERIFYING",
                "face_count": 2,
                "bboxes": [[10, 10, 50, 50], [100, 80, 300, 320]],
                "completed_at": None,
            },
            "presence": None,
        },
    )

    camera.set_face_roi.assert_called_with([100, 80, 300, 320])


def test_friendly_access_reason_and_identity_formatting():
    assert _friendly_access_reason("Face quality check failed: face_too_dark") == "Lighting too dark — face the light"
    assert _friendly_access_reason("Face quality check failed: face_too_small") == "Move a little closer to the camera"
    assert _friendly_access_reason("Face quality check failed: face_yaw_too_large") == "Look straight at the camera"
    assert _friendly_access_reason("Access policy denied") == "No permission for this door"
    assert _format_identity_name("ali.rahman@campus.edu") == "Ali Rahman"
    assert _format_identity_name("42") == ""
    assert _format_identity_name("Nur Aisyah") == "Nur Aisyah"


def test_stop_voice_loop_retains_running_qthread_until_finished():
    import threading
    import time
    from PySide6.QtCore import QThread, Signal

    class _SlowWorker(QThread):
        listeningChanged = Signal(bool)
        busyChanged = Signal(bool)
        speechStateChanged = Signal(bool)
        userAudioLevelChanged = Signal(float)
        assistantAudioLevelChanged = Signal(float)
        userTranscriptReceived = Signal(str)
        textChunkReceived = Signal(str)
        ragStatusChanged = Signal(str, str)
        navigationReceived = Signal(dict)
        citationsReceived = Signal(list)
        optionsReceived = Signal(list)
        turnCompleted = Signal()
        responseReceived = Signal(dict)
        exitRequested = Signal()
        errorOccurred = Signal(str)

        def __init__(self):
            super().__init__()
            self.release = threading.Event()
            self.stopped = False

        def run(self):
            self.release.wait(timeout=2.0)

        def stop(self):
            self.stopped = True

    api = MagicMock()
    chat = ChatbotController(api)
    worker = _SlowWorker()
    worker.finished.connect(lambda: chat._cleanup_worker(worker))
    chat._worker = worker
    worker.start()

    # Wait briefly until thread is actively running
    deadline = time.monotonic() + 1.0
    while not worker.isRunning() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert worker.isRunning()

    # Calling stopVoiceLoop while worker is still running must NOT drop reference or crash
    chat.stopVoiceLoop()
    assert worker.stopped is True
    assert chat._worker is None
    assert worker in chat._retiring_workers

    # Now allow worker to finish and process Qt events so _cleanup_worker runs
    worker.release.set()
    assert worker.wait(2000) is True
    _APP.processEvents()
    assert worker not in chat._retiring_workers
