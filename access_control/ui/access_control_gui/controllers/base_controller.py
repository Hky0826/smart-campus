"""Shared QThread worker cleanup helpers for Qt kiosk controllers."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QThread


def cleanup_qthread_worker(worker: Optional[QThread], *, wait_ms: int = 1000) -> None:
    """Safely stop and schedule Qt deletion for a finished or interrupted QThread worker."""
    if worker is None:
        return
    try:
        if worker.isRunning():
            worker.quit()
            worker.wait(wait_ms)
    except RuntimeError:
        return
    try:
        worker.deleteLater()
    except RuntimeError:
        pass
