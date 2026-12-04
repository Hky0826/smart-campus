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
        navigationCleared = Signal()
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


def test_chatbot_view_stt_bubble_does_not_overlap_or_disappear_when_assistant_responds():
    """Regression test: ListView.footer must stack inFlightUserBubble above inFlightAssistantBubble without overlap."""
    import subprocess
    import sys
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[4]
    qml_path = repo_root / "access_control" / "ui" / "access_control_gui" / "qml" / "ChatbotView.qml"
    script = f"""
import os, sys
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
from PySide6.QtCore import QUrl, QEventLoop, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickView

app = QGuiApplication(sys.argv)
def wait(ms=40):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()

view = QQuickView()
view.setSource(QUrl.fromLocalFile(r'{qml_path}'))
assert not view.errors(), [e.toString() for e in view.errors()]
view.show()
wait(50)
root = view.rootObject()
root.setProperty('messages', [
    {{'role': 'assistant', 'content': 'Hello!'}},
    {{'role': 'user', 'content': 'Previous question'}},
    {{'role': 'assistant', 'content': 'Previous answer'}},
])
root.setProperty('transcribedText', 'Where is the library?')
root.setProperty('partialText', 'The library is on Level 2.')
wait(60)

history = root.findChild(object, 'historyListView')
footer = history.property('footerItem')
kids = {{c.objectName(): c for c in footer.childItems()}}
user_b = kids['inFlightUserBubble']
bot_b = kids['inFlightAssistantBubble']

assert footer.height() > 80, f'Expected non-zero footer height, got {{footer.height()}}'
assert user_b.property('visible') is True, 'STT user bubble should remain visible'
assert bot_b.property('visible') is True, 'Assistant streaming bubble should be visible'
assert user_b.height() > 20 and bot_b.height() > 20
assert bot_b.y() >= user_b.y() + user_b.height(), (
    f'Assistant bubble (y={{bot_b.y()}}) overlaps STT user bubble (y={{user_b.y()}}, h={{user_b.height()}})'
)

# Verify committed user bubble renders opaque blue/indigo (never transparent white-on-white)
content = history.property('contentItem')
committed_user = None
for item in content.childItems():
    for sub in item.childItems():
        if sub.objectName() == 'committedUserBubble':
            committed_user = sub
assert committed_user is not None, 'committedUserBubble delegate not found'
col = committed_user.property('color')
assert col.alpha() == 255 and col.blue() > 200, f'Expected opaque blue bubble, got {{col}}'
img = view.grabWindow()
pos = committed_user.mapToScene(committed_user.boundingRect().topLeft())
px = img.pixelColor(int(pos.x() + committed_user.width() - 12), int(pos.y() + 8))
assert px.blue() > 180 and px.red() < 120, f'Expected rendered royal-blue/indigo pixel, got {{px}}'
"""
    proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, f"QML regression check failed:\n{proc.stdout}\n{proc.stderr}"


def test_duplex_session_never_closes_output_stream_during_inflight_write():
    """Regression test: exiting chat while output_stream.write() is executing must not close the stream concurrently."""
    import asyncio
    import threading
    import time
    from unittest.mock import patch
    from access_control.ui.access_control_gui.controllers.chatbot_controller import _LiveDuplexWorker

    write_started = threading.Event()
    write_in_progress = threading.Event()
    concurrent_close_detected = False

    class _FakeInputStream:
        closed = False
        def __init__(self, **_kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *_a):
            self.closed = True
        def abort(self): pass
        def close(self):
            self.closed = True

    class _FakeOutputStream:
        closed = False
        def __init__(self, **_kwargs): pass
        def start(self): pass
        def write(self, _data):
            nonlocal concurrent_close_detected
            write_in_progress.set()
            write_started.set()
            # Simulate a slow blocking PortAudio/ALSA write (~150 ms)
            time.sleep(0.15)
            if self.closed:
                concurrent_close_detected = True
            write_in_progress.clear()
        def abort(self):
            nonlocal concurrent_close_detected
            if write_in_progress.is_set():
                concurrent_close_detected = True
        def close(self):
            nonlocal concurrent_close_detected
            if write_in_progress.is_set():
                concurrent_close_detected = True
            self.closed = True

    class _FakeWs:
        def __init__(self):
            self._sent_audio = False
            self._closed = asyncio.Event()
        async def __aenter__(self): return self
        async def __aexit__(self, *_a): pass
        async def close(self):
            self._closed.set()
        async def send(self, _msg): pass
        def __aiter__(self): return self
        async def __anext__(self):
            if not self._sent_audio:
                self._sent_audio = True
                return b"\x00\x01" * 960  # triggers player_loop -> output_stream.write
            await self._closed.wait()
            raise StopAsyncIteration

    worker = _LiveDuplexWorker(MagicMock())

    def _trigger_stop_mid_write():
        assert write_started.wait(timeout=2.0), "write never started"
        worker.stop()

    stopper = threading.Thread(target=_trigger_stop_mid_write, daemon=True)
    stopper.start()

    with patch("access_control.ui.access_control_gui.controllers.chatbot_controller.sd.RawInputStream", _FakeInputStream), \
         patch("access_control.ui.access_control_gui.controllers.chatbot_controller.sd.RawOutputStream", _FakeOutputStream), \
         patch("access_control.ui.access_control_gui.controllers.chatbot_controller.websockets.connect", return_value=_FakeWs()):
        asyncio.run(worker._duplex_session("ws://127.0.0.1:9999/ws"))

    stopper.join(timeout=2.0)
    assert concurrent_close_detected is False, "output_stream.abort()/close() ran concurrently with active write()!"
