# First-Time Provisioning & Deployment Runbook

This runbook walks through standing up the **self-hosted central server** (native Linux on Exabytes or local development) and provisioning **access-control / surveillance edge devices**.

```text
Prepare Server OS, MySQL 8, Redis, RabbitMQ & Secrets (/etc/smart-campus/production.env)
        ↓
Run Alembic Migrations & Start smart-campus-server behind Nginx + HTTPS
        ↓
Create Buildings, Floorplans, Physical Nodes & Access Groups in Dashboard
        ↓
Provision Device in Dashboard → Pair Edge Kiosk via One-Time QR Code
        ↓
Enroll Users (Admin / Self-Enrollment Portal) & Configure Schedules / Grace Period
        ↓
Verify Signed Sync, Offline Face/QR Access, Voice Kiosk & Security Alerts
```

> **Security Rule**: Never use a device ID or user ID as a credential. Every edge device authenticates with a cloud-generated one-time HMAC secret (encrypted at rest via `DEVICE_CREDENTIAL_KEY`) and supports live secret rotation over WebSocket.

---

## 1. Prerequisites

### Central Server (Production — Exabytes Linux, No Docker)
- **OS**: Ubuntu 22.04/24.04 or Debian 12
- **Runtime**: Python 3.11+, MySQL 8.0+, Redis 7+, RabbitMQ 3+, Nginx + Certbot (TLS)
- **External APIs**: Gemini API key (`GEMINI_API_KEY`) and optional Google Workspace OAuth credentials (`GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`)

### Edge Device (Raspberry Pi 5 / CM5)
- **OS**: Raspberry Pi OS (64-bit Debian Bookworm)
- **Packages**: `python3-picamera2`, `python3-gpiozero`, `python3-lgpio`, `alsa-utils`, `pipewire`
- **Models**:
  - YuNet (`face_detection_yunet_2023mar_int8bq.onnx`) & SFace (`face_recognition_sface_2021dec.onnx`)
  - MiniFASNet PAD anti-spoofing model (`2.7_80x80_MiniFASNetV2.onnx`) — required when `APP_ENV=production`
  - Optional: `pysqlcipher3` if enabling SQLCipher encryption (`EDGE_DB_ENCRYPTION_KEY`)

---

## 2. Central Server Setup

### Option A: Production Native Linux Server (Exabytes)

1. **Clone & provision**:
   ```bash
   sudo git clone -b main <your-repo-url> /opt/smart-campus
   cd /opt/smart-campus
   sudo ./deploy/server/install_exabytes_server.sh --domain campus.example.edu
   ```
2. **Generate strong cryptographic secrets**:
   ```bash
   # JWT_SECRET (>= 32 chars)
   openssl rand -hex 32
   # DEVICE_CREDENTIAL_KEY (Fernet)
   /opt/smart-campus/.venv/bin/python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```
3. **Populate `/etc/smart-campus/production.env`** (see `.env.production.example` for every key):
   - Required in production (`settings.validate_security()` fails closed if missing):
     - `APP_ENV=production`, `COOKIE_SECURE=true`
     - `JWT_SECRET`, `DEVICE_CREDENTIAL_KEY`
     - `DB_HOST=127.0.0.1`, `DB_USER=smart_campus_app` (non-root), `DB_PASSWORD`, `DB_NAME`
     - `RATE_LIMIT_REDIS_URL=redis://127.0.0.1:6379/0`
     - `DASHBOARD_ORIGINS=https://campus.example.edu`, `TRUSTED_PROXY_IPS=127.0.0.1,::1`
   - Recommended optional settings:
     - Google Workspace SSO: `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI`, `GOOGLE_ALLOWED_DOMAINS`
     - Real-time security alerts: `SECURITY_ALERT_WEBHOOK_URL`, `SECURITY_ALERT_TELEGRAM_BOT_TOKEN`, `SECURITY_ALERT_TELEGRAM_CHAT_ID`, `SECURITY_WATCHLIST_USER_IDS`
     - PDPA retention windows: `BIOMETRIC_SNAPSHOT_RETENTION_DAYS=90`, `VISITOR_BIOMETRIC_GRACE_DAYS=7`
