"""Identity association, persistent track binding, and continuous face re-verification."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Dict, Optional, Set

logger = logging.getLogger(__name__)


@dataclass
class TrackIdentity:
    """Identity record associated with an active ByteTrack track ID."""

    track_id: int
    identity: str = "unknown"
    user_id: Optional[str] = None
    similarity: float = 0.0
    peak_similarity: float = 0.0
    current_similarity: float = 0.0
    matched_template: Optional[str] = None
    status: str = "unknown"  # "unknown" or "recognized"
    first_recognized_frame: Optional[int] = None
    last_seen_frame: int = 0
    last_checked_frame: int = 0
    last_checked_time: float = 0.0
    check_count: int = 0
    event_logged: bool = False
    logged_log_id: Optional[int] = None
    logged_similarity: float = 0.0
    pending_switch_user_id: Optional[str] = None
    pending_switch_count: int = 0
    last_update_action: str = "none"  # "none" | "initial" | "refined" | "switched" | "kept"

    @property
    def is_recognized(self) -> bool:
        return self.status == "recognized" and self.user_id is not None

    def bind_match(
        self,
        user_id: str,
        identity: str,
        similarity: float,
        matched_template: Optional[str] = None,
        frame_id: int = 0,
        now_mono: Optional[float] = None,
    ) -> None:
        """Bind recognized user identity to this track."""
        sim = float(similarity)
        ts = time.monotonic() if now_mono is None else float(now_mono)
        self.user_id = str(user_id)
        self.identity = str(identity)
        self.similarity = sim
        self.peak_similarity = sim
        self.current_similarity = sim
        self.matched_template = matched_template
        self.status = "recognized"
        if self.first_recognized_frame is None:
            self.first_recognized_frame = frame_id
        self.last_seen_frame = frame_id
        self.last_checked_frame = frame_id
        self.last_checked_time = ts
        self.check_count = max(1, self.check_count + 1)
        self.pending_switch_user_id = None
        self.pending_switch_count = 0
        self.last_update_action = "initial"
        logger.info(
            "Bound track ID %s to persistent identity '%s' (user_id=%s, similarity=%.4f)",
            self.track_id,
            self.identity,
            self.user_id,
            self.similarity,
        )


class IdentityManager:
    """Manages track-to-identity bindings with optional continuous face re-verification."""

    def __init__(
        self,
        *,
        recheck_enabled: bool = False,
        recheck_interval_frames: int = 15,
        recheck_interval_seconds: float = 1.0,
        recheck_confidence_mode: str = "peak",
        recheck_allow_identity_switch: bool = True,
        recheck_switch_margin: float = 0.05,
        recheck_switch_confirmations: int = 2,
        recheck_stop_above_similarity: float = 0.98,
    ) -> None:
        self._identities: Dict[int, TrackIdentity] = {}
        self.recheck_enabled = bool(recheck_enabled)
        self.recheck_interval_frames = max(0, int(recheck_interval_frames))
        self.recheck_interval_seconds = max(0.0, float(recheck_interval_seconds))
        self.recheck_confidence_mode = (recheck_confidence_mode or "peak").strip().lower()
        self.recheck_allow_identity_switch = bool(recheck_allow_identity_switch)
        self.recheck_switch_margin = max(0.0, float(recheck_switch_margin))
        self.recheck_switch_confirmations = max(1, int(recheck_switch_confirmations))
        self.recheck_stop_above_similarity = float(recheck_stop_above_similarity)

    def get_identity(self, track_id: int) -> TrackIdentity:
        """Fetch or create identity record for a given track ID."""
        if track_id not in self._identities:
            self._identities[track_id] = TrackIdentity(track_id=track_id)
        return self._identities[track_id]

    def record_recheck_attempt(
        self,
        track_id: int,
        *,
        frame_id: int = 0,
        now_mono: Optional[float] = None,
    ) -> None:
        """Record that a re-verification attempt ran so occluded tracks wait for the next interval."""
        record = self._identities.get(track_id)
        if record is None:
            return
        record.last_checked_frame = frame_id
        record.last_checked_time = time.monotonic() if now_mono is None else float(now_mono)

    def associate_identity(
        self,
        track_id: int,
        user_id: str,
        identity: str,
        similarity: float,
        matched_template: Optional[str] = None,
        frame_id: int = 0,
        now_mono: Optional[float] = None,
    ) -> TrackIdentity:
        """Associate or refine recognized identity for a track ID."""
        record = self.get_identity(track_id)
        sim = float(similarity)
        ts = time.monotonic() if now_mono is None else float(now_mono)
        uid_str = str(user_id)

        if not record.is_recognized:
            record.bind_match(
                user_id=uid_str,
                identity=identity,
                similarity=sim,
                matched_template=matched_template,
                frame_id=frame_id,
                now_mono=ts,
            )
            return record

        # Re-verification of an already-recognized track
        record.last_seen_frame = frame_id
        record.last_checked_frame = frame_id
        record.last_checked_time = ts

        if record.user_id == uid_str:
            old_peak = record.peak_similarity
            record.check_count += 1
            record.current_similarity = sim
            if sim > record.peak_similarity:
                record.peak_similarity = sim
            if sim >= old_peak and matched_template:
                record.matched_template = matched_template

            if self.recheck_confidence_mode == "live":
                record.similarity = sim
            elif self.recheck_confidence_mode == "ema":
                record.similarity = round(0.6 * record.similarity + 0.4 * sim, 4)
            else:
                # Default "peak": confidence moves upward as clearer frames arrive
                record.similarity = record.peak_similarity

            record.pending_switch_user_id = None
            record.pending_switch_count = 0
            record.last_update_action = "refined"
            if record.peak_similarity > old_peak + 1e-4:
                logger.info(
                    "Refined track ID %s identity '%s' (user_id=%s): peak similarity %.4f -> %.4f (checks=%s)",
                    track_id,
                    record.identity,
                    record.user_id,
                    old_peak,
                    record.peak_similarity,
                    record.check_count,
                )
            return record

        # Different user matched on re-check
        if not self.recheck_allow_identity_switch:
            record.last_update_action = "kept"
            return record

        if record.pending_switch_user_id == uid_str:
            record.pending_switch_count += 1
        else:
            record.pending_switch_user_id = uid_str
            record.pending_switch_count = 1

        beats_margin = sim >= (record.peak_similarity + self.recheck_switch_margin)
        confirmed = record.pending_switch_count >= self.recheck_switch_confirmations
        if beats_margin or confirmed:
            prev_uid = record.user_id
            prev_sim = record.peak_similarity
            record.user_id = uid_str
            record.identity = str(identity)
            record.similarity = sim
            record.peak_similarity = sim
            record.current_similarity = sim
            record.matched_template = matched_template
            record.check_count += 1
            record.event_logged = False
            record.logged_log_id = None
            record.logged_similarity = 0.0
            record.pending_switch_user_id = None
            record.pending_switch_count = 0
            record.last_update_action = "switched"
            logger.warning(
                "Corrected track ID %s identity: user %s (%.4f) -> user %s ('%s', %.4f)",
                track_id,
                prev_uid,
                prev_sim,
                record.user_id,
                record.identity,
                sim,
            )
        else:
            record.last_update_action = "kept"
        return record

    def should_recognize(
        self,
        track_id: int,
        *,
        frame_id: Optional[int] = None,
        now_mono: Optional[float] = None,
    ) -> bool:
        """Return True if face recognition should run for this track on the current frame."""
        record = self._identities.get(track_id)
        if record is None or not record.is_recognized:
            return True
        if not self.recheck_enabled:
            return False
        if self.recheck_stop_above_similarity < 1.0 and record.peak_similarity >= self.recheck_stop_above_similarity:
            return False

        # If caller explicitly sets both intervals to 0, recheck every frame
        if self.recheck_interval_frames == 0 and self.recheck_interval_seconds <= 0.0:
            return True

        if frame_id is not None and self.recheck_interval_frames > 0:
            if (frame_id - record.last_checked_frame) >= self.recheck_interval_frames:
                return True
        if now_mono is not None and self.recheck_interval_seconds > 0.0:
            if (float(now_mono) - record.last_checked_time) >= self.recheck_interval_seconds:
                return True
        return False

    def update_active_tracks(self, active_track_ids: Set[int], frame_id: int = 0) -> None:
        """Handle track loss and track expiration. Remove identities for expired tracks."""
        existing_ids = set(self._identities.keys())
        expired_ids = existing_ids - active_track_ids

        for expired_id in expired_ids:
            record = self._identities.pop(expired_id)
            logger.info(
                "Track ID %s expired. Removed persistent identity binding for user %s (%s).",
                expired_id,
                record.user_id,
                record.identity,
            )

        for track_id in active_track_ids:
            if track_id in self._identities:
                self._identities[track_id].last_seen_frame = frame_id

    def reset(self) -> None:
        """Clear all track identity bindings."""
        self._identities.clear()
