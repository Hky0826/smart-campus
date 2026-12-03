# Access Control Facial Recognition Engine (`access_control/facial_recognition/`)

Offline-first biometric recognition, Presentation Attack Detection (PAD), access policy evaluation, QR pass verification, GPIO door control, and cloud synchronization engine.

## Architecture Overview

- **Face Detection**: OpenCV `YuNet` (`face_detection_yunet_2023mar_int8bq.onnx`)
- **Face Alignment**: 5-landmark affine alignment
- **Face Recognition**: OpenCV `SFace` (`face_recognition_sface_2021dec.onnx`, 128D templates synced via `module=access_control`)
- **Anti-Spoofing (PAD)**: MiniFASNetV2 ONNX (`2.7_80x80_MiniFASNetV2.onnx`)
- **Offline Policy Engine (`src/access_policy.py`)**: Enforces active user status, device/node RBAC + ABAC direct user grants, visitor windows, configurable per-door offline grace period (`policy_max_age_seconds`), and timezone-aware weekday/hour/holiday schedules with 24/7 exempt roles.
- **Offline QR Fallback (`src/qr_pass.py`)**: Verifies HMAC-SHA256 signed `SCQR1` temporary passes via `POST /api/access/verify-qr-pass`.
- **Door Hardware (`src/hardware/door_controller.py`)**: Supports `NORMAL`, `HOLD_OPEN`, `LOCKDOWN`, and `EVACUATION_UNLOCK` modes plus DPS (`DOOR_FORCED_OPEN` / `DOOR_HELD_OPEN`), `REX`, and `ENCLOSURE_TAMPER` alarms.
- **eMMC-Safe Sync (`src/sync.py`)**: Uses policy-version hashing and in-memory freshness leases so idle polling performs zero SQLite/eMMC writes, plus a persistent HMAC-signed WebSocket control channel for live config updates, secret rotation, remote unlock, emergency overrides, and fleet commands (`force_sync`, `restart_service`, `reboot`).

---

## Setup & Running

### 1. Install Dependencies & Models
```bash
pip install -r access_control/facial_recognition/requirements.txt
bash access_control/facial_recognition/download_models.sh
python access_control/facial_recognition/scripts/download_pad_model.py
```

### 2. Local SQLite Initialization
First startup creates/migrates local SQLite automatically (WAL mode + eMMC pragmas). For manual headless prep:
```bash
python access_control/facial_recognition/setup_sqlite.py
```

### 3. Run the Local Kiosk FastAPI Server
```bash
uvicorn access_control.facial_recognition.src.api.main:app --host 127.0.0.1 --port 8001
```
*(In production on Raspberry Pi / CM5, this is managed by `access_control/deploy/systemd/kiosk-face-api.service`.)*

### Key Local Endpoints
- `GET /health` · `GET /sync/status` · `GET /models/status`
- `POST /kiosk/access/frame` · `POST /access-control/frame`
- `POST /api/access/verify-qr-pass` (offline `SCQR1` QR pass verification & unlock)
- `POST /chatbot/chat` (proxies authenticated RAG queries to central server)

---

## Running Tests

```bash
pytest access_control/facial_recognition/tests -v
```
