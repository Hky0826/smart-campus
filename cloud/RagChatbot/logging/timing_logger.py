"""
Cloud Timing Logger for RAG Chatbot.

Synchronized logging for end-to-end latency and transit timing:
  [CLOUD <- EDGE] : Requests or audio streams received from the Access Control kiosk
  [CLOUD INTERNAL] : Server-side processing milestones (ASR, RAG query, LLM response)
  [CLOUD -> EDGE] : Events, audio chunks, and responses sent back to the kiosk

Writes to cloud/logs/chatbot_timing.log with auto-flush.
"""

from __future__ import annotations

import datetime
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("RagChatbot.timing")

_LOG_LOCK = threading.Lock()
_LOG_FILE_PATH: Optional[Path] = None


def get_timing_log_file_path() -> Path:
    """Resolve and ensure the cloud timing log file path."""
    global _LOG_FILE_PATH
    if _LOG_FILE_PATH is None:
        base_dir = Path(__file__).resolve().parents[2]  # cloud/ directory
        log_dir = base_dir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        _LOG_FILE_PATH = log_dir / "chatbot_timing.log"
    return _LOG_FILE_PATH


from shared.edge_common.timing_logger import (
    calc_transit_delay_ms,
    now_formatted,
    now_iso,
    parse_iso,
)


class CloudTimingLogger:
    """Logger dedicated to tracking chatbot network and pipeline latencies."""

    now_iso = staticmethod(now_iso)
    now_formatted = staticmethod(now_formatted)
    calc_transit_delay_ms = staticmethod(calc_transit_delay_ms)
    parse_iso = staticmethod(parse_iso)

    @staticmethod
    def log_event(
        direction: str,
        stage: str,
        turn_id: Optional[str] = None,
        *,
        client_sent_at: Optional[str] = None,
        transit_delay_ms: Optional[float] = None,
        duration_ms: Optional[float] = None,
        **details: Any,
    ) -> str:
        """
        Record a timing entry.
        Returns the server timestamp (ISO string) generated for this event.
        """
        server_ts = now_iso()
        human_time = now_formatted()

        if client_sent_at and transit_delay_ms is None:
            transit_delay_ms = calc_transit_delay_ms(client_sent_at)

        parts = [f"[{human_time}]", f"[{direction}]", f"[{stage}]"]
        if turn_id:
            parts.append(f"turn_id={turn_id}")
        if client_sent_at:
            parts.append(f"client_sent_at={client_sent_at}")
        if transit_delay_ms is not None:
            parts.append(f"transit_delay_ms={transit_delay_ms:.1f}")
        if duration_ms is not None:
            parts.append(f"duration_ms={duration_ms:.1f}")

        for k, v in details.items():
            if v is not None:
                if isinstance(v, float):
                    parts.append(f"{k}={v:.2f}")
                else:
                    parts.append(f"{k}={v}")

        log_line = " ".join(parts)

        # 1. Output to Python logging
        logger.info(log_line)

        # 2. Append directly to log file with flush
        try:
            log_path = get_timing_log_file_path()
            with _LOG_LOCK:
                with open(log_path, "a", encoding="utf-8") as f:
                    f.write(log_line + "\n")
                    f.flush()
        except Exception as exc:
            logger.error("Failed to write to chatbot_timing.log: %s", exc)

        return server_ts

    @classmethod
    def log_receive(
        cls,
        stage: str,
        turn_id: Optional[str] = None,
        client_sent_at: Optional[str] = None,
        **details: Any,
    ) -> str:
        """Helper for [CLOUD <- EDGE] events."""
        return cls.log_event(
            "CLOUD <- EDGE",
            stage,
            turn_id=turn_id,
            client_sent_at=client_sent_at,
            **details,
        )

    @classmethod
    def log_internal(
        cls,
        stage: str,
        turn_id: Optional[str] = None,
        duration_ms: Optional[float] = None,
        **details: Any,
    ) -> str:
        """Helper for [CLOUD INTERNAL] events."""
        return cls.log_event(
            "CLOUD INTERNAL",
            stage,
            turn_id=turn_id,
            duration_ms=duration_ms,
            **details,
        )

    @classmethod
    def log_send(
        cls,
        stage: str,
        turn_id: Optional[str] = None,
        duration_ms: Optional[float] = None,
        **details: Any,
    ) -> str:
        """Helper for [CLOUD -> EDGE] events."""
        return cls.log_event(
            "CLOUD -> EDGE",
            stage,
            turn_id=turn_id,
            duration_ms=duration_ms,
            **details,
        )


cloud_timing = CloudTimingLogger
