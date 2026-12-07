"""Authoritative facade for cloud-to-edge synchronization and push helpers.

Replaces duplicated `sys.path.insert` + silent `except Exception: push_sync_to_all_edges = None`
blocks across FastAPI routers. Any import or runtime failure is logged explicitly at ERROR level.
"""

from __future__ import annotations

import logging
from typing import Any, List, Optional

from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

_sync_module: Any = None
_import_error: Optional[Exception] = None

try:
    from sync.cloud_to_edge import cloud_sync_service as _sync_module
except Exception as exc:  # pragma: no cover - surfaced explicitly in logs
    _import_error = exc
    logger.error(
        "Failed to import sync.cloud_to_edge.cloud_sync_service; edge push dispatch is unavailable: %s",
        exc,
        exc_info=True,
    )


def is_edge_sync_available() -> bool:
    return _sync_module is not None


def _require_helper(name: str) -> Any:
    if _sync_module is None:
        logger.error("Edge sync helper '%s' invoked while sync module is unavailable (%s)", name, _import_error)
        return None
    fn = getattr(_sync_module, name, None)
    if fn is None:
        logger.error("Edge sync helper '%s' not found on sync.cloud_to_edge.cloud_sync_service", name)
    return fn


def push_sync_to_all_edges(db: Optional[Session] = None) -> None:
    fn = _require_helper("push_sync_to_all_edges")
    if fn is not None:
        fn(db)


def push_deactivation_to_edges(device_ids: List[str], user_id: int) -> None:
    fn = _require_helper("push_deactivation_to_edges")
    if fn is not None:
        fn(device_ids, user_id)


def is_device_ws_connected(device_id: str) -> bool:
    fn = _require_helper("is_device_ws_connected")
    return bool(fn(device_id)) if fn is not None else False


def push_rotate_secret_to_edge(*args: Any, **kwargs: Any) -> Any:
    fn = _require_helper("push_rotate_secret_to_edge")
    return fn(*args, **kwargs) if fn is not None else False


def push_access_config_to_edge(*args: Any, **kwargs: Any) -> Any:
    fn = _require_helper("push_access_config_to_edge")
    return fn(*args, **kwargs) if fn is not None else False


def push_remote_unlock_to_edge(*args: Any, **kwargs: Any) -> Any:
    fn = _require_helper("push_remote_unlock_to_edge")
    return fn(*args, **kwargs) if fn is not None else False


def push_door_mode_to_edge(*args: Any, **kwargs: Any) -> Any:
    fn = _require_helper("push_door_mode_to_edge")
    return fn(*args, **kwargs) if fn is not None else False


def push_device_command_to_edge(*args: Any, **kwargs: Any) -> Any:
    fn = _require_helper("push_device_command_to_edge")
    return fn(*args, **kwargs) if fn is not None else False


def push_hub_cameras_update(*args: Any, **kwargs: Any) -> Any:
    fn = _require_helper("push_hub_cameras_update")
    return fn(*args, **kwargs) if fn is not None else False
