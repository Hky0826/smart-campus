"""Qt state-machine controller for the native access-control GUI."""

from __future__ import annotations

import datetime as dt
import logging
import os
import re
import threading
import time
from typing import Any, Callable

from PySide6.QtCore import QObject, Property, QTimer, QThread, Signal, Slot

from .api_client import KioskApiClient
from .camera_controller import CameraController
from .chatbot_controller import ChatbotController
from .presence_controller import PresenceController

try:
    from access_control.timing_logger import edge_timing
except ImportError:
    from timing_logger import edge_timing

logger = logging.getLogger(__name__)

_VOICE_EXIT_PATTERNS = re.compile(
    r"^(?:"
    r"exit|quit|close|leave|bye|goodbye"
    r"|(?:thank\s+you|thanks)(?:,\s*|\s+)(?:that['’]?s\s+all|that\s+is\s+all|that['’]?ll\s+be\s+all|all\s+good|i['’]?m\s+good|i['’]?m\s+done)(?:\s+(?:for\s+now|today))?"
    r"|(?:that['’]?s\s+all|thats\s+all|that\s+is\s+all|that['’]?ll\s+be\s+all)(?:,\s*|\s+)(?:thank\s+you|thanks)"
    r"|(?:that['’]?s\s+all|thats\s+all|that\s+is\s+all|that['’]?ll\s+be\s+all)(?:\s+(?:for\s+now|today))?"
    r"|i['’]?m\s+done|i\s+am\s+done|all\s+done|nothing\s+else|no\s+more\s+questions"
    r"|keluar|tutup|berhenti|tinggalkan"
    r"|terima\s+kasih\s+itu\s+sahaja|itu\s+sahaja|itu\s+je|terima\s+kasih\s+itu\s+je|tak\s+ada\s+apa\s+lagi"
    r"|退出|关闭|离开|再见|拜拜"
    r"|谢谢[，,\s]*这样就好|就这样|就这样了|没事了|没有问题了|好了谢谢|好了"
    r"|வெளியேறு|முடி|பை|நன்றி\s+அவ்வளவுதான்"
    r")[.?!。！？]*$",
    re.IGNORECASE,
)


def _is_voice_exit_command(text: str) -> bool:
    cleaned = (text or "").strip()
    return bool(_VOICE_EXIT_PATTERNS.match(cleaned))


CAMERA_FRAME_INTERVAL_MS = int(os.getenv("EDGE_GUI_CAMERA_FRAME_INTERVAL_MS", "33"))
ACCESS_RESULT_HOLD_MS = int(os.getenv("EDGE_GUI_ACCESS_RESULT_HOLD_MS", "4000"))
CHAT_VERIFY_RETRY_MS = int(os.getenv("EDGE_GUI_CHAT_VERIFY_RETRY_MS", "350"))
CHAT_PRESENCE_INTERVAL_MS = int(os.getenv("EDGE_GUI_CHAT_PRESENCE_INTERVAL_MS", "500"))


class _ApiCallWorker(QThread):
    success = Signal(str, dict)
    failure = Signal(str, str, int)

    def __init__(self, name: str, func: Callable[[], dict[str, Any]]) -> None:
        super().__init__()
        self._name = name
        self._func = func

    def run(self) -> None:
        try:
            self.success.emit(self._name, self._func())
        except Exception as exc:  # pragma: no cover - runtime behavior
            status_code = int(getattr(exc, "status_code", 0) or 0)
            self.failure.emit(self._name, str(exc), status_code)


class _StateEventsWorker(QThread):
    stateReceived = Signal(dict)
    errorOccurred = Signal(str)

    def __init__(self, api: KioskApiClient) -> None:
        super().__init__()
        self._api = api
        self._running = False
        self._stop_event = threading.Event()

    def run(self) -> None:
        self._running = True
        self._stop_event.clear()
        backoff_sec = 1.0
        while self._running and not self._stop_event.is_set():
            try:
                for state in self._api.stream_states():
                    if not self._running or self._stop_event.is_set():
                        break
                    backoff_sec = 1.0
                    self.stateReceived.emit(state)
            except Exception as exc:  # pragma: no cover - runtime behavior
                if self._running and not self._stop_event.is_set():
                    self.errorOccurred.emit(str(exc))
            if not self._running or self._stop_event.wait(backoff_sec):
                break
            backoff_sec = min(backoff_sec * 2.0, 10.0)

    def stop(self) -> None:
        self._running = False
        self._stop_event.set()


