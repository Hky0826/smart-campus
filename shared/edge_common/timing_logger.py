"""Shared ISO-8601 transit timing helpers for edge and cloud chatbot loggers."""

from __future__ import annotations

import datetime
import logging
import threading
from pathlib import Path
from typing import Any, Optional


def now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format with millisecond precision."""
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds")


def now_formatted() -> str:
    """Return current local timestamp formatted for human-readable timing logs."""
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def parse_iso(iso_str: str) -> Optional[datetime.datetime]:
    """Parse an ISO-8601 timestamp string into a timezone-aware UTC datetime."""
    if not iso_str:
        return None
    try:
        dt = datetime.datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt
    except Exception:
        return None


def calc_transit_delay_ms(sent_at_iso: Optional[str]) -> Optional[float]:
    """Calculate elapsed milliseconds between a remote ISO timestamp and now."""
    if not sent_at_iso:
        return None
    sent_dt = parse_iso(sent_at_iso)
    if sent_dt is None:
        return None
    now_dt = datetime.datetime.now(datetime.timezone.utc)
    return (now_dt - sent_dt).total_seconds() * 1000.0


def append_timing_line(log_path: Path, lock: threading.Lock, line: str, log: logging.Logger) -> None:
    """Thread-safely append a single timing line to ``log_path`` with auto-flush."""
    try:
        with lock:
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
                f.flush()
    except Exception as exc:
        log.debug("Could not write to timing log %s: %s", log_path, exc)
