"""Shared environment variable parsing helpers."""

from __future__ import annotations

import os


def bool_env(name: str, default: bool) -> bool:
    """Parse a boolean environment variable with standard truthy tokens."""
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}