4. **Initialize / migrate the database with Alembic**:
   ```bash
   # Fresh database:
   sudo -u smartcampus /opt/smart-campus/.venv/bin/alembic \
     -c /opt/smart-campus/cloud/dashboard/backend/alembic.ini upgrade head

   # Existing pre-Alembic database:
   sudo -u smartcampus /opt/smart-campus/.venv/bin/alembic \
     -c /opt/smart-campus/cloud/dashboard/backend/alembic.ini stamp 0001_initial_baseline
   ```
   > **Warning**: Never run `cloud/dashboard/backend/app/db_init.py` against a live production database—it drops and recreates tables.
5. **Enable TLS & start services**:
   ```bash
   sudo certbot --nginx -d campus.example.edu
   sudo systemctl enable --now smart-campus-server smart-campus-retention.timer
   ```
6. **Verify connectivity**:
   ```bash
   /opt/smart-campus/.venv/bin/python /opt/smart-campus/scripts/test_cloud_connections.py \
     --env-file /etc/smart-campus/production.env
   curl -fsS https://campus.example.edu/api/health
   ```

### Option B: Local Development (Windows)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r cloud\requirements.txt
copy cloud\dashboard\backend\.env.example cloud\dashboard\backend\.env
.\start_cloud.ps1 -Reload
```

Open `http://127.0.0.1:8000/dashboard/` in your browser.

---

## 3. Edge Device Provisioning (Raspberry Pi 5 / CM5)

### 1. Install Dependencies & Models
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r access_control/facial_recognition/requirements.txt
pip install -r access_control/audio_io/requirements.txt
pip install -r access_control/ui/access_control_gui/requirements.txt

bash access_control/facial_recognition/download_models.sh
python access_control/facial_recognition/scripts/download_pad_model.py
```

### 2. Install Unattended Appliance Services (`systemd`, Watchdog, PipeWire AEC, eMMC Protection)
```bash
sudo ./access_control/deploy/install_pi_appliance.sh --mode kiosk
```
This configures:
- `kiosk-face-api.service` (local FastAPI backend) and `kiosk-gui.service` (PySide6/QML touchscreen UI)
- Volatile RAM-capped `journald` (`RuntimeMaxUse=64M`) to protect eMMC/SD flash
- 15-second Linux hardware watchdog for automatic recovery from kernel hangs
- PipeWire WebRTC AEC (`access_control/audio_io/setup_pi_aec.sh`) for full-duplex Gemini Live barge-in
- Daily local SQLite synced-log & snapshot pruning (`access_control/deploy/prune_edge_storage.py`)

### 3. Guided QR Device Pairing (Zero Manual `.env` Editing)
1. In the Admin Dashboard, go to **Infrastructure → Edge Devices → Add Device**.
2. Select the physical `node_id` and device type (`ENTRY_GATE`, `KIOSK`, or `SURVEILLANCE_CAM`), then save.
3. Click **Pair / QR** to generate a 15-minute one-time pairing QR code.
4. On the Raspberry Pi kiosk, `SetupView.qml` opens automatically with the live QR scanner. Hold the dashboard QR code in front of the camera.
5. The kiosk claims its HMAC credentials, saves runtime config to `~/.smart-campus-edge/device_runtime.env`, connects to `/api/sync/downstream/ws`, and transitions to live operation.

### 4. Configure Per-Door Controls in the Dashboard
Open **Edge Devices → `<Device>`** to manage:
- **Remote Door Control**: Momentary Buzz Open, Hold Open, Lockdown, and Evacuation Unlock.
- **Access Schedule & Holidays**: Allowed weekdays, start/end times, timezone, holiday closure dates, and 24/7 exempt roles.
- **Access Control Settings**: Cosine similarity threshold, PAD threshold, door unlock duration, and **Offline Grace Period** (`policy_max_age_seconds`, default `86400`s / 24 hours).
- **Fleet Controls**: Force Sync, Restart Service, and Rotate Secret (live over WebSocket).

---

## 4. Verification Checklist

- [ ] `GET https://<domain>/api/health` returns HTTP 200.
- [ ] Admin login (local or Google Workspace SSO) loads `/dashboard/` with `COOKIE_SECURE=true` and CSRF protection.
- [ ] Edge device shows **Live (WS)** in **Edge Devices** and heartbeats update without clock skew warnings.
- [ ] Authorized user unlocks the door; unauthorized/after-hours/holiday attempt is denied with auditable reason.
- [ ] Spoofing attempt triggers a **CRITICAL** alert in **Operations Overview** (and Webhook/Telegram if configured).
- [ ] Backup script `deploy/scripts/backup_selfhosted.sh` succeeds and produces `SHA256SUMS`.
