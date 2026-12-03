# Smart Campus Access Control, AI Kiosk & Surveillance Platform

A self-hosted commercial smart-campus security, physical access-control, indoor wayfinding, and voice AI kiosk platform.

## Core Capabilities

- **Offline-First Biometric Access Control (`access_control/`)**: OpenCV YuNet + SFace facial recognition, MiniFASNet Presentation Attack Detection (PAD), ByteTrack tracking, face-aware auto-exposure, per-door offline policy grace period (default 24h), offline weekday/hour/holiday schedules, and signed `SCQR1` temporary QR access passes.
- **Physical Door Control & Hardware Alarms**: Raspberry Pi 5 / CM5 GPIO relay control (`NORMAL`, `HOLD_OPEN`, `LOCKDOWN`, `EVACUATION_UNLOCK`), live WebSocket remote buzz-in & campus-wide emergency overrides, plus DPS (Door Forced/Held Open), REX (Request-to-Exit), and enclosure tamper alarms.
- **Full-Duplex Voice AI & Wayfinding Kiosk**: Gemini Live voice assistant with PipeWire WebRTC AEC (`setup_pi_aec.sh`), barge-in gating, RBAC-filtered RAG document retrieval, appointment-gated staff location lookup, and indoor multi-floor A* wayfinding.
- **Central Management Server & Dashboard (`cloud/`)**: Unified FastAPI + React (Vite) console with Google Workspace SSO, self-enrollment multi-pose Face ID portal + PDPA biometric consent & automated retention purge, hybrid RBAC+ABAC dynamic access groups, QR device pairing, remote fleet commands (`force_sync`, `restart_service`, `reboot`), CSV compliance exports, Emergency Muster Roll-Call, and real-time Security Alerts (Webhook / Telegram / Live Banner).
- **Multi-Camera Surveillance (`surveillance/`)**: Hailo-accelerated YOLOX-M + YuNet + AuraFace + ByteTrack pipeline with `last_known_location` updates, idle eMMC write protection, and real-time Watchlist / Deactivated-Account sighting alerts.

---

## Repository Layout

| Directory | Purpose |
| :--- | :--- |
| `cloud/` | Unified FastAPI server, React Vite Admin Dashboard (`cloud/dashboard/`), RAG + Gemini Live Chatbot (`cloud/RagChatbot/`), Cloud-to-Edge & Edge-to-Cloud Sync (`cloud/sync/`), and optional Haraka SMTP relay (`cloud/haraka/`). |
| `access_control/` | Edge door kiosk: facial recognition & PAD (`facial_recognition/`), PySide6/QML touchscreen UI (`ui/access_control_gui/`), PipeWire WebRTC AEC & audio I/O (`audio_io/`), and Raspberry Pi / CM5 `systemd` appliance installer (`deploy/`). |
| `surveillance/` | Multi-camera YOLOX-M + YuNet + AuraFace + ByteTrack tracking pipeline, local SQLite cache, and cloud sync daemon. |
| `mapping_and_notification/` | In-process floorplan wall/room AI analysis (`ai-services/`) used natively by `cloud/`, plus legacy standalone mapping reference code. |
| `deploy/` | Native Linux production deployment pack for Exabytes (`deploy/server/`) and native MySQL/`runtime-data` backup & restore scripts (`deploy/scripts/`). |

---

## 1. Production Server Setup (Native Linux / Exabytes — No Docker)

The central server runs natively on **Ubuntu / Debian Linux** using `systemd`, MySQL 8, Redis, RabbitMQ, and Nginx + Certbot (no Docker required).

### Prerequisites
- Ubuntu 22.04/24.04 or Debian 12 VPS/dedicated server (e.g., Exabytes Linux)
- Domain name pointed to the server IP (required for HTTPS + Google Workspace SSO + Edge WebSockets)
- Outbound HTTPS access to Gemini API (`generativelanguage.googleapis.com`) and Google OAuth

### Step-by-Step Deployment

1. **Clone the repository** onto the server (using a read-only Deploy Key):
   ```bash
   sudo git clone -b main <your-repo-url> /opt/smart-campus
   cd /opt/smart-campus
   ```
