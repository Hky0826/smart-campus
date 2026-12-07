"""DownstreamSyncWorker, DeactivatePayload, and edge FastAPI sync receiver."""

from __future__ import annotations

from .common import *  # noqa: F401,F403
from .edge_db import SQLiteEdgeDB

class DeactivatePayload(BaseModel):
    user_id: int
    is_active: int


def create_edge_app(
    db: SQLiteEdgeDB,
    downstream_worker: Optional["DownstreamSyncWorker"] = None,
    installation_credential: str | None = None,
    device_id: str = "",
    device_secret: str = "",
) -> FastAPI:
    app = FastAPI(title="Edge Device Receiver Daemon")

    if installation_credential or device_secret:
        class _InstallationMiddleware(BaseHTTPMiddleware):
            async def dispatch(self, request: Request, call_next):
                if request.url.path == "/health":
                    return await call_next(request)

                if device_secret:
                    supplied_device_id = request.headers.get("X-Device-ID", "")
                    timestamp = request.headers.get("X-Device-Timestamp", "")
                    nonce = request.headers.get("X-Device-Nonce", "")
                    signature = request.headers.get("X-Device-Signature", "")
                    try:
                        timestamp_value = int(timestamp)
                    except (TypeError, ValueError):
                        return JSONResponse({"detail": "Invalid device timestamp"}, status_code=401)
                    if (
                        supplied_device_id != device_id
                        or not nonce
                        or len(nonce) < 16
                        or len(nonce) > 128
                        or abs(time.time() - timestamp_value) > 300
                    ):
                        return JSONResponse({"detail": "Invalid signed edge request"}, status_code=401)
                    body = await request.body()
                    canonical = "\n".join(
                        (
                            request.method.upper(),
                            request.url.path,
                            request.url.query,
                            timestamp,
                            nonce,
                            hashlib.sha256(body).hexdigest(),
                        )
                    ).encode()
                    expected = base64.urlsafe_b64encode(
                        hmac.new(device_secret.encode(), canonical, hashlib.sha256).digest()
                    ).decode().rstrip("=")
                    if not signature or not hmac.compare_digest(expected, signature):
                        return JSONResponse({"detail": "Invalid device signature"}, status_code=401)
                    if not db.consume_control_nonce(nonce, timestamp_value + 300):
                        return JSONResponse({"detail": "Replayed device request"}, status_code=401)
                elif request.headers.get("X-Installation-Credential") != installation_credential:
                    return JSONResponse({"detail": "Installation authentication required"}, status_code=401)
                return await call_next(request)
        app.add_middleware(_InstallationMiddleware)

    @app.post("/api/edge/deactivate")
    def handle_deactivation(payload: DeactivatePayload) -> Dict[str, str]:
        if payload.is_active != 0:
            raise HTTPException(status_code=400, detail="Invalid sync command payload")

        success = db.deactivate_user_instantly(payload.user_id)
        if success:
            return {"status": "success", "message": f"User {payload.user_id} deactivated locally"}
        return {"status": "not_found", "message": f"User {payload.user_id} not cached locally"}

    @app.post("/api/edge/trigger-sync")
    def handle_trigger_sync() -> Dict[str, str]:
        if downstream_worker is None:
            logger.warning("Trigger-sync received but no downstream worker is wired")
            return {"status": "skipped", "message": "No downstream worker available"}

        thread = threading.Thread(target=downstream_worker.perform_sync, daemon=True)
        thread.start()
        return {"status": "triggered", "message": "Immediate delta sync initiated"}

    return app


