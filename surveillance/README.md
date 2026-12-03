# Surveillance Module (`surveillance/`)

Multi-person and multi-face tracking and identification pipeline for edge surveillance cameras (Raspberry Pi / Hailo-8 or CPU fallback). Combines **YOLOX-M**, **ByteTrack**, **YuNet**, **AuraFace**, local SQLite caching, and signed central-server synchronization.

## Features & Architecture

- **Person Detection (`YOLOX-M`)** + **Multi-Object Tracking (`ByteTrack`)**: Persistent `track_id` tracking across frames (`surveillance/models/yolox.py`, `surveillance/tracking/bytetrack.py`).
- **Face Detection (`YuNet`)** + **Recognition (`AuraFace`, 512D)**: Recognizes faces inside tracked person crops and binds identity to the active `track_id` to skip redundant re-recognition.
- **eMMC-Safe Local SQLite & Sync (`surveillance/database.py`, `surveillance/sync.py`)**:
  - Downstream worker polls `module=surveillance` user deltas and **skips SQLite cursor writes on idle empty polls** to prevent eMMC/SD flash wear.
  - Upstream client sends signed heartbeats and replays offline-buffered sightings + snapshots to `/api/sync/upstream/surveillance-logs`.
- **Real-Time Watchlist & Location Integration**:
  - Every recognized sighting updates `User.last_known_location` (powering Emergency Muster Roll-Call and appointment-gated staff lookup).
  - Sightings of **deactivated/suspended accounts** or user IDs in `SECURITY_WATCHLIST_USER_IDS` immediately trigger `CRITICAL` `WATCHLIST_SIGHTING` alerts on the server (Live Dashboard Banner + Webhook/Telegram).

---

## Configuration

| Environment Variable | Default | Description |
| :--- | :--- | :--- |
| `SURVEILLANCE_PERSON_DETECTOR_MODEL_PATH` | `surveillance/models/yolox_m_hailo8.hef` | YOLOX-M HEF model path |
| `SURVEILLANCE_FACE_DETECTOR_MODEL_PATH` | `surveillance/models/yunet_hailo8.hef` | YuNet HEF model path |
| `SURVEILLANCE_FACE_EMBEDDER_MODEL_PATH` | `surveillance/models/auraface_hailo8.hef` | AuraFace HEF model path |
| `SURVEILLANCE_DB_PATH` | `surveillance/surveillance.db` | Local SQLite database path |
| `SURVEILLANCE_CAMERA` | `0` | Camera index, RTSP URL, or video file |
| `SURVEILLANCE_PERSON_DETECTION_THRESHOLD` | `0.50` | YOLOX-M confidence threshold |
| `SURVEILLANCE_FACE_DETECTION_THRESHOLD` | `0.60` | YuNet confidence threshold |
| `SURVEILLANCE_RECOGNITION_THRESHOLD` | `0.65` | AuraFace cosine similarity threshold |
| `SURVEILLANCE_SYNC_CLOUD_URL` | *(required, HTTPS in prod)* | Central server base URL (e.g., `https://campus.example.edu`) |
| `SURVEILLANCE_SYNC_DEVICE_ID` | *(from dashboard)* | Server-registered `SURVEILLANCE_CAM` device ID |
| `SURVEILLANCE_SYNC_DEVICE_SECRET` | *(required)* | One-time HMAC secret provisioned via Dashboard QR/pairing |

> Safe mock model runners are automatically used when `.hef` files or Hailo hardware are absent (for dev/CI testing).

---

## Setup & Running

### 1. Production Appliance on Raspberry Pi / Linux (`systemd`)
Provision the headless surveillance service, volatile `journald`, hardware watchdog, and daily local storage pruning:
```bash
sudo ./access_control/deploy/install_pi_appliance.sh --mode surveillance
sudo systemctl start surveillance.service
```

### 2. Local / Interactive OpenCV Preview
```bash
python -m surveillance --camera 0 --window-name "Surveillance Monitor"
```
Options: `--camera`, `--database`, `--display` / `--no-display`, `--mirror` / `--no-mirror` (press `q` or `ESC` to exit).

### 3. Background API Daemon
```bash
uvicorn surveillance.app:app --host 127.0.0.1 --port 8002
```

### 4. Automated Tests
```bash
pytest surveillance/tests -v
```
