"""Standardized UTC and campus-timezone helpers for the Smart Campus backend."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException, status

from app.core.config import settings


def utc_now() -> datetime:
    """Return a timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def utc_now_naive() -> datetime:
    """Return a naive UTC datetime matching MySQL/SQLite DateTime columns without deprecation warnings."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def get_campus_tz(tz_name: Optional[str] = None) -> timezone | ZoneInfo:
    """Resolve the configured campus IANA timezone, falling back to fixed UTC+8 if tzdata is missing."""
    name = (tz_name or settings.CAMPUS_TIMEZONE or "Asia/Kuala_Lumpur").strip()
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        if name == "Asia/Kuala_Lumpur":
            return timezone(timedelta(hours=8), name="Asia/Kuala_Lumpur")
        return timezone.utc


def parse_campus_date_range(
    date_from: Optional[str],
    date_to: Optional[str],
    *,
    tz_name: Optional[str] = None,
) -> tuple[Optional[datetime], Optional[datetime]]:
    """Parse ISO-8601 date/datetime filter bounds into naive UTC datetimes.

    Date-only strings (``YYYY-MM-DD``) are interpreted in the configured campus
    timezone (start of day for ``date_from``, end of day exclusive/inclusive
    bound for ``date_to``). Invalid ISO strings raise HTTP 400 instead of being
    silently ignored.
    """
    campus_tz = get_campus_tz(tz_name)
    parsed_from: Optional[datetime] = None
    parsed_to: Optional[datetime] = None

    if date_from:
        raw_from = date_from.strip()
        try:
            dt_from = datetime.fromisoformat(raw_from.replace("Z", "+00:00"))
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid date_from parameter '{date_from}'; expected ISO-8601 date or datetime.",
            ) from exc
        if len(raw_from) <= 10 and dt_from.tzinfo is None:
            dt_from = dt_from.replace(tzinfo=campus_tz).astimezone(timezone.utc).replace(tzinfo=None)
        elif dt_from.tzinfo is not None:
            dt_from = dt_from.astimezone(timezone.utc).replace(tzinfo=None)
        parsed_from = dt_from

    if date_to:
        raw_to = date_to.strip()
        try:
            dt_to = datetime.fromisoformat(raw_to.replace("Z", "+00:00"))
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid date_to parameter '{date_to}'; expected ISO-8601 date or datetime.",
            ) from exc
        if len(raw_to) <= 10 and dt_to.tzinfo is None:
            dt_to = (dt_to + timedelta(days=1)).replace(tzinfo=campus_tz).astimezone(timezone.utc).replace(tzinfo=None)
        elif dt_to.tzinfo is not None:
            dt_to = dt_to.astimezone(timezone.utc).replace(tzinfo=None)
        parsed_to = dt_to

    return parsed_from, parsed_to