class DownstreamSyncWorker:
    """Polls cloud database deltas into the local SQLite cache."""

    def __init__(
        self,
        db: SQLiteEdgeDB,
        cloud_url: str,
        poll_interval_sec: int = 60,
        device_id: str = "",
        device_secret: str = "",
        allow_insecure_loopback: bool = False,
        ws_poll_interval_sec: int = 120,
    ) -> None:
        self.db = db
        self.cloud_url = cloud_url.rstrip("/")
        validate_cloud_url(cloud_url, allow_insecure_loopback)
        self.device_secret = device_secret or os.getenv("EDGE_SYNC_DEVICE_SECRET", "")
        self.device_id = device_id or os.getenv("EDGE_SYNC_DEVICE_ID", "")
        self.poll_interval = poll_interval_sec
        self.ws_poll_interval = ws_poll_interval_sec
        self.ws_status_fn = None
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=3)

    def _next_poll_interval(self) -> int:
        base = max(1, int(self.poll_interval))
        if callable(self.ws_status_fn) and self.ws_status_fn():
            max_age = configured_max_policy_age_seconds() or 300
            safe_ws_cap = max(30, max_age // 2)
            target = min(max(30, int(self.ws_poll_interval)), safe_ws_cap)
            return max(base, target)
        return base

    def _run_loop(self) -> None:
        try:
            self.perform_startup_cleanup()
        except Exception:
            logger.exception("Error performing startup cleanup")

        while not self._stop_event.is_set():
            try:
                self.perform_sync()
            except Exception:
                logger.exception("Sync error in background downstream loop")
            self._stop_event.wait(self._next_poll_interval())

    def perform_startup_cleanup(self) -> None:
        url = f"{self.cloud_url}/api/sync/downstream/user-ids"
        try:
            logger.info("Syncing cloud database baseline for deleted users at startup")
            response = requests.get(url, headers=signed_headers(self.device_secret, self.device_id, "GET", url), timeout=10.0)
            if response.status_code != 200:
                logger.warning("Startup cleanup skipped, cloud returned HTTP %s", response.status_code)
                return

            cloud_user_ids = {int(user_id) for user_id in response.json()}
            local_user_ids = self.db.get_local_user_ids()
            orphaned_ids = [user_id for user_id in local_user_ids if user_id not in cloud_user_ids]
            if orphaned_ids:
                self.db.delete_users_locally(orphaned_ids)
                logger.info("Startup cleanup deleted %s orphaned users", len(orphaned_ids))
            else:
                logger.info("Startup cleanup found no orphaned local users")
        except Exception:
            logger.exception("Network error during startup user validation")

    def perform_sync(self) -> None:
        # Request access_control module templates from cloud (openvc_sface embeddings)
        params: Dict[str, str] = {"module": "access_control"}
        last_sync = self.db.get_last_sync_timestamp()
        policy_meta = self.db.get_policy_metadata()
        local_policy_version = policy_meta.get("policy_version")
        if last_sync:
            params["last_synced_at"] = last_sync
            if local_policy_version:
                params["known_policy_version"] = local_policy_version

        url = f"{self.cloud_url}/api/sync/downstream/delta"
        try:
            response = requests.get(url, params=params, headers=signed_headers(self.device_secret, self.device_id, "GET", url, params=params), timeout=10.0)
            if response.status_code != 200:
                logger.error("Cloud returned downstream sync HTTP %s", response.status_code)
                return

            data = response.json()
            users = data.get("users", [])
            deleted_ids = data.get("deleted_user_ids", [])
            incoming_node_id = data.get("node_id")
            incoming_version = data.get("policy_version")
            incoming_synced_at = data.get("policy_synced_at") or data.get("timestamp")
            timestamp = data.get("timestamp")
            policy_unchanged = bool(data.get("policy_unchanged"))

            db_modified = False
            if users:
                self.db.save_users_delta(users)
                db_modified = True

            metadata_matches = (
                incoming_version is not None
                and incoming_version == local_policy_version
                and (
                    (incoming_node_id is None and policy_meta.get("cloud_node_id") is None)
                    or (incoming_node_id is not None and str(incoming_node_id) == policy_meta.get("cloud_node_id"))
                )
                and (not self.device_id or self.device_id == policy_meta.get("cloud_device_id"))
            )

            wrote_policy_metadata = False
            if policy_unchanged:
                # Cloud omitted unchanged snapshot arrays; only write metadata if node/device binding changed.
                if not metadata_matches:
                    self.db.save_policy_metadata(
                        node_id=incoming_node_id,
                        policy_version=incoming_version,
                        synced_at=incoming_synced_at,
                        device_id=self.device_id,
                    )
                    wrote_policy_metadata = True
                    db_modified = True
            elif not (metadata_matches and not users and not deleted_ids):
                self.db.save_authorization_snapshot(
                    data.get("roles", []),
                    data.get("user_roles", data.get("device_user_roles", [])),
                    rbac=data.get("node_rbac", []),
                    device_rbac=data.get("device_rbac") if "device_rbac" in data else None,
                    node_user_access=data.get("node_user_access") if "node_user_access" in data else None,
                    device_user_access=data.get("device_user_access") if "device_user_access" in data else None,
                )
                self.db.save_policy_metadata(
                    node_id=incoming_node_id,
                    policy_version=incoming_version,
                    synced_at=incoming_synced_at,
                    device_id=self.device_id,
                )
                wrote_policy_metadata = True
                db_modified = True

            if deleted_ids:
                self.db.delete_users_locally(deleted_ids)
                db_modified = True

            if db_modified:
                if timestamp:
                    self.db.update_last_sync_timestamp(timestamp)
                if not wrote_policy_metadata:
                    self.db.record_idle_sync_heartbeat(
                        policy_version=incoming_version,
                        policy_synced_at=incoming_synced_at,
                        node_id=incoming_node_id,
                        device_id=self.device_id,
                    )
            else:
                # Zero-write idle poll: advance sync cursor and policy freshness lease in RAM only.
                self.db.record_idle_sync_heartbeat(
                    timestamp=timestamp,
                    policy_version=incoming_version,
                    policy_synced_at=incoming_synced_at,
                    node_id=incoming_node_id,
                    device_id=self.device_id,
                )

            remote_access_cfg = data.get("access_config")
            if isinstance(remote_access_cfg, dict) and remote_access_cfg:
                from ..config import sync_access_config_overrides
                applied, changed = sync_access_config_overrides(remote_access_cfg)
                door_mode = remote_access_cfg.get("door_mode")
                if door_mode:
                    try:
                        from ..hardware.door_controller import get_door_controller
                        ctrl = get_door_controller()
                        if ctrl.mode.value != str(door_mode).strip().upper():
                            ctrl.set_mode(str(door_mode), reason="cloud_sync_reconcile")
                    except Exception:
                        logger.debug("Failed to reconcile door_mode from delta sync", exc_info=True)
                cb = getattr(self, "on_config_update", None)
                if callable(cb) and changed:
                    cb(applied)
        except requests.exceptions.RequestException as exc:
            logger.warning("Downstream cloud sync offline (%s: %s). Operating in local offline mode.", url, type(exc).__name__)
        except Exception:
            logger.exception("Downstream sync unexpected error")