2. **Run the automated provisioning script**:
   ```bash
   sudo ./deploy/server/install_exabytes_server.sh --domain campus.example.edu
   ```
   This installs native MySQL 8, Redis, RabbitMQ, Nginx, Certbot, creates the non-root `smartcampus` user, sets up `.venv`, installs `smart-campus-server.service` + `smart-campus-retention.timer`, configures Nginx WebSocket proxying, and schedules daily backups at 02:30 AM.
3. **Create the MySQL database & least-privilege user**:
   ```sql
   CREATE DATABASE biometric_rag_db CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
   CREATE USER 'smart_campus_app'@'127.0.0.1' IDENTIFIED BY '<strong-password>';
   GRANT ALL PRIVILEGES ON biometric_rag_db.* TO 'smart_campus_app'@'127.0.0.1';
   FLUSH PRIVILEGES;
   ```
4. **Configure production secrets** in `/etc/smart-campus/production.env` (copied from `.env.production.example`, `chmod 600`):
   - Generate `JWT_SECRET` (`openssl rand -hex 32`) and `DEVICE_CREDENTIAL_KEY` (`python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`).
   - Set `DB_HOST=127.0.0.1`, `DB_USER=smart_campus_app`, `DB_PASSWORD`, `RATE_LIMIT_REDIS_URL`, `RABBITMQ_URL`, `GEMINI_API_KEY`, `DASHBOARD_ORIGINS`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI`, and optional `SECURITY_ALERT_WEBHOOK_URL` / Telegram tokens.
5. **Apply database schema with Alembic**:
   ```bash
   sudo -u smartcampus /opt/smart-campus/.venv/bin/alembic \
     -c /opt/smart-campus/cloud/dashboard/backend/alembic.ini upgrade head
   ```
   *(For an existing database already initialized earlier, run `alembic ... stamp 0001_initial_baseline` first.)*
6. **Enable HTTPS via Certbot & start services**:
   ```bash
   sudo certbot --nginx -d campus.example.edu
   sudo systemctl enable --now smart-campus-server smart-campus-retention.timer
   ```
7. **Verify health**:
   ```bash
   curl -fsS https://campus.example.edu/api/health
   /opt/smart-campus/.venv/bin/python scripts/test_cloud_connections.py --env-file /etc/smart-campus/production.env
   ```

### Updating Production & Backups
- **Update code**:
  ```bash
  cd /opt/smart-campus && sudo -u smartcampus git pull
  sudo -u smartcampus .venv/bin/pip install -r cloud/requirements.txt
  sudo -u smartcampus .venv/bin/alembic -c cloud/dashboard/backend/alembic.ini upgrade head
  sudo systemctl restart smart-campus-server
  ```
- **Manual backup / restore**:
  - Backup: `sudo /opt/smart-campus/deploy/scripts/backup_selfhosted.sh` (daily cron writes timestamped `mysqldump` + `runtime-data.tar.gz` + `SHA256SUMS` to `/var/backups/smart-campus/` with 14-day retention).
  - Restore: `sudo /opt/smart-campus/deploy/scripts/restore_selfhosted.sh /var/backups/smart-campus/<timestamp>`

---

## 2. Local Development Setup (Windows / Linux)

1. **Create `.venv` and install dependencies**:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   python -m pip install -r cloud\requirements.txt
   ```
2. **Copy and configure local `.env`**:
   ```powershell
   copy cloud\dashboard\backend\.env.example cloud\dashboard\backend\.env
   ```
   Set `DB_HOST=localhost`, `DB_USER`, `DB_PASSWORD`, `DB_NAME`, `JWT_SECRET` (min 32 chars), and `GEMINI_API_KEY`.
3. **Start the local cloud backend**:
   ```powershell
   .\start_cloud.ps1 -Reload
   ```
   Open the dashboard at `http://127.0.0.1:8000/dashboard/`.
4. **Rebuild frontend assets** (only needed when editing `cloud/dashboard/frontend/src/`):
   ```powershell
   cd cloud\dashboard\frontend
   npm ci
   npm run lint
   npm run build
   ```

---

