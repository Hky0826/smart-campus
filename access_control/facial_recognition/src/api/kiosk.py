"""Kiosk-facing API facade for the edge access-control UI.

The browser frontend is intentionally kept as a presentation layer. This module
owns short-lived UI state, keeps chatbot JWTs server-side, and delegates face
matching, token issuance, and RAG calls to existing backend services.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import math
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Literal, Optional

import numpy as np
from fastapi import APIRouter, File, HTTPException, UploadFile, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..config import RuntimeConfig
from ..face.types import AuthenticationResult
from ..pipelines.access_audio import EdgeAuthToken, EdgeAuthTokenClient
from .chatbot_client import ChatbotClient, ChatbotClientError
from ..hardware.door_controller import get_door_controller

try:
    from access_control.timing_logger import edge_timing
except ImportError:
    from timing_logger import edge_timing

try:
    import cv2
except Exception:  # pragma: no cover - depends on runtime image
    cv2 = None


logger = logging.getLogger(__name__)

PresenceState = Literal[
    "OWNER_PRESENT",
    "OWNER_TEMPORARILY_MISSING",
    "OWNER_LEFT",
    "DIFFERENT_PERSON_PRESENT",
    "UNKNOWN",
]
AccessDecision = Literal["PENDING", "VERIFYING", "GRANTED", "DENIED", "ERROR"]
_RETRY_AUTHENTICATION_RESULTS = {
    AuthenticationResult.RETRY_NO_FACE.value,
    AuthenticationResult.RETRY_UNSTABLE_TRACK.value,
    AuthenticationResult.RETRY_LOW_QUALITY.value,
    AuthenticationResult.RETRY_ALIGNMENT.value,
    AuthenticationResult.RETRY_INSUFFICIENT_SAMPLES.value,
}


class KioskTimingConfig(BaseModel):
    owner_missing_grace_seconds: int = Field(default=3)
    owner_absent_lock_seconds: int = Field(default=3)
    owner_absent_terminate_seconds: int = Field(default=10)
    access_result_hold_seconds: int = Field(default=4)
    recent_auth_reuse_seconds: int = Field(default=15)
    recent_auth_absence_clear_seconds: float = Field(default=3.0)


class KioskDeviceStatus(BaseModel):
    edge_api: str
    cloud_sync: str
    cloud_chatbot: str
    sync_cloud_url: str
    device_id: str
    device_name: str


class ChatMessage(BaseModel):
    role: Literal["user", "assistant", "system"]
    content: str
    created_at: str
    citations: list[dict[str, Any]] = Field(default_factory=list)
    options: list[str] = Field(default_factory=list)


class ChatSessionView(BaseModel):
    session_id: str
    authenticated_user_id: Optional[int] = None
    email: Optional[str] = None
    full_name: Optional[str] = None
    roles: list[str] = Field(default_factory=list)
    cloud_session_id: Optional[int] = None
    owner_face_track_id: Optional[str] = None
    owner_absent_since: Optional[str] = None
    last_owner_seen_at: Optional[str] = None
    last_interaction_at: str
    presence_state: PresenceState
    expires_at: Optional[str] = None
    locked: bool = False
    conversation_history: list[ChatMessage] = Field(default_factory=list)


class AccessAttemptView(BaseModel):
    attempt_id: str
    detected_user_id: Optional[int] = None
    identity: Optional[str] = None
    door_id: str
    access_decision: AccessDecision
    reason: Optional[str] = None
    similarity: Optional[float] = None
    face_count: int = 0
    bbox: Optional[list[int]] = None
    bboxes: list[list[int]] = Field(default_factory=list)
    created_at: str
    completed_at: Optional[str] = None


class KioskStateResponse(BaseModel):
    device: KioskDeviceStatus
    timings: KioskTimingConfig
    active_chat_session: Optional[ChatSessionView] = None
    active_access_attempt: Optional[AccessAttemptView] = None
    chat_recoverable: bool = False


class PresenceStatusView(BaseModel):
    state: str = "IDLE"
    dwell_progress: float = 0.0
    dwell_seconds: float = 0.0
    candidate_bbox: Optional[list[int]] = None
    candidate_track_id: Optional[str] = None
    attention_valid: bool = False
    intent_detected: bool = False


class AccessRequestResponse(BaseModel):
    attempt: AccessAttemptView
    presence: Optional[PresenceStatusView] = None


class ChatVerifyResponse(BaseModel):
    session: ChatSessionView
    bboxes: list[list[int]] = Field(default_factory=list)
    reopened: bool = False


class ChatStartResponse(BaseModel):
    reused: bool = False
    session: Optional[ChatSessionView] = None
    bboxes: list[list[int]] = Field(default_factory=list)


class ChatPresenceResponse(BaseModel):
    session: Optional[ChatSessionView] = None
    owner_present: bool
    ended: bool = False
    bboxes: list[list[int]] = Field(default_factory=list)


class ChatMessageRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)


class ChatMessageResponse(BaseModel):
    session: ChatSessionView
    answer: str
    citations: list[dict[str, Any]] = Field(default_factory=list)
    access_granted: bool
    status_message: Optional[str] = None
    response_time_ms: Optional[int] = None
    query_id: Optional[int] = None
    response_scope: str = "DOCUMENT"
    personal_intent: Optional[str] = None
    navigation_target: Optional[dict[str, Any]] = None
    options: list[str] = Field(default_factory=list)


class ChatAudioResponse(BaseModel):
    session: ChatSessionView
    transcribed_input: Optional[str] = None
    answer: str
    audio_response: Optional[str] = None
    citations: list[dict[str, Any]] = Field(default_factory=list)
    access_granted: bool
    status: str
    status_message: Optional[str] = None
    response_time_ms: Optional[int] = None
    query_id: Optional[int] = None
    response_scope: str = "DOCUMENT"
    personal_intent: Optional[str] = None
    navigation_target: Optional[dict[str, Any]] = None
    options: list[str] = Field(default_factory=list)


class ChatGreetingAudioResponse(BaseModel):
    session: ChatSessionView
    text: str
    audio_response: Optional[str] = None
    encoding: str = "pcm_s16le"
    sample_rate: int = 24000


class ChatLiveConfigResponse(BaseModel):
    ws_url: str
    cloud_url: str
    device_id: str
    access_token: Optional[str] = None
    session_id: Optional[int] = None
    user_id: Optional[int] = None
    roles: list[str] = Field(default_factory=list)


class DoorUnlockRequest(BaseModel):
    duration_seconds: Optional[float] = Field(default=None, ge=0.5, le=60.0)


class DoorStatusResponse(BaseModel):
    state: str
    is_unlocked: bool
    is_simulated: bool
    enabled: bool
    pin: int
    active_high: bool
    unlock_count: int
    remaining_seconds: float


@dataclass
class _StoredChatSession:
    view: ChatSessionView
    token: EdgeAuthToken | None = None
    owner_embedding: np.ndarray | None = None
    history: list[ChatMessage] = field(default_factory=list)
    owner_absent_since: dt.datetime | None = None


@dataclass
class _RecentAccessAuth:
    user_id: int
    identity: Optional[str]
    owner_embedding: np.ndarray | None
    owner_track_id: Optional[str]
    pad_score: float
    pad_model_version: str
    authenticated_at: dt.datetime
    last_seen_at: dt.datetime
    bboxes: list[list[int]] = field(default_factory=list)


class KioskStateStore:
    """Thread-safe in-memory kiosk state.

    This state is deliberately short-lived. Durable auth, RBAC, face templates,
    access logs, sync state, and chatbot audit records remain in the existing
    backend/database layers.
    """

    def __init__(
        self,
        config: RuntimeConfig,
        timings: KioskTimingConfig | None = None,
        clock: Callable[[], dt.datetime] | None = None,
    ) -> None:
        self.config = config
        self.timings = timings or KioskTimingConfig()
        self._lock = threading.Lock()
        self._access_attempt: AccessAttemptView | None = None
        self._chat_session: _StoredChatSession | None = None
        self._recoverable_chat_session: _StoredChatSession | None = None
        self._recent_auth: _RecentAccessAuth | None = None
        self._clock = clock or (lambda: dt.datetime.now(dt.timezone.utc))

    def _now(self) -> dt.datetime:
        value = self._clock()
        return value if value.tzinfo is not None else value.replace(tzinfo=dt.timezone.utc)

    def state(self, cloud_status: str, sync_status: str = "unknown") -> KioskStateResponse:
        with self._lock:
            return KioskStateResponse(
                device=KioskDeviceStatus(
                    edge_api="ok",
                    cloud_sync=sync_status,
                    cloud_chatbot=cloud_status,
                    sync_cloud_url=self.config.sync_cloud_url,
                    device_id=self.config.sync_device_id,
                    device_name=self.config.sync_device_name,
                ),
                timings=self.timings,
                active_chat_session=self._safe_chat_view_locked(),
                active_access_attempt=self._access_attempt,
                chat_recoverable=self._recoverable_chat_session is not None,
            )

    def start_access_attempt(self) -> AccessAttemptView:
        now = self._now().isoformat()
        with self._lock:
            self._access_attempt = AccessAttemptView(
                attempt_id=str(uuid.uuid4()),
                door_id=self.config.sync_device_id,
                access_decision="VERIFYING",
                created_at=now,
            )
            return self._access_attempt

    def complete_access_attempt(
        self,
        result: dict[str, Any],
        owner_embedding: np.ndarray | None = None,
    ) -> AccessAttemptView:
        now_dt = self._now()
        now = now_dt.isoformat()
        with self._lock:
            attempt = self._access_attempt or AccessAttemptView(
                attempt_id=str(uuid.uuid4()),
                door_id=self.config.sync_device_id,
                access_decision="VERIFYING",
                created_at=now,
            )
            granted = bool(result.get("access_granted"))
            detected_user_id = _optional_int(result.get("user_id")) if granted else None
            authentication_result = str(result.get("authentication_result") or "")
            is_retry = authentication_result in _RETRY_AUTHENTICATION_RESULTS
            attempt.detected_user_id = detected_user_id
            attempt.identity = str(result.get("identity")) if granted and result.get("identity") is not None else None
            if granted:
                attempt.access_decision = "GRANTED"
                if not result.get("cached"):
                    try:
                        get_door_controller().unlock()
                    except Exception as exc:
                        logger.error("Failed to unlock door on access granted: %s", exc)
            elif is_retry:
                attempt.access_decision = "VERIFYING"
            elif authentication_result == AuthenticationResult.SYSTEM_ERROR.value:
                attempt.access_decision = "ERROR"
            else:
                attempt.access_decision = "DENIED"
            attempt.reason = None if granted else str(result.get("reason") or "Access denied")
            attempt.similarity = _optional_float(result.get("similarity"))
            attempt.face_count = int(result.get("face_count") or 0)
            attempt.bbox = _coerce_bbox(result.get("bbox"))
            attempt.bboxes = _coerce_bboxes(result.get("bboxes"), attempt.bbox)
            attempt.completed_at = None if is_retry else now
            self._access_attempt = attempt

            if granted and detected_user_id is not None:
                same_recent = (
                    self._recent_auth is not None
                    and self._recent_auth.user_id == detected_user_id
                )
                emb = _copy_embedding(owner_embedding)
                if emb is None and same_recent:
                    emb = _copy_embedding(self._recent_auth.owner_embedding)
                pad_score_val = _optional_float(result.get("pad_score"))
                if pad_score_val is None:
                    pad_score_val = self._recent_auth.pad_score if same_recent else 0.0
                pad_model_ver = str(
                    result.get("pad_model_version")
                    or (self._recent_auth.pad_model_version if same_recent else "minifasnet-v2")
                )
                track_id_raw = result.get("track_id")
                track_id_str = (
                    str(track_id_raw)
                    if track_id_raw is not None
                    else (self._recent_auth.owner_track_id if same_recent else None)
                )
                self._recent_auth = _RecentAccessAuth(
                    user_id=detected_user_id,
                    identity=attempt.identity or (self._recent_auth.identity if same_recent else None),
                    owner_embedding=emb,
                    owner_track_id=track_id_str,
                    pad_score=float(pad_score_val),
                    pad_model_version=pad_model_ver,
                    authenticated_at=self._recent_auth.authenticated_at if same_recent else now_dt,
                    last_seen_at=now_dt,
                    bboxes=list(attempt.bboxes),
                )
            elif attempt.access_decision == "DENIED":
                self._recent_auth = None
            elif attempt.face_count == 0 and self._recent_auth is not None:
                absent_sec = (now_dt - self._recent_auth.last_seen_at).total_seconds()
                if absent_sec >= self.timings.recent_auth_absence_clear_seconds:
                    self._recent_auth = None

            if self._chat_session is not None and granted:
                chat_user_id = self._chat_session.view.authenticated_user_id
                if detected_user_id == chat_user_id:
                    self._chat_session.owner_absent_since = None
                    self._chat_session.view.owner_absent_since = None
                    self._chat_session.view.presence_state = "OWNER_PRESENT"
                    self._chat_session.view.last_owner_seen_at = now
                    self._chat_session.view.locked = False

            return attempt

    def get_fresh_recent_auth(self) -> _RecentAccessAuth | None:
        """Return a copy of the most recent access GRANT if still within the reuse window."""
        now_dt = self._now()
        with self._lock:
            recent = self._recent_auth
            if recent is None:
                return None
            if (now_dt - recent.last_seen_at).total_seconds() > self.timings.recent_auth_reuse_seconds:
                self._recent_auth = None
                return None
            return _RecentAccessAuth(
                user_id=recent.user_id,
                identity=recent.identity,
                owner_embedding=_copy_embedding(recent.owner_embedding),
                owner_track_id=recent.owner_track_id,
                pad_score=recent.pad_score,
                pad_model_version=recent.pad_model_version,
                authenticated_at=recent.authenticated_at,
                last_seen_at=recent.last_seen_at,
                bboxes=list(recent.bboxes),
            )

    def start_chat_session(
        self,
        token: EdgeAuthToken | None = None,
        full_name: str | None = None,
        given_name: str | None = None,
        owner_embedding: np.ndarray | None = None,
        owner_face_track_id: str | None = None,
    ) -> ChatSessionView:
        now = self._now().isoformat()
        full_name = full_name or (token.full_name if token else None)
        given_name = given_name or (token.given_name if token else None)
        view = ChatSessionView(
            session_id=str(uuid.uuid4()),
            authenticated_user_id=token.user_id if token else None,
            email=token.email if token else None,
            full_name=full_name,
            roles=list(token.roles) if token else [],
            cloud_session_id=token.session_id if token else None,
            owner_face_track_id=owner_face_track_id,
            owner_absent_since=None,
            last_owner_seen_at=now,
            last_interaction_at=now,
            presence_state="OWNER_PRESENT",
            expires_at=_format_datetime(token.expires_at) if token else None,
            locked=False,
        )
        # ``given_name`` is a separate field because a valid given name can be
        # multi-word (for example, "Nur Aisyah"). Fall back to the first token
        # only for legacy tokens that predate the field.
        first_name = " ".join(given_name.split()) if given_name and given_name.strip() else ""
        if not first_name and full_name and full_name.strip():
            first_name = full_name.strip().split()[0]
        greeting_text = f"Hi {first_name}, how may I help you today?" if first_name else "Hi, how may I help you today?"
        history = [ChatMessage(role="assistant", content=greeting_text, created_at=now)]
        with self._lock:
            self._chat_session = _StoredChatSession(
                view=view,
                token=token,
                owner_embedding=_copy_embedding(owner_embedding),
                history=history,
            )
            self._recoverable_chat_session = None
            return self._safe_chat_view_locked() or view

    def lock_chat_session(self, presence_state: PresenceState = "OWNER_TEMPORARILY_MISSING") -> ChatSessionView | None:
        with self._lock:
            if self._chat_session is None:
                return None
            now = self._now()
            if self._chat_session.owner_absent_since is None:
                self._chat_session.owner_absent_since = now
                self._chat_session.view.owner_absent_since = now.isoformat()
            self._chat_session.view.presence_state = presence_state
            self._chat_session.view.locked = True
            self._recoverable_chat_session = self._chat_session
            locked_view = self._safe_chat_view_locked()
            self._chat_session = None
            return locked_view

    def end_chat_session(self) -> None:
        with self._lock:
            self._chat_session = None
            self._recoverable_chat_session = None

    def append_chat_exchange(
        self,
        user_text: str,
        answer: str,
        citations: list[dict[str, Any]],
        options: list[str] | None = None,
    ) -> ChatSessionView:
        now = self._now().isoformat()
        with self._lock:
            target_session = self._chat_session
            if target_session is None:
                target_session = self._recoverable_chat_session
            if target_session is None:
                self._chat_session = _StoredChatSession(
                    view=ChatSessionView(
                        session_id=str(uuid.uuid4()),
                        authenticated_user_id=None,
                        email=None,
                        full_name="Visitor",
                        roles=[],
                        cloud_session_id=None,
                        owner_face_track_id=None,
                        owner_absent_since=None,
                        last_owner_seen_at=now,
                        last_interaction_at=now,
                        presence_state="OWNER_PRESENT",
                        expires_at=None,
                        locked=False,
                    ),
                    token=None,
                    owner_embedding=None,
                    history=[],
                )
                target_session = self._chat_session

            target_session.history.append(ChatMessage(role="user", content=user_text, created_at=now))
            target_session.history.append(
                ChatMessage(
                    role="assistant",
                    content=answer,
                    created_at=now,
                    citations=citations,
                    options=options or [],
                )
            )
            target_session.view.last_interaction_at = now
            if target_session.view.presence_state == "OWNER_PRESENT":
                target_session.owner_absent_since = None
                target_session.view.owner_absent_since = None
                target_session.view.last_owner_seen_at = now
            return self._safe_chat_view_locked() or target_session.view

    def current_token(self) -> EdgeAuthToken | None:
        with self._lock:
            if self._chat_session is not None:
                return self._chat_session.token
            if self._recoverable_chat_session is not None:
                return self._recoverable_chat_session.token
            return None

    def recent_chat_history(self, limit: int = 3) -> list[dict[str, str]]:
        """Extract recent conversation turns as [{'user': '...', 'assistant': '...'}] from active session history."""
        with self._lock:
            target = self._chat_session or self._recoverable_chat_session
            if not target or not target.history:
                return []
            turns: list[dict[str, str]] = []
            current_turn: dict[str, str] = {}
            for msg in target.history:
                if msg.role == "user":
                    if "user" in current_turn:
                        turns.append(current_turn)
                        current_turn = {}
                    current_turn["user"] = msg.content
                elif msg.role == "assistant":
                    current_turn["assistant"] = msg.content
                    turns.append(current_turn)
                    current_turn = {}
            if current_turn:
                turns.append(current_turn)
            return turns[-limit:]

    def recoverable_chat_session_view(self) -> ChatSessionView | None:
        with self._lock:
            if self._recoverable_chat_session is None:
                return None
            view = self._recoverable_chat_session.view.model_copy(deep=True)
            view.conversation_history = list(self._recoverable_chat_session.history)
            return view

    def current_chat_session(self) -> ChatSessionView | None:
        """Return a snapshot of the active chat session for API responses."""
        with self._lock:
            return self._safe_chat_view_locked()

    def current_chat_user_id(self) -> int | None:
        with self._lock:
            if self._chat_session is None:
                return None
            return self._chat_session.view.authenticated_user_id

    def current_owner_embedding(self) -> np.ndarray | None:
        with self._lock:
            if self._chat_session is None:
                return None
            return _copy_embedding(self._chat_session.owner_embedding)

    def recoverable_owner_embedding(self) -> np.ndarray | None:
        with self._lock:
            if self._recoverable_chat_session is None:
                return None
            return _copy_embedding(self._recoverable_chat_session.owner_embedding)

    def current_owner_track_id(self) -> str | None:
        with self._lock:
            if self._chat_session is None:
                return None
            return self._chat_session.view.owner_face_track_id

    def update_owner_track_id(self, track_id: str | int | None) -> None:
        with self._lock:
            tid_str = None if track_id is None else str(track_id)
            if self._chat_session:
                self._chat_session.view.owner_face_track_id = tid_str
            if self._recoverable_chat_session:
                self._recoverable_chat_session.view.owner_face_track_id = tid_str

    def update_owner_presence(self, owner_present: bool, bboxes: list[list[int]] | None = None) -> ChatPresenceResponse:
        now = self._now()
        now_text = now.isoformat()
        frame_bboxes = bboxes or []
        with self._lock:
            self._safe_chat_view_locked()
            if self._chat_session is None:
                if self._recoverable_chat_session is not None and not owner_present:
                    absent_since = self._recoverable_chat_session.owner_absent_since
                    terminate_after = self.timings.owner_absent_terminate_seconds
                    if absent_since is not None and (now - absent_since).total_seconds() >= terminate_after:
                        self._recoverable_chat_session = None
                        return ChatPresenceResponse(owner_present=False, ended=True, bboxes=frame_bboxes)
                    return ChatPresenceResponse(owner_present=False, ended=False, bboxes=frame_bboxes)
                return ChatPresenceResponse(owner_present=False, ended=True, bboxes=frame_bboxes)

            if owner_present:
                self._chat_session.owner_absent_since = None
                self._chat_session.view.owner_absent_since = None
                self._chat_session.view.presence_state = "OWNER_PRESENT"
                self._chat_session.view.last_owner_seen_at = now_text
                self._chat_session.view.locked = False
                return ChatPresenceResponse(
                    session=self._safe_chat_view_locked(),
                    owner_present=True,
                    ended=False,
                    bboxes=frame_bboxes,
                )

            if self._chat_session.owner_absent_since is None:
                self._chat_session.owner_absent_since = now
                self._chat_session.view.owner_absent_since = now_text

            elapsed = (now - self._chat_session.owner_absent_since).total_seconds()
            lock_after = self.timings.owner_missing_grace_seconds + self.timings.owner_absent_lock_seconds
            terminate_after = self.timings.owner_absent_terminate_seconds
            if elapsed >= terminate_after:
                self._recoverable_chat_session = None
                self._chat_session.view.owner_absent_since = now_text
                self._chat_session.view.presence_state = "OWNER_LEFT"
                self._chat_session.view.locked = False
                self._chat_session = None
                return ChatPresenceResponse(owner_present=False, ended=True, bboxes=frame_bboxes)

            if elapsed >= lock_after:
                self._chat_session.view.presence_state = "OWNER_TEMPORARILY_MISSING"
                self._chat_session.view.locked = True
                self._recoverable_chat_session = self._chat_session
                self._chat_session = None
                return ChatPresenceResponse(owner_present=False, ended=False, bboxes=frame_bboxes)

            self._chat_session.view.presence_state = "OWNER_TEMPORARILY_MISSING"
            self._chat_session.view.locked = False
            return ChatPresenceResponse(
                session=self._safe_chat_view_locked(),
                owner_present=False,
                ended=False,
                bboxes=frame_bboxes,
            )

    def reopen_chat_session(self, bboxes: list[list[int]] | None = None) -> ChatPresenceResponse:
        now = self._now()
        now_text = now.isoformat()
        with self._lock:
            if self._recoverable_chat_session is None:
                return ChatPresenceResponse(owner_present=False, ended=True, bboxes=bboxes or [])

            absent_since = self._recoverable_chat_session.owner_absent_since
            terminate_after = self.timings.owner_absent_terminate_seconds
            if absent_since is not None and (now - absent_since).total_seconds() >= terminate_after:
                self._recoverable_chat_session = None
                return ChatPresenceResponse(owner_present=False, ended=True, bboxes=bboxes or [])

            self._chat_session = self._recoverable_chat_session
            self._recoverable_chat_session = None
            self._chat_session.owner_absent_since = None
            self._chat_session.view.owner_absent_since = None
            self._chat_session.view.presence_state = "OWNER_PRESENT"
            self._chat_session.view.last_owner_seen_at = now_text
            self._chat_session.view.locked = False
            return ChatPresenceResponse(
                session=self._safe_chat_view_locked(),
                owner_present=True,
                ended=False,
                bboxes=bboxes or [],
            )

    def _safe_chat_view_locked(self) -> ChatSessionView | None:
        for attribute in ("_chat_session", "_recoverable_chat_session"):
            session = getattr(self, attribute)
            if session is not None and session.owner_absent_since is not None:
                if (self._now() - session.owner_absent_since).total_seconds() >= self.timings.owner_absent_terminate_seconds:
                    setattr(self, attribute, None)
        if self._chat_session is None:
            return None
        view = self._chat_session.view.model_copy(deep=True)
        view.conversation_history = [] if view.locked else list(self._chat_session.history)
        if view.locked:
            view.email = None
            view.full_name = None
            view.roles = []
            view.expires_at = None
        return view


def create_kiosk_router(
    *,
    runtime_config: Callable[[], RuntimeConfig],
    access_pipeline: Callable[[], Any],
    chatbot_client: Callable[[], ChatbotClient],
    sync_status: Callable[[], str] | None = None,
    publish_frame_fn: Callable[[Any, Any], None] | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/kiosk", tags=["Edge Kiosk UI"])
    store = KioskStateStore(runtime_config())

    @router.get("/state", response_model=KioskStateResponse)
    def get_state() -> KioskStateResponse:
        return store.state(_cloud_status(chatbot_client), _sync_status(sync_status))

    @router.get("/events")
    async def events() -> StreamingResponse:
        async def stream():
            while True:
                cloud, sync = await asyncio.gather(
                    asyncio.to_thread(_cloud_status, chatbot_client),
                    asyncio.to_thread(_sync_status, sync_status),
                )
                state = store.state(cloud, sync)
                yield f"event: state\ndata: {state.model_dump_json()}\n\n"
                await asyncio.sleep(2)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.post("/access/request", response_model=AccessRequestResponse)
    def request_access() -> AccessRequestResponse:
        return AccessRequestResponse(attempt=store.start_access_attempt())

    @router.post("/access/frame", response_model=AccessRequestResponse)
    async def verify_access_frame(file: UploadFile = File(...)) -> AccessRequestResponse:
        frame = await _decode_upload(file)
        pipeline = access_pipeline()
        try:
            result = pipeline.process_frame(frame)
            if callable(publish_frame_fn):
                publish_frame_fn(frame, result)
        except Exception as exc:
            logger.exception("Kiosk access verification failed")
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
        owner_embedding = None
        if result.get("access_granted"):
            getter = getattr(pipeline, "get_last_granted_embedding", None)
            if callable(getter):
                owner_embedding = getter(result.get("track_id"))
        presence_payload = result.get("presence")
        presence_view = None
        if presence_payload:
            presence_view = PresenceStatusView(
                state=str(presence_payload.get("state", "IDLE")),
                dwell_progress=float(presence_payload.get("dwell_progress", 0.0)),
                dwell_seconds=float(presence_payload.get("dwell_seconds", 0.0)),
                candidate_bbox=presence_payload.get("candidate_bbox"),
                candidate_track_id=str(presence_payload.get("candidate_track_id")) if presence_payload.get("candidate_track_id") is not None else None,
                attention_valid=bool(presence_payload.get("attention_valid", False)),
                intent_detected=bool(presence_payload.get("intent_detected", False)),
            )
        return AccessRequestResponse(
            attempt=store.complete_access_attempt(result, owner_embedding=owner_embedding),
            presence=presence_view,
        )

    @router.post("/door/unlock", response_model=DoorStatusResponse)
    def unlock_door(body: Optional[DoorUnlockRequest] = None) -> DoorStatusResponse:
        door = get_door_controller()
        duration = body.duration_seconds if body else None
        door.unlock(duration=duration)
        return DoorStatusResponse(**door.get_state())

    @router.get("/door/status", response_model=DoorStatusResponse)
    def get_door_status() -> DoorStatusResponse:
        door = get_door_controller()
        return DoorStatusResponse(**door.get_state())

    @router.post("/chat/start", response_model=ChatStartResponse)
    async def start_chat_from_access() -> ChatStartResponse:
        active = store.current_chat_session()
        if active is not None and not active.locked:
            return ChatStartResponse(reused=True, session=active)

        recent = store.get_fresh_recent_auth()
        if recent is None or recent.owner_embedding is None:
            return ChatStartResponse(reused=False, session=None)

        pipeline = access_pipeline()
        token = await asyncio.to_thread(
            _try_issue_registered_token,
            pipeline,
            recent.owner_embedding,
            runtime_config(),
            pad_score=recent.pad_score,
            pad_model_version=recent.pad_model_version,
        )
        try:
            pipeline.notify_chat_started()
        except Exception:
            pass
        session = store.start_chat_session(
            token=token,
            full_name=(token.full_name if token else recent.identity),
            given_name=(token.given_name if token else None),
            owner_embedding=recent.owner_embedding,
            owner_face_track_id=recent.owner_track_id,
        )
        logger.info(
            "Chatbot session started immediately from recent access GRANT (user_id=%s, token_issued=%s)",
            recent.user_id,
            token is not None,
        )
        return ChatStartResponse(reused=True, session=session, bboxes=recent.bboxes)

    @router.post("/chat/verify/frame", response_model=ChatVerifyResponse)
    async def verify_chat_owner(file: UploadFile = File(...)) -> ChatVerifyResponse:
        frame = await _decode_upload(file)
        try:
            pipeline = access_pipeline()
            result = pipeline.describe_faces(frame, include_embeddings=True, include_pad=True)
        except Exception as exc:
            logger.exception("Kiosk chatbot owner verification failed")
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc

        faces = result.get("faces", [])
        if len(faces) > 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Only one person can be in the frame.",
            )

        owner_face = _first_face_with_embedding(result)
        if owner_face is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="No usable face detected.")

        if getattr(pipeline.config, "require_liveness", True) or getattr(pipeline.config, "pad_required", False):
            if owner_face.get("pad_state") == "spoof":
                logger.warning("Chatbot owner verification rejected: PAD liveness failed")
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Liveness check failed.")

        owner_embedding = owner_face["embedding"]
        owner_track_id = str(owner_face["track_id"]) if owner_face.get("track_id") is not None else None
        pad_score = float(owner_face.get("pad_score") or 0.0)
        pad_model_version = str(owner_face.get("pad_model_version") or "minifasnet-v2")
        token = await asyncio.to_thread(
            _try_issue_registered_token,
            pipeline,
            owner_embedding,
            runtime_config(),
            pad_score=pad_score,
            pad_model_version=pad_model_version,
        )
        try:
            pipeline.notify_chat_started()
        except Exception:
            pass
        return ChatVerifyResponse(
            session=store.start_chat_session(
                token=token,
                full_name=token.full_name if token else None,
                given_name=token.given_name if token else None,
                owner_embedding=owner_embedding,
                owner_face_track_id=owner_track_id,
            ),
            bboxes=_result_bboxes(result),
        )

    @router.post("/chat/presence/frame", response_model=ChatPresenceResponse)
    async def verify_chat_owner_presence(file: UploadFile = File(...)) -> ChatPresenceResponse:
        owner_embedding = store.current_owner_embedding()
        if owner_embedding is None:
            return ChatPresenceResponse(owner_present=False, ended=True)

        frame = await _decode_upload(file)
        owner_track_id = store.current_owner_track_id()
        try:
            owner_present, new_track_id, bboxes = _detect_owner_presence(
                access_pipeline(), frame, owner_embedding, owner_track_id=owner_track_id
            )
            if owner_present and new_track_id is not None and str(new_track_id) != owner_track_id:
                store.update_owner_track_id(new_track_id)
        except Exception as exc:
            logger.exception("Kiosk chatbot owner presence check failed")
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc

        return store.update_owner_presence(owner_present, bboxes)

    @router.post("/chat/reopen/frame", response_model=ChatPresenceResponse)
    async def reopen_chat_owner(file: UploadFile = File(...)) -> ChatPresenceResponse:
        owner_embedding = store.recoverable_owner_embedding()
        if owner_embedding is None:
            return ChatPresenceResponse(owner_present=False, ended=True)

        frame = await _decode_upload(file)
        try:
            owner_present, new_track_id, bboxes = _detect_owner_presence(
                access_pipeline(), frame, owner_embedding, owner_track_id=None
            )
            if owner_present and new_track_id is not None:
                store.update_owner_track_id(new_track_id)
        except Exception as exc:
            logger.exception("Kiosk chatbot owner recovery check failed")
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc

        if owner_present:
            return store.reopen_chat_session(bboxes)
        return ChatPresenceResponse(owner_present=False, ended=False, bboxes=bboxes)

    @router.post("/chat/message", response_model=ChatMessageResponse)
    def send_chat_message(body: ChatMessageRequest) -> ChatMessageResponse:
        t0 = time.monotonic()
        edge_timing.log_send("REST_PROXY_MESSAGE_SEND", query=(body.query or "")[:60])
        token = store.current_token()
        chat_history = store.recent_chat_history(limit=3)
        try:
            response = chatbot_client().chat(
                query=body.query,
                jwt_token=token.access_token if token else None,
                device_id=runtime_config().sync_device_id,
                session_id=token.session_id if token else None,
                chat_history=chat_history or None,
            )
            round_trip_ms = (time.monotonic() - t0) * 1000.0
            edge_timing.log_receive(
                "REST_PROXY_MESSAGE_RECEIVE",
                duration_ms=round_trip_ms,
                response_time_ms=response.get("response_time_ms"),
                answer_len=len(str(response.get("answer") or "")),
            )
        except ChatbotClientError as exc:
            round_trip_ms = (time.monotonic() - t0) * 1000.0
            edge_timing.log_receive("REST_PROXY_MESSAGE_ERROR", duration_ms=round_trip_ms, error=str(exc))
            status_code = exc.status_code or status.HTTP_502_BAD_GATEWAY
            raise HTTPException(status_code=status_code, detail=str(exc)) from exc

        citations = response.get("citations", [])
        options = response.get("options", [])
        session = store.append_chat_exchange(
            body.query,
            str(response.get("answer") or ""),
            citations,
            options=options,
        )
        return ChatMessageResponse(
            session=session,
            answer=str(response.get("answer") or ""),
            citations=citations,
            access_granted=bool(response.get("access_granted")),
            status_message=response.get("status_message"),
            response_time_ms=response.get("response_time_ms"),
            query_id=response.get("query_id"),
            response_scope=response.get("response_scope", "DOCUMENT"),
            personal_intent=response.get("personal_intent"),
            navigation_target=response.get("navigation_target"),
            options=options,
        )

    @router.post("/chat/stream")
    async def send_chat_stream(body: ChatMessageRequest):
        token = store.current_token()
        chat_history = store.recent_chat_history(limit=3)
        headers = {"Accept": "text/event-stream", "Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token.access_token}"

        payload = {
            "query": body.query,
            "device_id": runtime_config().sync_device_id,
        }
        if token and token.session_id is not None:
            payload["session_id"] = token.session_id
        if chat_history:
            payload["chat_history"] = chat_history

        async def stream_generator():
            cloud_url = f"{runtime_config().sync_cloud_url.rstrip('/')}/api/chatbot/chat/stream"
            import httpx
            import json
            current_event = None
            try:
                async with httpx.AsyncClient() as client:
                    async with client.stream(
                        "POST", cloud_url, json=payload, headers=headers, timeout=httpx.Timeout(60.0, connect=5.0)
                    ) as resp:
                        if resp.status_code >= 400:
                            err_body = (await resp.aread()).decode("utf-8", errors="replace").strip()
                            err_msg = f"Cloud chat stream returned HTTP {resp.status_code}"
                            if err_body:
                                try:
                                    detail = json.loads(err_body).get("detail")
                                    if detail:
                                        err_msg = str(detail)
                                except Exception:
                                    err_msg = f"{err_msg}: {err_body[:200]}"
                            yield f"event: error\ndata: {json.dumps({'message': err_msg})}\n\n".encode("utf-8")
                            return
                        async for line in resp.aiter_lines():
                            if not line:
                                yield b"\n"
                                continue
                            if line.startswith("event: "):
                                current_event = line[7:].strip()
                                yield f"event: {current_event}\n".encode("utf-8")
                            elif line.startswith("data: "):
                                data_str = line[6:].strip()
                                try:
                                    obj = json.loads(data_str)
                                    if current_event == "done" or (isinstance(obj, dict) and obj.get("answer") is not None and current_event != "chunk"):
                                        metadata = dict(obj)
                                        store.append_chat_exchange(
                                            body.query,
                                            metadata.get("answer") or "",
                                            metadata.get("citations") or [],
                                            options=metadata.get("options", []),
                                        )
                                        session = store.current_chat_session()
                                        if session is not None:
                                            metadata["session"] = session.model_dump(mode="json")
                                            obj = metadata
                                        data_str = json.dumps(obj, separators=(",", ":"))
                                except Exception as parse_exc:
                                    logger.warning("Kiosk text stream parse warning: %s", parse_exc)
                                yield f"data: {data_str}\n\n".encode("utf-8")
                            else:
                                yield f"{line}\n".encode("utf-8")
            except Exception as exc:
                logger.warning("Kiosk chat text stream proxy error: %s", exc)
                err_payload = {"message": str(exc)}
                yield f"event: error\ndata: {json.dumps(err_payload)}\n\n".encode("utf-8")

        return StreamingResponse(
            stream_generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.post("/chat/greeting/audio", response_model=ChatGreetingAudioResponse)
    def chat_greeting_audio() -> ChatGreetingAudioResponse:
        token = store.current_token()
        try:
            response = chatbot_client().greeting_audio(jwt_token=token.access_token if token else None)
        except ChatbotClientError as exc:
            status_code = exc.status_code or status.HTTP_502_BAD_GATEWAY
            raise HTTPException(status_code=status_code, detail=str(exc)) from exc
        session = store.current_chat_session()
        if session is None:
            session = store.recoverable_chat_session_view()
        if session is None:
            session = store.start_chat_session(None)
        return ChatGreetingAudioResponse(
            session=session,
            text=str(response.get("text_response") or "Hi, how may I help you today?"),
            audio_response=response.get("audio_response"),
            sample_rate=int(response.get("sample_rate") or 24000),
        )

    @router.post("/chat/audio", response_model=ChatAudioResponse)
    async def send_chat_audio(audio: UploadFile = File(...)) -> ChatAudioResponse:
        if audio.content_type and not audio.content_type.startswith("audio/"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Expected an audio file, got {audio.content_type}.",
            )

        token = store.current_token()
        audio_bytes = await audio.read()
        if not audio_bytes:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Uploaded audio file is empty.",
            )

        t0 = time.monotonic()
        edge_timing.log_send("REST_PROXY_AUDIO_SEND", audio_bytes=len(audio_bytes))
        try:
            response = chatbot_client().audio_chat(
                audio_bytes=audio_bytes,
                mime_type=audio.content_type or "audio/webm",
                jwt_token=token.access_token if token else None,
                device_id=runtime_config().sync_device_id,
                session_id=token.session_id if token else None,
            )
            round_trip_ms = (time.monotonic() - t0) * 1000.0
            edge_timing.log_receive(
                "REST_PROXY_AUDIO_RECEIVE",
                duration_ms=round_trip_ms,
                status=response.get("status"),
                response_time_ms=response.get("response_time_ms"),
            )
        except ChatbotClientError as exc:
            round_trip_ms = (time.monotonic() - t0) * 1000.0
            edge_timing.log_receive("REST_PROXY_AUDIO_ERROR", duration_ms=round_trip_ms, error=str(exc))
            status_code = exc.status_code or status.HTTP_502_BAD_GATEWAY
            raise HTTPException(status_code=status_code, detail=str(exc)) from exc

        transcribed_input = str(response.get("transcribed_input") or "").strip()
        answer = str(response.get("text_response") or response.get("error_message") or "")
        citations = response.get("sources", [])
        options = response.get("options", [])
        audio_response = response.get("audio_response")
        logger.info(
            "Kiosk audio chat response forwarding. status=%s answer_len=%d audio_base64_chars=%d",
            response.get("status"),
            len(answer),
            len(str(audio_response or "")),
        )
        session = store.append_chat_exchange(
            transcribed_input or "[Audio input]",
            answer,
            citations,
            options=options,
        )
        return ChatAudioResponse(
            session=session,
            transcribed_input=transcribed_input or None,
            answer=answer,
            audio_response=audio_response,
            citations=citations,
            access_granted=bool(response.get("access_granted")),
            status=str(response.get("status") or "error"),
            status_message=response.get("error_message"),
            response_time_ms=response.get("response_time_ms"),
            query_id=response.get("query_id"),
            response_scope=response.get("response_scope", "DOCUMENT"),
            personal_intent=response.get("personal_intent"),
            navigation_target=response.get("navigation_target"),
            options=options,
        )

    @router.post("/chat/audio/stream")
    async def send_chat_audio_stream(audio: UploadFile = File(...)):
        if audio.content_type and not audio.content_type.startswith("audio/"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Expected an audio file, got {audio.content_type}.",
            )

        token = store.current_token()
        audio_bytes = await audio.read()
        if not audio_bytes:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Uploaded audio file is empty.",
            )

        headers = {"Accept": "application/x-ndjson"}
        if token:
            headers["Authorization"] = f"Bearer {token.access_token}"

        files = {"audio": (audio.filename or "recording.webm", audio_bytes, audio.content_type or "audio/webm")}
        data = {"device_id": runtime_config().sync_device_id}
        if token and token.session_id is not None:
            data["session_id"] = str(token.session_id)

        async def stream_generator():
            cloud_url = f"{runtime_config().sync_cloud_url.rstrip('/')}/api/chatbot/chat/audio/stream"
            import httpx
            import json
            import time
            try:
                async with httpx.AsyncClient() as client:
                    async with client.stream(
                        "POST", cloud_url, data=data, headers=headers, files=files, timeout=httpx.Timeout(90.0, connect=5.0)
                    ) as resp:
                        if resp.status_code >= 400:
                            err_body = (await resp.aread()).decode("utf-8", errors="replace").strip()
                            err_msg = f"Cloud audio stream returned HTTP {resp.status_code}"
                            if err_body:
                                try:
                                    detail = json.loads(err_body).get("detail")
                                    if detail:
                                        err_msg = str(detail)
                                except Exception:
                                    err_msg = f"{err_msg}: {err_body[:200]}"
                            yield json.dumps({"event": "error", "data": {"message": err_msg}}).encode("utf-8") + b"\n"
                            return
                        async for line in resp.aiter_lines():
                            if line:
                                logger.info("STREAM_DEBUG [%.3f]: Kiosk streaming proxy received line of length %d", time.time(), len(line))
                                try:
                                    obj = json.loads(line)
                                    if obj.get("event") == "done":
                                        metadata = dict(obj.get("data") or {})
                                        store.append_chat_exchange(
                                            metadata.get("transcribed_input") or "[Audio input]",
                                            metadata.get("text_response") or "",
                                            metadata.get("sources") or [],
                                            options=metadata.get("options", []),
                                        )
                                        session = store.current_chat_session()
                                        if session is not None:
                                            metadata["session"] = session.model_dump(mode="json")
                                            obj["data"] = metadata
                                        line = json.dumps(obj, separators=(",", ":"))
                                except Exception as json_exc:
                                    logger.warning("Kiosk stream proxy json parse error: %s", json_exc)
                                yield line.encode("utf-8") + b"\n"
            except Exception as exc:
                logger.warning("Kiosk audio stream proxy error: %s", exc)
                yield json.dumps({"event": "error", "data": {"message": str(exc)}}).encode("utf-8") + b"\n"

        return StreamingResponse(
            stream_generator(),
            media_type="application/x-ndjson",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @router.post("/chat/lock", response_model=ChatVerifyResponse)
    def lock_chat() -> ChatVerifyResponse:
        session = store.lock_chat_session("OWNER_TEMPORARILY_MISSING")
        if session is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No active chatbot session.")
        return ChatVerifyResponse(session=session)

    @router.post("/chat/end")
    def end_chat() -> dict[str, bool]:
        store.end_chat_session()
        try:
            access_pipeline().notify_chat_ended()
        except Exception:
            pass
        return {"success": True}

    @router.post("/chat/audio/stop")
    def stop_chat_audio() -> dict[str, bool]:
        # Browser playback is controlled by the frontend. The endpoint exists so
        # kiosk orchestration can treat audio interruption as a backend action.
        return {"success": True}

    @router.get("/chat/live-config", response_model=ChatLiveConfigResponse)
    def get_chat_live_config() -> ChatLiveConfigResponse:
        try:
            token = store.current_token()
        except HTTPException:
            token = None

        cfg = runtime_config()
        cloud_url = cfg.sync_cloud_url.rstrip("/")
        ws_scheme = "wss" if cloud_url.startswith("https") else "ws"
        host = cloud_url.split("://")[-1]
        access_token = token.access_token if token else ""
        session_id = str(token.session_id) if token and token.session_id is not None else ""
        ws_url = (
            f"{ws_scheme}://{host}/api/chatbot/live/ws?"
            f"token={access_token}&device_id={cfg.sync_device_id}&session_id={session_id}&binary_audio=1"
        )
        return ChatLiveConfigResponse(
            ws_url=ws_url,
            cloud_url=cloud_url,
            device_id=cfg.sync_device_id,
            access_token=token.access_token if token else None,
            session_id=token.session_id if token else None,
            user_id=token.user_id if token else None,
            roles=list(token.roles) if token else ["VISITOR"],
        )

    return router


async def _decode_upload(file: UploadFile) -> np.ndarray:
    if cv2 is None:
        raise HTTPException(status_code=500, detail="OpenCV is required to decode uploaded images")
    data = await file.read()
    arr = np.frombuffer(data, dtype=np.uint8)
    frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if frame is None:
        raise HTTPException(status_code=400, detail="Uploaded file is not a valid image")
    return frame


def _cloud_status(chatbot_client: Callable[[], ChatbotClient]) -> str:
    try:
        result = chatbot_client().health_check()
    except Exception:
        return "unreachable"
    return str(result.get("status") or "ok")


def _sync_status(provider: Callable[[], str] | None) -> str:
    if provider is None:
        return "unknown"
    try:
        return provider()
    except Exception:
        logger.exception("Could not read kiosk sync status")
        return "unknown"


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _format_datetime(value: dt.datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _copy_embedding(value: np.ndarray | None) -> np.ndarray | None:
    if value is None:
        return None
    return np.asarray(value, dtype=np.float32).copy()


def _first_face_with_embedding(result: dict[str, Any]) -> dict[str, Any] | None:
    faces = result.get("faces")
    if not isinstance(faces, list):
        return None
    for face in faces:
        if isinstance(face, dict) and face.get("embedding") is not None:
            return face
    return None


def _try_issue_registered_token(
    pipeline: Any,
    owner_embedding: np.ndarray,
    config: RuntimeConfig,
    pad_score: float = 0.0,
    pad_model_version: str = "minifasnet-v2",
) -> EdgeAuthToken | None:
    try:
        templates = pipeline.repository.load_templates()
        match = pipeline.matcher.match(
            owner_embedding,
            templates,
            threshold=pipeline.config.recognition_threshold,
            include_inactive=True,
        )
    except Exception as exc:
        logger.warning("Could not match chatbot owner against registered templates: %s", exc)
        return None

    if match:
        logger.info(
            "Chatbot owner recognition result: identity=%s recognition_score=%.4f matched=%s threshold=%.3f",
            match.identity,
            match.similarity,
            match.matched,
            pipeline.config.recognition_threshold,
        )

    if not match.matched or not match.is_active or match.user_id is None:
        return None

    pad_threshold = pipeline.config.pad_threshold
    if isinstance(pad_score, bool) or not isinstance(pad_score, (int, float)) or not math.isfinite(pad_score) or not 0.0 <= pad_score <= 1.0 or pad_score < pad_threshold:
        return None

    token_client = EdgeAuthTokenClient(
        config.sync_cloud_url,
        config.sync_device_id,
        config.sync_device_secret,
        allow_insecure_loopback=config.allow_insecure_loopback,
        pad_threshold=pad_threshold,
    )
    try:
        token = token_client.issue_token(
            match.user_id,
            pad_score=pad_score,
            pad_model_version=pad_model_version,
        )
        logger.info("Chatbot JWT issued for user_id=%s with recognition_score=%.4f pad_score=%.4f", match.user_id, match.similarity, pad_score)
        return token
    except Exception as exc:
        logger.warning("Chatbot token issuance failed for user_id=%s: %s", match.user_id, exc)
        return None


def _detect_owner_presence(
    pipeline: Any,
    frame: np.ndarray,
    owner_embedding: Optional[np.ndarray],
    owner_track_id: Optional[str] = None,
) -> tuple[bool, Optional[int], list[list[int]]]:
    if owner_embedding is None:
        return False, None, []
    verify_presence_func = getattr(pipeline, "verify_owner_presence", None)
    if callable(verify_presence_func):
        try:
            return verify_presence_func(frame, owner_track_id=owner_track_id, owner_embedding=owner_embedding)
        except Exception:
            logger.exception("pipeline.verify_owner_presence failed, falling back to describe_faces")

    result = pipeline.describe_faces(frame, include_embeddings=True)
    threshold = float(getattr(pipeline.config, "recognition_threshold", 0.55))
    owner_present = False
    matched_track_id = None
    for face in result.get("faces", []):
        if not isinstance(face, dict) or face.get("embedding") is None:
            continue
        similarity = pipeline.matcher.cosine_similarity(owner_embedding, face["embedding"])
        logger.info("Owner presence check: recognition_score=%.4f threshold=%.3f matched=%s", similarity, threshold, similarity >= threshold)
        if similarity >= threshold:
            owner_present = True
            matched_track_id = face.get("track_id")
            break
    return owner_present, matched_track_id, _result_bboxes(result)


def _optional_int(value: Any) -> int | None:
    try:
        return None if value is None else int(value)
    except (TypeError, ValueError):
        return None


def _optional_float(value: Any) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _coerce_bbox(value: Any) -> list[int] | None:
    if not isinstance(value, list) or len(value) < 4:
        return None
    try:
        return [int(value[0]), int(value[1]), int(value[2]), int(value[3])]
    except (TypeError, ValueError):
        return None


def _coerce_bboxes(value: Any, fallback: list[int] | None = None) -> list[list[int]]:
    boxes: list[list[int]] = []
    if isinstance(value, list):
        for item in value:
            box = _coerce_bbox(item)
            if box is not None:
                boxes.append(box)
    if not boxes and fallback is not None:
        boxes.append(fallback)
    return boxes


def _result_bboxes(result: dict[str, Any]) -> list[list[int]]:
    return _coerce_bboxes(result.get("bboxes"), _coerce_bbox(result.get("bbox")))
