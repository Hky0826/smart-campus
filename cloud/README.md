# Smart Campus Central Server (`cloud/`)

This directory contains the unified central server runtime: the FastAPI administrative API, React (Vite) Admin Dashboard, RAG & Gemini Live voice chatbot, Cloud-to-Edge & Edge-to-Cloud WebSocket/HTTP sync routers, PDPA biometric retention engine, real-time security alerting, and optional Haraka SMTP relay.

---

## 1. Prerequisites

### Production (Native Linux / Exabytes — No Docker)
- Ubuntu 22.04/24.04 or Debian 12
- Python 3.11+
- Native **MySQL 8.0+**, **Redis 7+**, **RabbitMQ 3+**, and **Nginx + Certbot**

### Local Development (Windows / Linux)
- Python 3.11+
- Local MySQL 8.0+
- Redis (native on Linux/WSL, or started automatically via Docker Desktop when using `.\start_cloud.ps1` on Windows)
- Node.js 20+ & npm *(only needed when editing `cloud/dashboard/frontend/src/`)*

---

## 2. Production Deployment (Native Exabytes Linux)

1. Clone the repository to `/opt/smart-campus` and run the native provisioning script:
   ```bash
   sudo ./deploy/server/install_exabytes_server.sh --domain campus.example.edu
   ```
2. Edit `/etc/smart-campus/production.env` (template: `.env.production.example`) with your MySQL credentials, `JWT_SECRET` ($\ge 32$ chars), `DEVICE_CREDENTIAL_KEY` (Fernet key), `RATE_LIMIT_REDIS_URL`, `RABBITMQ_URL`, `GEMINI_API_KEY`, Google Workspace SSO credentials, and optional `SECURITY_ALERT_WEBHOOK_URL` / Telegram settings.
3. Run Alembic migrations:
   ```bash
   sudo -u smartcampus /opt/smart-campus/.venv/bin/alembic \
     -c /opt/smart-campus/cloud/dashboard/backend/alembic.ini upgrade head
   ```
4. Issue TLS certificates and start services:
   ```bash
   sudo certbot --nginx -d campus.example.edu
   sudo systemctl enable --now smart-campus-server smart-campus-retention.timer
   ```

### Native Backups & PDPA Retention
- **Daily Backups (02:30 AM cron)**: `deploy/scripts/backup_selfhosted.sh` dumps MySQL (`mysqldump --single-transaction`) + `runtime-data/` with `SHA256SUMS` and 14-day retention. Restore with `deploy/scripts/restore_selfhosted.sh <backup-dir>`.
- **Daily PDPA Retention (03:00 AM systemd timer)**: `cloud/dashboard/backend/scripts/run_biometric_retention.py` deactivates expired visitors past grace window, purges lingering embeddings of inactive users, and deletes aged unknown/spoof snapshots. Preview anytime with `--dry-run`.

---

## 3. Local Development Setup

### Quick Start (Windows PowerShell)
From the repository root:
```powershell
.\setup_cloud.ps1
.\start_cloud.ps1 -Reload
```

### Manual Setup
```bash
python3 -m venv .venv
source .venv/bin/activate   # or .\.venv\Scripts\Activate.ps1 on Windows
python -m pip install --upgrade pip
python -m pip install -r cloud/requirements.txt

cp cloud/dashboard/backend/.env.example cloud/dashboard/backend/.env
# Edit cloud/dashboard/backend/.env with local DB_HOST/DB_USER/DB_PASSWORD/JWT_SECRET/GEMINI_API_KEY

# Safe DB initialization (never drops existing tables)
python cloud/dashboard/backend/scripts/prepare_cloud.py

# Start unified server
python cloud/run_cloud_services.py
```

### Rebuilding the Dashboard Frontend
Pre-built static assets live in `cloud/dashboard/backend/app/static/vite/` and are served by FastAPI at `/dashboard/`. Rebuild after frontend edits:
```bash
cd cloud/dashboard/frontend
npm ci
npm run lint
npm run build
```

---

## 4. Key API Groups & Endpoints

| Prefix | Module | Capabilities |
| :--- | :--- | :--- |
| `/api/auth` | `auth.py` | Local cookie/JWT login, password reset, Google Workspace OAuth 2.0 SSO |
| `/api/iam` | `iam.py` | Users, roles, dynamic RBAC+ABAC access groups, bulk ops, signed `SCQR1` QR pass issuance |
| `/api/self-enroll` | `self_enroll.py` | Self-service multi-pose Face ID enrollment portal + PDPA biometric consent & withdrawal |
| `/api/infra` | `infrastructure.py` | Devices, QR pairing, per-device config/schedules, remote unlock & emergency lockdown/evacuation, remote fleet commands, CSV exports, Emergency Muster Roll-Call, live security alerts, PDPA retention trigger |
| `/api/sync/downstream` | `cloud_to_edge` | HMAC-authenticated delta sync, policy-hash idle optimization, live WebSocket push channel (`/ws`) |
| `/api/sync/upstream` | `edge_to_cloud` | Auth logs, surveillance logs (with watchlist alerts), heartbeats, hardware sensor alarms (`/security-event`) |
| `/api/chatbot` | `RagChatbot` | RBAC-filtered RAG chat, Gemini Live full-duplex voice WebSocket (`/live`), navigation intent routing |
| `/api/mapping-notification` | `mapping.py` | Floorplans, AI wall/room analysis, multi-floor A* wayfinding, notifications |

---

## 5. Connectivity Check & Tests

```bash
# Verify self-hosted MySQL, Redis, and RabbitMQ connectivity
python scripts/test_cloud_connections.py --env-file cloud/dashboard/backend/.env

# Run backend unit tests
pytest cloud/dashboard/backend/tests -v
```