## 3. Edge Device Setup (Raspberry Pi 5 / CM5 Kiosk & Surveillance)

See [setup.md](setup.md), [access_control/README.md](access_control/README.md), and [surveillance/README.md](surveillance/README.md) for complete hardware and software steps.

Quick summary for a Raspberry Pi 5 / CM5 production kiosk:
1. Install Python dependencies (`access_control/facial_recognition/requirements.txt`, `access_control/audio_io/requirements.txt`, `access_control/ui/access_control_gui/requirements.txt`) and OS packages (`python3-picamera2`, `python3-gpiozero`, `python3-lgpio`, `alsa-utils`).
2. Download ONNX models (`access_control/facial_recognition/download_models.sh` and `python access_control/facial_recognition/scripts/download_pad_model.py`).
3. Provision as an unattended `systemd` appliance (volatile RAM `journald`, 15s hardware watchdog, PipeWire WebRTC AEC, daily SQLite/snapshot pruning):
   ```bash
   sudo ./access_control/deploy/install_pi_appliance.sh --mode kiosk
   # Or for a headless surveillance camera node:
   sudo ./access_control/deploy/install_pi_appliance.sh --mode surveillance
   ```
4. Pair the device via **Dashboard → Edge Devices → Add Device → Pair / QR** and scan the QR code on the kiosk setup screen (`SetupView.qml`).

---

## 4. Pre-Connection Dashboard Checklist

Before pairing edge kiosks, configure these foundational items in the dashboard:
1. **Security Roles & Access Groups** (`/dashboard/roles`): Verify core roles (`ADMIN`, `STAFF`, `LECTURER`, `STUDENT`, `VISITOR`) and optional dynamic RBAC+ABAC access groups.
2. **Buildings, Floorplans & Nodes** (`/dashboard/mapping-notification`): Upload floorplans and create physical entrance/room nodes.
3. **Register & Pair Edge Devices** (`/dashboard/devices`): Bind each device to a physical `node_id`, configure its Access Control Settings (thresholds, offline grace period, schedules/holidays), and pair via QR code.
4. **Enroll Users & Biometrics** (`/dashboard/users` or `/enroll` Self-Enrollment Portal): Users enroll multi-pose Face ID with explicit PDPA biometric consent, or receive temporary signed `SCQR1` QR passes.

---

## 5. Automated Testing

```powershell
# Run core CI Python test battery
.\.venv\Scripts\python.exe -m pytest -v `
  access_control/facial_recognition/tests/test_access_policy_security.py `
  access_control/facial_recognition/tests/test_access_schedule.py `
  access_control/facial_recognition/tests/test_door_remote_control.py `
  access_control/facial_recognition/tests/test_door_sensors.py `
  access_control/facial_recognition/tests/test_qr_access_pass.py `
  access_control/facial_recognition/tests/test_sync_emmc_optimizations.py `
  access_control/facial_recognition/tests/test_prune_edge_storage.py `
  cloud/dashboard/backend/tests/test_compliance_exports.py `
  cloud/dashboard/backend/tests/test_security_alerts.py `
  cloud/dashboard/backend/tests/test_biometric_retention.py `
  cloud/dashboard/backend/tests/test_watchlist_and_commands.py `
  surveillance/tests/test_sync_emmc.py
```

---

## Module Documentation Index

- [First-Time Provisioning & Setup Runbook](setup.md)
- [Cloud Server Setup](cloud/README.md) · [Admin Dashboard](cloud/dashboard/README.md) · [Haraka SMTP Relay](cloud/haraka/README.md) · [Greeting Audio](cloud/RagChatbot/audio/README.md)
- [Access Control Kiosk](access_control/README.md) · [Facial Recognition Engine](access_control/facial_recognition/README.md) · [Audio I/O & PipeWire AEC](access_control/audio_io/README.md) · [Native QML GUI](access_control/ui/access_control_gui/README.md)
- [Surveillance Pipeline](surveillance/README.md)
- [Campus Mapping & AI Floorplan Analysis](mapping_and_notification/README.md) · [AI Services Developer Guide](mapping_and_notification/ai-services/README.md)
