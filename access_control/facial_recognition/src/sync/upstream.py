"""UpstreamSyncClient for heartbeats and chronological offline log replay."""

from __future__ import annotations

from .common import *  # noqa: F401,F403
from .edge_db import SQLiteEdgeDB

class UpstreamSyncClient:
    """Sends device heartbeats and replays unsynced edge logs to the cloud."""

    def __init__(
        self,
        db: SQLiteEdgeDB,
        cloud_url: str,
        device_id: str,
        device_name: str,
        local_ip: str,
        local_port: int = 8000,
        log_push_interval_sec: int = 60,
        device_secret: str = "",
        allow_insecure_loopback: bool = False,
    ) -> None:
        self.db = db
        self.cloud_url = cloud_url.rstrip("/")
        validate_cloud_url(cloud_url, allow_insecure_loopback)
        self.device_id = device_id
        self.device_secret = device_secret or os.getenv("EDGE_SYNC_DEVICE_SECRET", "")
        self.device_name = device_name
        self.local_ip = local_ip
        self.local_port = local_port
        self.log_push_interval = log_push_interval_sec
        self.is_online = False
        self._stop_event = threading.Event()
        self._heartbeat_thread: Optional[threading.Thread] = None
        self._replay_thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._heartbeat_thread and self._heartbeat_thread.is_alive():
            return
        self._stop_event.clear()
        self._heartbeat_thread = threading.Thread(target=self._run_heartbeat_loop, daemon=True)
        self._replay_thread = threading.Thread(target=self._run_replay_loop, daemon=True)
        self._heartbeat_thread.start()
        self._replay_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._heartbeat_thread:
            self._heartbeat_thread.join(timeout=3)
        if self._replay_thread:
            self._replay_thread.join(timeout=3)

    def _run_heartbeat_loop(self) -> None:
        while not self._stop_event.is_set():
            self._check_connection_and_heartbeat()
            self._stop_event.wait(30)

    def _check_connection_and_heartbeat(self) -> None:
        url = f"{self.cloud_url}/api/sync/upstream/heartbeat"
        cached_users = None
        pending_logs = None
        last_sync_at = None
        try:
            cached_users = self.db.count_local_users()
            pending_logs = self.db.count_unsynced_logs()
            last_sync_at = self.db.get_last_sync_timestamp()
        except Exception:
            logger.debug("Could not gather local DB metrics for heartbeat", exc_info=True)
        payload = {
            "device_id": self.device_id,
            "device_name": self.device_name,
            "ip_address": f"{self.local_ip}:{self.local_port}",
            "app_version": "access-control-1.0",
            "embedding_model": DEFAULT_EMBEDDING_MODEL,
            "cached_users": cached_users,
            "pending_logs": pending_logs,
            "last_sync_at": last_sync_at,
            "ws_connected": bool(getattr(self, "ws_status_fn", lambda: False)()),
            "device_utc_time": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }
        try:
            import sys as _sys
            _pkg = _sys.modules.get(__package__)
            _sign = getattr(_pkg, "signed_headers", signed_headers)
            body = json.dumps(payload, separators=(",", ":")).encode()
            response = requests.post(url, data=body, headers={**_sign(self.device_secret, self.device_id, "POST", url, body), "Content-Type": "application/json"}, timeout=5.0)
            online = response.status_code == 200
            if online:
                try:
                    srv_time = response.json().get("server_utc_time")
                    if srv_time:
                        parsed = datetime.datetime.fromisoformat(str(srv_time).replace("Z", "+00:00"))
                        if parsed.tzinfo is None:
                            parsed = parsed.replace(tzinfo=datetime.timezone.utc)
                        skew = abs((datetime.datetime.now(datetime.timezone.utc) - parsed).total_seconds())
                        if skew > 60:
                            logger.warning("Clock skew detected (%.1fs vs cloud); check NTP synchronization", skew)
                except Exception:
                    pass
            if online and not self.is_online:
                logger.info("Cloud link restored; sync status ONLINE")
            if not online and self.is_online:
                logger.warning("Cloud heartbeat failed; sync status OFFLINE")
            self.is_online = online
        except Exception:
            if self.is_online:
                logger.warning("Cloud connection dropped; sync status OFFLINE")
            self.is_online = False

    def _run_replay_loop(self) -> None:
        while not self._stop_event.is_set():
            if self.is_online:
                try:
                    self.replay_pending_logs()
                except Exception:
                    logger.exception("Error in chronological log replay queue")
            try:
                self.db.prune_offline_outbox()
            except Exception:
                logger.warning("Failed to prune offline outbox during replay loop", exc_info=True)
            self._stop_event.wait(self.log_push_interval)

    def replay_pending_logs(self) -> None:
        self.replay_pending_authentication_logs()
        self.replay_pending_surveillance_logs()
        self.replay_pending_clips()

    def replay_pending_clips(self) -> None:
        if not hasattr(self.db, "get_pending_clips"):
            return
        pending_clips = self.db.get_pending_clips(limit=2)
        if not pending_clips:
            return
        url = f"{self.cloud_url}/api/sync/upstream/surveillance-clips"
        for clip in pending_clips:
            mp4_path = Path(clip["file_path"]).expanduser()
            if not mp4_path.exists() or not mp4_path.is_file():
                self.db.mark_clip_synced(clip["sync_key"])
                continue
            try:
                video_b64 = base64.b64encode(mp4_path.read_bytes()).decode("ascii")
            except OSError:
                continue
            thumb_b64, _ = self._read_image_payload(clip.get("thumbnail_path"))
            try:
                appearances = json.loads(clip.get("appearances_json") or "[]")
            except Exception:
                appearances = []
            payload = {
                "sync_key": clip["sync_key"],
                "device_id": self.device_id,
                "start_time": clip["start_time"],
                "end_time": clip["end_time"],
                "duration_seconds": float(clip.get("duration_seconds") or 0.0),
                "fps": float(clip.get("fps") or 10.0),
                "resolution": clip.get("resolution") or "",
                "person_count": int(clip.get("person_count") or 0),
                "recognized_count": int(clip.get("recognized_count") or 0),
                "has_unknown": bool(clip.get("has_unknown")),
                "trigger_type": clip.get("trigger_type") or "CONTINUOUS",
                "appearances": appearances,
                "video_b64": video_b64,
                "video_filename": mp4_path.name,
                "thumbnail_b64": thumb_b64,
            }
            try:
                resp = signed_request(
                    method="POST",
                    url=url,
                    device_id=self.device_id,
                    device_secret=self.device_secret,
                    payload=payload,
                    timeout=90.0,
                )
                if resp.status_code == 200:
                    self.db.mark_clip_synced(clip["sync_key"])
                    try:
                        mp4_path.unlink(missing_ok=True)
                        if clip.get("thumbnail_path"):
                            Path(clip["thumbnail_path"]).expanduser().unlink(missing_ok=True)
                    except OSError:
                        pass
                    logger.info("Uploaded access-control clip %s to cloud", clip["sync_key"])
                else:
                    logger.error("Cloud returned clip upload HTTP %s", resp.status_code)
            except Exception:
                logger.exception("Failed uploading access-control clip %s", clip["sync_key"])

    def replay_pending_authentication_logs(self) -> None:
        pending_logs = self.db.get_unsynced_logs()
        if not pending_logs:
            return

        payload_logs = []
        log_id_mapping = {}
        for index, log in enumerate(pending_logs):
            image_b64, image_filename = self._read_image_payload(log.get("image_path"))
            payload_logs.append(
                {
                    "sync_key": log["sync_key"],
                    "user_id": log["user_id"],
                    "device_id": self.device_id,
                    "auth_status": log["auth_status"],
                    "confidence_score": log["confidence_score"],
                    "face_count": log["face_count"],
                    "reason": log["reason"],
                    "spoofing_checked": log["spoofing_checked"],
                    "spoofing_passed": log["spoofing_passed"],
                    "timestamp": log["timestamp"],
                    "image_path": log["image_path"],
                    "image_b64": image_b64,
                    "image_filename": image_filename,
                    "node_id": log.get("node_id"),
                    "policy_version": log.get("policy_version"),
                    "decision_reason": log.get("decision_reason"),
                    "correlation_id": log.get("correlation_id"),
                }
            )
            log_id_mapping[index] = log["log_id"]

        url = f"{self.cloud_url}/api/sync/upstream/logs"
        try:
            import json
            body = json.dumps({"logs": payload_logs}, separators=(",", ":")).encode()
            response = requests.post(url, data=body, headers={**signed_headers(self.device_secret, self.device_id, "POST", url, body), "Content-Type": "application/json"}, timeout=15.0)
            if response.status_code != 200:
                logger.error("Cloud returned upstream sync HTTP %s", response.status_code)
                return

            result = response.json()
            successful_indices = result.get("successful_indices", [])
            synced_ids = [log_id_mapping[index] for index in successful_indices if index in log_id_mapping]
            if synced_ids:
                self.db.mark_logs_as_synced(synced_ids)
                logger.info("Replay sync completed for %s auth logs", len(synced_ids))
        except Exception:
            logger.exception("Upstream transmission timeout during log replay")

    def replay_pending_surveillance_logs(self) -> None:
        pending_logs = self.db.get_unsynced_surveillance_logs()
        if not pending_logs:
            return

        payload_logs = []
        log_id_mapping = {}
        for index, log in enumerate(pending_logs):
            image_b64, image_filename = self._read_image_payload(log.get("image_path"))
            payload_logs.append(
                {
                    "sync_key": log["sync_key"],
                    "user_id": log["user_id"],
                    "device_id": self.device_id,
                    "recognition_status": log["recognition_status"],
                    "confidence_score": log["confidence_score"],
                    "matched_template": log["matched_template"],
                    "face_count": log["face_count"],
                    "bbox": log["bbox"],
                    "timestamp": log["timestamp"],
                    "image_path": log["image_path"],
                    "image_b64": image_b64,
                    "image_filename": image_filename,
                }
            )
            log_id_mapping[index] = log["log_id"]

        url = f"{self.cloud_url}/api/sync/upstream/surveillance-logs"
        try:
            import json
            body = json.dumps({"logs": payload_logs}, separators=(",", ":")).encode()
            response = requests.post(url, data=body, headers={**signed_headers(self.device_secret, self.device_id, "POST", url, body), "Content-Type": "application/json"}, timeout=30.0)
            if response.status_code != 200:
                logger.error("Cloud returned surveillance upstream sync HTTP %s", response.status_code)
                return

            result = response.json()
            successful_indices = result.get("successful_indices", [])
            synced_ids = [log_id_mapping[index] for index in successful_indices if index in log_id_mapping]
            if synced_ids:
                self.db.mark_surveillance_logs_as_synced(synced_ids)
                logger.info("Replay sync completed for %s surveillance logs", len(synced_ids))
        except Exception:
            logger.exception("Upstream transmission timeout during surveillance log replay")

    @staticmethod
    def _read_image_payload(image_path: Optional[str]) -> tuple[Optional[str], Optional[str]]:
        if not image_path:
            return None, None
        path = Path(image_path).expanduser()
        if not path.exists() or not path.is_file():
            return None, path.name
        try:
            return base64.b64encode(path.read_bytes()).decode("ascii"), path.name
        except OSError:
            logger.exception("Failed to read surveillance snapshot %s", path)
            return None, path.name


