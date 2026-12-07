"""Cloud synchronization engine for the access-control edge pipelines."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import datetime
import json
import logging
import sqlite3
import threading
import time
from array import array
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from pydantic import BaseModel

from ...setup_sqlite import backfill_missing_sync_keys, connect_edge_sqlite, initialize_sqlite_database, migrate_legacy_schema, table_columns
from ..access_policy import clear_policy_freshness, configured_max_policy_age_seconds, record_policy_freshness
from ..utils.sync_key import generate_sync_key
from ..device_signing import signed_headers, validate_cloud_url


from shared.edge_common.sqlite_connection import EdgeSQLiteConnectionPool

logger = logging.getLogger(__name__)
DEFAULT_EMBEDDING_MODEL = "openvc_sface"



__all__ = [name for name in list(globals()) if not name.startswith("__")]
