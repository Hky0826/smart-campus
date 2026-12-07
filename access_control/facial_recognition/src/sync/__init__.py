"""Cloud synchronization package for the access-control edge pipelines.

Re-exports all public classes and helpers from modular submodules for full
backwards compatibility with existing callers and tests.
"""

import requests

from .common import DEFAULT_EMBEDDING_MODEL, logger, signed_headers
from .downstream import DeactivatePayload, DownstreamSyncWorker, create_edge_app
from .edge_db import SQLiteEdgeDB
from .engine import SyncEngine, _find_available_sync_port
from .upstream import UpstreamSyncClient
from .ws_client import EdgeWebSocketClient

__all__ = [
    "DEFAULT_EMBEDDING_MODEL",
    "DeactivatePayload",
    "DownstreamSyncWorker",
    "EdgeWebSocketClient",
    "SQLiteEdgeDB",
    "SyncEngine",
    "UpstreamSyncClient",
    "_find_available_sync_port",
    "create_edge_app",
    "logger",
    "requests",
    "signed_headers",
]