class AccessController(QObject):
    stateChanged = Signal()
    modeChanged = Signal()
    uiChanged = Signal()
    statusChanged = Signal()
    messagesChanged = Signal()
    committedMessagesChanged = Signal()
    dwellProgressChanged = Signal()
    presenceDetectionChanged = Signal()
    interactionIntentDetected = Signal()

    def __init__(
        self,
        api: KioskApiClient,
        camera: CameraController,
        chatbot: ChatbotController,
    ) -> None:
        super().__init__()
        self._api = api
        self._camera = camera
        self._chatbot = chatbot
        self._presence = PresenceController(api)
        self._state: dict[str, Any] | None = None
        self._history_session_id = None
        self._live_history: list[dict[str, Any]] = []
        self._transcribed_text = ""
        self._partial_text = ""
        self._mode = "offline"
        self._offline = False
        self._chat_expanded = False
        self._chat_verification_active = False
        self._greeting_session_id: Any = None
        self._frame_in_flight = False
        self._chat_in_flight = False
        self._chat_message_start_mono = 0.0
        self._face_boxes: list[list[int]] = []
        self._dwell_progress: float = 0.0
        self._presence_detected: bool = False
        self._presence_state: str = "IDLE"
        self._camera_error = ""
        self._chat_error = ""
        self._now_ms = _now_ms()
        self._last_presence_check_ms = 0
        self._last_owner_seen_ms: int = 0
        self._chat_verify_started_ms: int = 0
        self._workers: list[QThread] = []
        self._events_worker: _StateEventsWorker | None = None

        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(1000)
        self._tick_timer.timeout.connect(self._on_tick)

        self._frame_timer = QTimer(self)
        self._frame_timer.setInterval(CAMERA_FRAME_INTERVAL_MS)
        self._frame_timer.timeout.connect(self._process_frame)

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(5000)
        self._refresh_timer.timeout.connect(self.refreshState)

        self._chatbot.responseReceived.connect(self._on_audio_response)
        self._chatbot.errorChanged.connect(self._on_chatbot_error)
        self._chatbot.transcribedTextChanged.connect(self._on_chatbot_transcribed_text)
        self._chatbot.partialTextChanged.connect(self._on_chatbot_partial_text)
        self._chatbot.exitRequested.connect(self.exitChat)

        try:
            from access_control.audio_io.access_feedback import AccessFeedbackPlayer
            self._access_feedback: AccessFeedbackPlayer | None = AccessFeedbackPlayer()
            self.modeChanged.connect(self._play_access_feedback)
        except Exception:
            self._access_feedback = None

    @Slot()
    def start(self) -> None:
        self.refreshState()
        self._start_events()
        self._tick_timer.start()
        self._frame_timer.start()
        self._refresh_timer.start()

    @Slot()
    def stop(self) -> None:
        self._tick_timer.stop()
        self._frame_timer.stop()
        self._refresh_timer.stop()
        self._chatbot.shutdown()
        if self._events_worker:
            self._events_worker.stop()
            if self._events_worker.isRunning():
                self._events_worker.wait(1000)
            self._events_worker = None
        for worker in list(self._workers):
            if worker.isRunning():
                worker.wait(1000)
        self._workers.clear()

    @Slot()
    def refreshState(self) -> None:
        self._run_worker("state", self._api.get_state)

    @Slot()
    def openChat(self) -> None:
        self._chatbot.clearNavigation()
        self._chatbot.resetSessionState()
        self._set_chat_expanded(True)
        self._last_presence_check_ms = _now_ms()
        self._last_owner_seen_ms = _now_ms()
        if not self._session and not self._chat_verification_active:
            self._chat_error = ""
            self._chat_verify_started_ms = _now_ms()
            self._run_worker("chat-start", self._api.start_chat_from_access)

    @Slot()
    def startChatVerification(self) -> None:
        self._chat_error = ""
        self._camera_error = ""
        self._transcribed_text = ""
        self._partial_text = ""
        self._chat_verify_started_ms = _now_ms()
        self._last_owner_seen_ms = _now_ms()
        self._set_chat_verification_active(True)
        self._chatbot.clearNavigation()
        self._chatbot.resetSessionState()
        self._chatbot.stopVoiceLoop()
        self._chatbot.stopAudioPlayback()
        self._emit_all()
        self._schedule_frame(0)

    @Slot()
    def exitChat(self) -> None:
        self._chatbot.clearNavigation()
        self._chatbot.resetSessionState()
        self._chatbot.stopVoiceLoop()
        self._set_chat_expanded(False)
        self._set_chat_verification_active(False)
        self._greeting_session_id = None
        self._transcribed_text = ""
        self._partial_text = ""
        self._last_owner_seen_ms = 0
        self._chat_verify_started_ms = 0
        self._run_worker("end-chat", self._api.end_chat)
        if self._state:
            self._state = {**self._state, "active_chat_session": None, "chat_recoverable": False}
            self._emit_all()

    @Slot(str)
    def sendMessage(self, query: str) -> None:
        cleaned = query.strip()
        if not cleaned:
            return
        if _is_voice_exit_command(cleaned):
            logger.info("Voice exit command received in sendMessage: %s", cleaned)
            self.exitChat()
            return
        if self._chat_in_flight:
            logger.debug("Chat message already in flight, ignoring duplicate send: %s", cleaned)
            return
        self._chat_in_flight = True
        self._chat_error = ""
        self._chat_message_start_mono = time.monotonic()
        edge_timing.log_send("GUI_MESSAGE_SEND", query=cleaned[:60])
        self.uiChanged.emit()
        self._run_worker("chat-message", lambda: self._api.send_chat_message(cleaned))

    @Slot()
    def lockChat(self) -> None:
        self._run_worker("lock-chat", self._api.lock_chat)

    @Slot()
    def toggleMute(self) -> None:
        self._chatbot.toggleMute()
        self._sync_voice_loop()
        self.uiChanged.emit()

    @Slot()
    def _process_frame(self) -> None:
        if self._frame_in_flight or self._offline or not self._camera.ready:
            return
        frame = self._camera.latest_jpeg()
        if not frame:
            return

        if self._chat_verification_active:
            self._frame_in_flight = True
            self._run_worker("chat-verify-frame", lambda: self._api.verify_chat_owner_frame(frame))
            return

        if self._session:
            now = _now_ms()
            if (now - self._last_presence_check_ms) < CHAT_PRESENCE_INTERVAL_MS:
                return
            self._last_presence_check_ms = now
            self._frame_in_flight = True
            self._run_worker("chat-presence-frame", lambda: self._presence.verify_owner_presence(frame))
            return

        self._frame_in_flight = True
        self._run_worker("access-frame", lambda: self._api.verify_access_frame(frame))

    @Slot()
    def _on_tick(self) -> None:
        self._now_ms = _now_ms()
        timeout = float(self._timings.get("owner_absent_terminate_seconds", 10))
        timeout_ms = int(timeout * 1000)

        if self._chat_expanded:
            # 1. Unverified trap watchdog: chat verification active for >= timeout with no session
            if self._chat_verification_active and not self._session:
                if self._chat_verify_started_ms > 0 and (self._now_ms - self._chat_verify_started_ms >= timeout_ms):
                    logger.info("Chat verification timed out after %ds without owner face. Auto-closing.", timeout)
                    self.exitChat()
                    return

            # 2. Server-reported absent_since watchdog
            absent_since = _parse_datetime((self._session or {}).get("owner_absent_since"))
            if absent_since and (self._now_ms - int(absent_since.timestamp() * 1000) >= timeout_ms):
                logger.info("Chat owner absent_since exceeded %ds. Auto-closing.", timeout)
                self.exitChat()
                return

            # 3. Client-side watchdog: if no owner face seen for >= timeout
            if self._last_owner_seen_ms > 0 and (self._now_ms - self._last_owner_seen_ms >= timeout_ms):
                logger.info("Client-side watchdog: no owner face seen for %ds. Auto-closing.", timeout)
                self.exitChat()
                return

        self._update_mode()

    def _start_events(self) -> None:
        if self._events_worker and self._events_worker.isRunning():
            return
        worker = _StateEventsWorker(self._api)
        worker.stateReceived.connect(self._on_state_event)
        worker.errorOccurred.connect(self._on_event_error)
        worker.finished.connect(lambda: self._cleanup_events_worker(worker))
        self._events_worker = worker
        worker.start()

    def _run_worker(self, name: str, func: Callable[[], dict[str, Any]]) -> None:
        worker = _ApiCallWorker(name, func)
        worker.success.connect(self._on_worker_success)
        worker.failure.connect(self._on_worker_failure)
        worker.finished.connect(lambda: self._cleanup_worker(worker))
        self._workers.append(worker)
        worker.start()

    @Slot(dict)
    def _on_state_event(self, state: dict[str, Any]) -> None:
        self._offline = False
        self._apply_state(state)
        self._emit_all()
        self._sync_voice_loop()

    @Slot(str)
    def _on_event_error(self, _message: str) -> None:
        self._offline = True
        self._update_mode()
        self.statusChanged.emit()

    @Slot()
    def _on_chatbot_transcribed_text(self) -> None:
        self._transcribed_text = self._chatbot.transcribedText
        if _is_voice_exit_command(self._transcribed_text):
            logger.info("Voice exit command detected from transcribed text: %s", self._transcribed_text)
            self.exitChat()
            return

    @Slot()
    def _on_chatbot_partial_text(self) -> None:
        self._partial_text = self._chatbot.partialText

    @Slot(str, dict)
    def _on_worker_success(self, name: str, payload: dict[str, Any]) -> None:
        launched_followup_frame = False
        try:
            self._offline = False
            if name == "state":
                self._apply_state(payload)
            elif name in {"access-frame"}:
                self._merge_access_attempt(payload.get("attempt"))
                self._set_face_boxes(_boxes_from_attempt(payload.get("attempt")))
                self._handle_access_presence_payload(payload.get("presence"))
            elif name == "chat-start":
                reused = bool(payload.get("reused"))
                session = payload.get("session")
                if reused and session and self._chat_expanded:
                    self._merge_chat_session(session)
                    self._set_face_boxes(_coerce_boxes(payload.get("bboxes")))
                    self._set_chat_verification_active(False)
                    self._chat_verify_started_ms = 0
                    self._last_owner_seen_ms = _now_ms()
                    self._chat_error = ""
                    self._last_presence_check_ms = _now_ms()
                    session_id = session.get("session_id")
                    if session_id is not None and session_id != self._greeting_session_id:
                        self._greeting_session_id = session_id
                        user_name = session.get("given_name") or session.get("display_name") or session.get("full_name")
                        self._chatbot.triggerLiveGreeting(user_name)
                    self.messagesChanged.emit()
                    self.committedMessagesChanged.emit()
                elif self._chat_expanded and not self._session:
                    self.startChatVerification()
            elif name == "chat-verify-frame":
                session = payload.get("session")
                self._merge_chat_session(session)
                self._set_face_boxes(_coerce_boxes(payload.get("bboxes")))
                self._set_chat_verification_active(False)
                self._chat_verify_started_ms = 0
                self._last_owner_seen_ms = self._now_ms
                self._chat_error = ""
                self._last_presence_check_ms = _now_ms()
                session_id = (session or {}).get("session_id")
                if session_id is not None and session_id != self._greeting_session_id:
                    self._greeting_session_id = session_id
                    user_name = (session or {}).get("given_name") or (session or {}).get("display_name")
                    self._chatbot.triggerLiveGreeting(user_name)
                self.messagesChanged.emit()
                self.committedMessagesChanged.emit()
            elif name == "chat-presence-frame":
                launched_followup_frame = self._handle_presence_payload(payload)
            elif name in {"chat-message", "chat-audio"}:
                if payload.get("intent") == "EXIT" or payload.get("route") == "EXIT":
                    logger.info("Chatbot EXIT intent received in %s, exiting chat.", name)
                    self.exitChat()
                    return
                if name == "chat-message":
                    nav_source = payload.get("response") if isinstance(payload.get("response"), dict) else payload
                    nav_obj = nav_source.get("navigation") if isinstance(nav_source, dict) else None
                    nav_instructions = nav_source.get("instructions") if isinstance(nav_source, dict) else None
                    if isinstance(nav_obj, dict) and (
                        nav_obj.get("instructions")
                        or nav_obj.get("visualisations")
                        or nav_obj.get("qr_session")
                    ):
                        merged_nav = dict(nav_obj)
                        if "navigation_target" not in merged_nav and nav_source.get("navigation_target"):
                            merged_nav["navigation_target"] = nav_source["navigation_target"]
                        if "route_summary" not in merged_nav and nav_source.get("route_summary"):
                            merged_nav["route_summary"] = nav_source["route_summary"]
                        self._chatbot._on_navigation(merged_nav)
                    elif isinstance(nav_instructions, list) and nav_instructions:
                        self._chatbot._on_navigation(dict(nav_source))
                    else:
                        self._chatbot.clearNavigation()
                gui_latency_ms = (time.monotonic() - self._chat_message_start_mono) * 1000.0 if self._chat_message_start_mono > 0 else None
                edge_timing.log_receive("GUI_MESSAGE_RECEIVE", duration_ms=gui_latency_ms)
                session = payload.get("session")
                if session:
                    self._merge_chat_session(session)
                elif self._session:
                    user_text = payload.get("transcribed_input")
                    bot_text = payload.get("text_response")
                    citations = payload.get("citations", [])
                    options = payload.get("options", [])
                    history = list(self._live_history or self._session.get("conversation_history") or [])
                    now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
                    if user_text:
                        already_has_user = bool(
                            history
                            and history[-1].get("role") == "user"
                            and str(history[-1].get("content") or "").strip() == str(user_text).strip()
                        )
                        if not already_has_user:
                            history.append({"role": "user", "content": user_text, "created_at": now_iso, "citations": []})
                    if bot_text:
                        already_has_bot = bool(
                            history
                            and history[-1].get("role") == "assistant"
                            and str(history[-1].get("content") or "").strip() == str(bot_text).strip()
                        )
                        if not already_has_bot:
                            history.append({
                                "role": "assistant",
                                "content": bot_text,
                                "created_at": now_iso,
                                "citations": citations,
                                "options": options,
                            })
                    self._live_history = history
                    self._merge_chat_session({**self._session, "conversation_history": history})
                self._transcribed_text = ""
                self._partial_text = ""
                self._chat_error = ""
            elif name == "lock-chat":
                self._merge_chat_session(payload.get("session"))
            elif name == "end-chat":
                if self._state:
                    self._state = {**self._state, "active_chat_session": None, "chat_recoverable": False}
            self._camera_error = "" if name.endswith("frame") else self._camera_error
        finally:
            if name.endswith("frame") and not launched_followup_frame:
                self._frame_in_flight = False
            if name in {"chat-message", "chat-audio"}:
                self._chat_in_flight = False
            if name.endswith("frame"):
                self.uiChanged.emit()
                self._update_mode()
            else:
                self._emit_all()
            self._sync_voice_loop()
            if name == "access-frame" and self._chat_verification_active:
                self._schedule_frame(0)

    @Slot(str, str, int)
    def _on_worker_failure(self, name: str, message: str, _status_code: int) -> None:
        retry_chat_verification = False
        if name == "state":
            self._offline = True
        elif name == "chat-start":
            if self._chat_expanded and not self._session:
                self.startChatVerification()
                return
        elif name == "chat-verify-frame":
            if _status_code in (400, 401) and self._chat_expanded:
                self._chat_error = message if _status_code == 400 else ""
                self._set_chat_verification_active(True)
                retry_chat_verification = True
            else:
                self._chat_error = message or "Face verification failed."
                self._set_chat_verification_active(False)
        elif name in {"chat-message", "chat-audio", "lock-chat"}:
            self._chat_error = message or "Chatbot request failed."
            if name in {"chat-message", "chat-audio"}:
                gui_latency_ms = (time.monotonic() - self._chat_message_start_mono) * 1000.0 if self._chat_message_start_mono > 0 else None
                edge_timing.log_receive("GUI_MESSAGE_FAILURE", duration_ms=gui_latency_ms, error=message)
        if name in {"chat-message", "chat-audio"}:
            self._chat_in_flight = False
        elif name.endswith("frame"):
            self._camera_error = message or "Frame processing failed."
        if name.endswith("frame"):
            self._frame_in_flight = False
            self.uiChanged.emit()
            self._update_mode()
        else:
            self._emit_all()
        self._sync_voice_loop()
        if retry_chat_verification:
            self._schedule_frame(CHAT_VERIFY_RETRY_MS)

    def _handle_access_presence_payload(self, presence: dict[str, Any] | None) -> None:
        if not presence:
            if self._dwell_progress != 0.0 or self._presence_detected:
                self._dwell_progress = 0.0
                self._presence_detected = False
                self._presence_state = "IDLE"
                self.dwellProgressChanged.emit()
                self.presenceDetectionChanged.emit()
                self.uiChanged.emit()
            return

        state = str(presence.get("state", "IDLE"))
        progress = float(presence.get("dwell_progress", 0.0))
        intent_detected = bool(presence.get("intent_detected", False))

        changed = False
        if abs(self._dwell_progress - progress) > 0.005:
            self._dwell_progress = progress
            changed = True
            self.dwellProgressChanged.emit()

        presence_detected = state in {"PRESENCE_DETECTED", "DWELLING", "TRIGGERED"}
        if self._presence_detected != presence_detected or self._presence_state != state:
            self._presence_detected = presence_detected
            self._presence_state = state
            changed = True
            self.presenceDetectionChanged.emit()

        if changed:
            self.uiChanged.emit()

        if intent_detected:
            self.interactionIntentDetected.emit()
            if not self._chat_expanded and not self._session and not self._chat_verification_active:
                self.openChat()

    def _handle_presence_payload(self, payload: dict[str, Any]) -> bool:
        self._set_face_boxes(_coerce_boxes(payload.get("bboxes")))
        if payload.get("owner_present"):
            self._last_owner_seen_ms = _now_ms()
        if payload.get("ended"):
            if self._state:
                self._state = {**self._state, "active_chat_session": None, "chat_recoverable": False}
            self._chat_error = ""
            self.exitChat()
            return False
        if payload.get("session"):
            self._merge_chat_session(payload.get("session"))
        return False

    @Slot(dict)
    def _on_audio_response(self, payload: dict[str, Any]) -> None:
        if not self._chat_expanded:
            return
        if not self._session:
            self._state = {
                **(self._state or {}),
                "active_chat_session": {
                    "session_id": "guest_session",
                    "full_name": "Visitor",
                    "presence_state": "OWNER_PRESENT",
                    "conversation_history": list(self._live_history),
                },
                "chat_recoverable": False,
            }
        if payload.get("intent") == "EXIT" or payload.get("route") == "EXIT":
            logger.info("Chatbot EXIT intent received in audio response, exiting chat.")
            self.exitChat()
            return
        self._transcribed_text = ""
        self._partial_text = ""
        self._on_worker_success("chat-audio", payload)

    @Slot()
    def _on_chatbot_error(self) -> None:
        if self._chat_error != self._chatbot.error:
            self._chat_error = self._chatbot.error
            self.uiChanged.emit()

    def _merge_access_attempt(self, attempt: dict[str, Any] | None) -> None:
        if not self._state or not attempt:
            return
        self._state = {**self._state, "active_access_attempt": attempt}

    def _apply_state(self, state: dict[str, Any]) -> None:
        previous_session = self._session
        self._state = state
        session = self._session
        session_id = (session or {}).get("session_id")
        if session_id != self._history_session_id:
            self._history_session_id = session_id
            self._live_history = []
            self._transcribed_text = ""
            self._partial_text = ""
        if session:
            self._merge_chat_session(session)
        elif previous_session and self._chat_expanded and not self._chat_verification_active:
            self.exitChat()

    def _merge_chat_session(self, session: dict[str, Any] | None) -> None:
        if not self._state or not session:
            return
        session_id = session.get("session_id")
        if session_id != self._history_session_id:
            self._history_session_id = session_id
            self._live_history = []
            self._transcribed_text = ""
            self._partial_text = ""
        if session.get("presence_state") == "OWNER_PRESENT":
            self._last_owner_seen_ms = _now_ms()
        elif session.get("last_owner_seen_at"):
            last_seen = _parse_datetime(session.get("last_owner_seen_at"))
            if last_seen:
                self._last_owner_seen_ms = max(self._last_owner_seen_ms, int(last_seen.timestamp() * 1000))
        incoming = list(session.get("conversation_history") or [])
        if len(incoming) >= len(self._live_history):
            self._live_history = incoming
        session = {**session, "conversation_history": list(self._live_history)}
        self._state = {**self._state, "active_chat_session": session, "chat_recoverable": False}

    def _sync_voice_loop(self) -> None:
        should_run = bool(self._chat_expanded and self._session and not self._chat_verification_active)
        if should_run:
            self._chatbot.startVoiceLoop()
        else:
            self._chatbot.stopVoiceLoop()

    def _cleanup_worker(self, worker: QThread) -> None:
        if worker in self._workers:
            self._workers.remove(worker)
        worker.deleteLater()

    def _cleanup_events_worker(self, worker: _StateEventsWorker) -> None:
        if self._events_worker is worker:
            self._events_worker = None
        worker.deleteLater()

    def _schedule_frame(self, delay_ms: int) -> None:
        QTimer.singleShot(max(0, delay_ms), self._process_frame)

    def _set_face_boxes(self, boxes: list[list[int]]) -> None:
        self._face_boxes = boxes
        set_roi = getattr(self._camera, "set_face_roi", None)
        if callable(set_roi):
            primary = max(boxes, key=lambda b: max(0, b[2] - b[0]) * max(0, b[3] - b[1])) if boxes else None
            try:
                set_roi(primary)
            except Exception:
                pass

    def _set_chat_expanded(self, value: bool) -> None:
        if self._chat_expanded == value:
            return
        self._chat_expanded = value
        self.uiChanged.emit()

    def _set_chat_verification_active(self, value: bool) -> None:
        if self._chat_verification_active == value:
            return
        self._chat_verification_active = value
        self.uiChanged.emit()
        self._update_mode()

    def _emit_all(self) -> None:
        self.stateChanged.emit()
        self.uiChanged.emit()
        self.statusChanged.emit()
        self.messagesChanged.emit()
        self.committedMessagesChanged.emit()
        self._update_mode()

    def _update_mode(self) -> None:
        mode = self._derive_mode()
        if mode == self._mode:
            return
        self._mode = mode
        self.modeChanged.emit()
        self.uiChanged.emit()

    @Slot()
    def _play_access_feedback(self) -> None:
        if self._chat_expanded or self._session or self._chat_verification_active:
            return
        if self._access_feedback:
            self._access_feedback.play_for_mode(self._mode)

    def _derive_mode(self) -> str:
        if self._offline or not self._state:
            return "offline"
        if self._chat_verification_active:
            return "chat-verifying"

        session = self._session
        if self._chat_expanded:
            if session and session.get("locked"):
                return "chat-locked"
            if session:
                return "chat-active"

        attempt = self._attempt
        if attempt and not attempt.get("completed_at"):
            if int(attempt.get("face_count") or 0) > 0:
                return "access-verifying"
        if attempt and int(attempt.get("face_count") or 0) > 0 and self._is_recent_attempt(attempt):
            if attempt.get("access_decision") == "GRANTED":
                return "access-granted"
            return "access-denied"

        if session and session.get("locked"):
            return "chat-locked"
        if session:
            return "chat-active"
        return "idle"

    def _is_recent_attempt(self, attempt: dict[str, Any]) -> bool:
        completed = _parse_datetime(attempt.get("completed_at"))
        if completed is None:
            return False
        hold_seconds = self._timings.get("access_result_hold_seconds") or ACCESS_RESULT_HOLD_MS / 1000
        return self._now_ms - int(completed.timestamp() * 1000) <= int(float(hold_seconds) * 1000)

    @property
    def _session(self) -> dict[str, Any] | None:
        return (self._state or {}).get("active_chat_session")

    @property
    def _attempt(self) -> dict[str, Any] | None:
        return (self._state or {}).get("active_access_attempt")

    @property
    def _device(self) -> dict[str, Any]:
        return (self._state or {}).get("device") or {}

    @property
    def _timings(self) -> dict[str, Any]:
        return (self._state or {}).get("timings") or {}

    def _get_mode(self) -> str:
        return self._mode

    def _get_offline(self) -> bool:
        return self._offline or not self._state

    def _get_chat_expanded(self) -> bool:
        return self._chat_expanded

    def _get_chat_verification_active(self) -> bool:
        return self._chat_verification_active

    def _get_chat_camera_minimized(self) -> bool:
        return bool(self._chat_expanded)

    def _get_face_boxes(self) -> list:
        return self._face_boxes

    def _get_messages(self) -> list:
        session = self._session
        if not session or session.get("locked"):
            return []
        history = list(session.get("conversation_history") or [])

        temp_user = str(getattr(self, "_transcribed_text", "") or "").strip()
        temp_bot = str(getattr(self, "_partial_text", "") or "").strip()

        # Deduplicate user transcript if already committed to permanent history
        if temp_user:
            already_committed = False
            for item in reversed(history[-2:]):
                if item.get("role") == "user":
                    existing = str(item.get("content") or "").strip()
                    if existing == temp_user:
                        already_committed = True
                        break
            if not already_committed:
                history.append({"role": "user", "content": temp_user})

        # Append assistant streaming text as active assistant bubble
        if temp_bot:
            already_committed = False
            if history and history[-1].get("role") == "assistant":
                existing_bot = str(history[-1].get("content") or "").strip()
                if existing_bot == temp_bot:
                    already_committed = True
            if not already_committed:
                history.append({"role": "assistant", "content": temp_bot})

        return history

    def _get_committed_messages(self) -> list:
        session = self._session
        if not session or session.get("locked"):
            return []
        return list(session.get("conversation_history") or [])

    def _get_session_name(self) -> str:
        session = self._session or {}
        return str(
            session.get("full_name")
            or session.get("given_name")
            or session.get("display_name")
            or session.get("email")
            or "Visitor"
        )

    def _get_role_label(self) -> str:
        session = self._session or {}
        roles = [str(role).strip().upper() for role in (session.get("roles") or []) if str(role).strip()]
        return " / ".join(roles) if roles else "VISITOR"

    def _get_confidence_text(self) -> str:
        sim = (self._attempt or {}).get("similarity")
        if sim is None:
            sim = (self._session or {}).get("similarity")
        if sim is None:
            return ""
        try:
            value = float(sim)
        except (TypeError, ValueError):
            return ""
        if value <= 1.0:
            value *= 100.0
        pct = max(0, min(100, round(value)))
        return f"{pct}%"

    def _get_presence_state(self) -> str:
        session = self._session or {}
        return str(session.get("presence_state") or "UNKNOWN")

    def _get_access_title(self) -> str:
        if self._mode == "access-granted":
            name = _format_identity_name((self._attempt or {}).get("identity"))
            return f"Welcome, {name}" if name else "Access Granted"
        if self._mode == "access-denied":
            return "Access Denied"
        if self._mode == "access-verifying":
            return "Verifying…"
        if self._mode == "chat-verifying":
            return "Verify chatbot owner"
        return "Look at the camera"

    def _get_access_subtitle(self) -> str:
        attempt = self._attempt or {}
        if self._mode == "access-granted":
            return "Door unlocked • Tap chat or stay to ask a question"
        if self._mode == "chat-verifying":
            return "Keep your face centered to start a private chatbot session."
        if self._mode == "access-verifying":
            return _friendly_access_reason(attempt.get("reason")) or "Hold still — verifying identity…"
        if self._mode == "chat-active":
            return f"Chat session: {self._get_session_name()}"
        if self._dwell_progress > 0.0:
            return "Stay looking at the camera to open assistant…"
        if self._mode == "access-denied":
            return _friendly_access_reason(attempt.get("reason")) or "Access was denied."
        return "Position your face in frame to unlock"

    def _get_camera_error(self) -> str:
        return self._camera_error or self._camera.error

    def _get_chat_error(self) -> str:
        return self._chat_error

    def _get_device_id(self) -> str:
        return str(self._device.get("device_id") or "")

    def _get_device_name(self) -> str:
        return str(self._device.get("device_name") or "")

    def _get_cloud_sync(self) -> str:
        return str(self._device.get("cloud_sync") or "unknown")

    def _get_cloud_chatbot(self) -> str:
        return str(self._device.get("cloud_chatbot") or "unknown")

    def _get_dwell_progress(self) -> float:
        return self._dwell_progress

    def _get_presence_detected(self) -> bool:
        return self._presence_detected

    def _get_presence_detection_state(self) -> str:
        return self._presence_state

    mode = Property(str, _get_mode, notify=modeChanged)
    offline = Property(bool, _get_offline, notify=statusChanged)
    chatExpanded = Property(bool, _get_chat_expanded, notify=uiChanged)
    chatVerificationActive = Property(bool, _get_chat_verification_active, notify=uiChanged)
    chatCameraMinimized = Property(bool, _get_chat_camera_minimized, notify=uiChanged)
    faceBoxes = Property("QVariantList", _get_face_boxes, notify=uiChanged)
    messages = Property("QVariantList", _get_messages, notify=messagesChanged)
    committedMessages = Property("QVariantList", _get_committed_messages, notify=committedMessagesChanged)
    sessionName = Property(str, _get_session_name, notify=stateChanged)
    roleLabel = Property(str, _get_role_label, notify=stateChanged)
    confidenceText = Property(str, _get_confidence_text, notify=stateChanged)
    presenceState = Property(str, _get_presence_state, notify=stateChanged)
    accessTitle = Property(str, _get_access_title, notify=uiChanged)
    accessSubtitle = Property(str, _get_access_subtitle, notify=uiChanged)
    cameraError = Property(str, _get_camera_error, notify=uiChanged)
    chatError = Property(str, _get_chat_error, notify=uiChanged)
    deviceId = Property(str, _get_device_id, notify=statusChanged)
    deviceName = Property(str, _get_device_name, notify=statusChanged)
    cloudSync = Property(str, _get_cloud_sync, notify=statusChanged)
    cloudChatbot = Property(str, _get_cloud_chatbot, notify=statusChanged)
    dwellProgress = Property(float, _get_dwell_progress, notify=dwellProgressChanged)
    presenceDetected = Property(bool, _get_presence_detected, notify=presenceDetectionChanged)
    presenceDetectionState = Property(str, _get_presence_detection_state, notify=presenceDetectionChanged)


def _now_ms() -> int:
    return int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)


def _parse_datetime(value: Any) -> dt.datetime | None:
    if not value:
        return None
    try:
        text = str(value).replace("Z", "+00:00")
        parsed = dt.datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed
    except ValueError:
        return None


def _coerce_boxes(value: Any) -> list[list[int]]:
    boxes: list[list[int]] = []
    if isinstance(value, list):
        for item in value:
            if isinstance(item, list) and len(item) >= 4:
                try:
                    boxes.append([int(item[0]), int(item[1]), int(item[2]), int(item[3])])
                except (TypeError, ValueError):
                    continue
    return boxes


def _boxes_from_attempt(attempt: dict[str, Any] | None) -> list[list[int]]:
    if not attempt:
        return []
    boxes = _coerce_boxes(attempt.get("bboxes"))
    if boxes:
        return boxes
    return _coerce_boxes([attempt.get("bbox")])


_FRIENDLY_REASON_MAP: list[tuple[str, str]] = [
    ("face_too_small", "Move a little closer to the camera"),
    ("face_occupancy_too_low", "Move a little closer to the camera"),
    ("face_occupancy_too_high", "Step back slightly from the camera"),
    ("face_too_dark", "Lighting too dark — face the light"),
    ("face_overexposed", "Too bright — step slightly out of glare"),
    ("face_too_blurry", "Hold still for a moment"),
    ("face_yaw_too_large", "Look straight at the camera"),
    ("face_pitch_too_large", "Look straight at the camera"),
    ("face_roll_too_large", "Keep your head level"),
    ("face_boundary_truncated", "Center your face in the frame"),
    ("face_low_contrast", "Adjust angle for clearer lighting"),
    ("invalid_inter_eye_distance", "Move a little closer and face forward"),
    ("invalid_landmarks", "Look straight at the camera"),
    ("overall_quality_too_low", "Hold still and face the camera"),
    ("collecting liveness", "Hold still — checking liveness…"),
    ("collecting valid face", "Hold still — verifying identity…"),
    ("verifying face identity", "Hold still — verifying identity…"),
    ("not stable yet", "Hold still — locking onto face…"),
    ("not consistent across frames", "Hold still — verifying identity…"),
    ("spoofing/liveness", "Liveness check failed"),
    ("liveness check inconclusive", "Hold still — checking liveness…"),
    ("access policy denied", "No permission for this door"),
    ("unknown face", "Face not recognized"),
    ("user is inactive", "Account is inactive"),
    ("no face detected", "Position your face in frame to unlock"),
]


def _friendly_access_reason(reason: Any) -> str:
    raw = str(reason or "").strip()
    if not raw:
        return ""
    lowered = raw.lower()
    for needle, friendly in _FRIENDLY_REASON_MAP:
        if needle in lowered:
            return friendly
    return raw


def _format_identity_name(identity: Any) -> str:
    raw = str(identity or "").strip()
    if not raw or raw.isdigit():
        return ""
    if "@" in raw:
        local = raw.split("@", 1)[0].replace(".", " ").replace("_", " ").replace("-", " ").strip()
        return " ".join(part.capitalize() for part in local.split())
    return raw
