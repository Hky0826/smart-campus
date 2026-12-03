# Smart Campus Administrative Dashboard (`cloud/dashboard/`)

Modular enterprise administrative console built with **FastAPI**, **SQLAlchemy 2 + Alembic**, and **React + Vite + Tailwind CSS**.

---

## Directory Structure

```text
cloud/dashboard/
├── backend/
│   ├── alembic.ini                 # Alembic migration config (reads DATABASE_URL dynamically)
│   ├── alembic/                    # Versioned schema migrations (0001_initial_baseline.py)
│   ├── app/
│   │   ├── core/                   # config.py, database.py, security.py, csrf.py, audit.py, qr_pass.py, device_auth.py
│   │   ├── models/models.py        # SQLAlchemy ORM models (IAM, RBAC/ABAC, Devices, Biometrics, Academics, Mapping)
│   │   ├── schemas/schemas.py      # Pydantic v2 request/response validation schemas
│   │   ├── routers/
│   │   │   ├── auth.py             # Admin login, CSRF/cookies, password reset, Google Workspace SSO
│   │   │   ├── iam.py              # Users, roles, dynamic access groups, QR pass issuance, bulk CSV import
│   │   │   ├── self_enroll.py      # User self-enrollment portal (multi-pose Face ID + PDPA consent/withdrawal)
│   │   │   ├── infrastructure.py   # Devices, QR pairing, remote door control, emergency overrides, schedules, alerts, exports, muster
│   │   │   ├── academics.py        # Courses, enrollments, timetables, appointments
│   │   │   ├── rag.py              # RAG document uploads, chunking, speech config
│   │   │   ├── mapping.py          # Floorplan upload, AI analysis, A* routing, notifications
│   │   │   ├── edge_auth.py        # Edge-issued user JWTs after face verification
│   │   │   ├── embeddings.py       # Face embedding extraction & reprocessing
│   │   │   └── references.py       # Buildings, floorplans, nodes, edges, faculties, departments, programmes
│   │   ├── services/
│   │   │   ├── rbac_resolver.py    # Hybrid RBAC + ABAC dynamic group membership resolution
│   │   │   ├── security_alerts.py  # Real-time spoofing/denial/offline/watchlist alert dispatcher (Webhook/Telegram)
│   │   │   └── biometric_retention.py # PDPA expired visitor & aged snapshot purge engine
│   │   ├── static/vite/            # Production React bundle served by FastAPI at /dashboard/
│   │   └── main.py                 # FastAPI entrypoint, security headers, CSRF, correlation IDs
│   ├── scripts/
│   │   ├── prepare_cloud.py        # Safe non-destructive local DB bootstrap
│   │   └── run_biometric_retention.py # Daily CLI runner for PDPA retention purge
│   └── tests/                      # Backend pytest suite
└── frontend/                       # React + Vite + Tailwind + Konva + TanStack Query/Table SPA
```

---

## Prerequisites

- **Python 3.11+** (backend)
- **MySQL 8.0+** & **Redis 7+** (rate limiting)
- **Node.js 20+ & npm** *(only required when modifying `frontend/src/`)*

---

## Setup & Running

### 1. Environment & Database
Configure `cloud/dashboard/backend/.env` (local dev) or `/etc/smart-campus/production.env` (Exabytes production; see root `.env.production.example`).

```bash
# Install backend dependencies (from repo root)
python -m pip install -r cloud/requirements.txt

# Production / staging schema migrations (Alembic):
alembic -c cloud/dashboard/backend/alembic.ini upgrade head

# Safe local development DB preparation (does not drop tables):
python cloud/dashboard/backend/scripts/prepare_cloud.py
```

> **Note**: Only use `cloud/dashboard/backend/app/db_init.py` on a brand-new disposable dev database—it drops and recreates tables.

### 2. Start the Server
- **Local Dev**: `.\start_cloud.ps1 -Reload` (Windows) or `uvicorn cloud.dashboard.backend.app.main:app --reload --port 8000` (Linux).
- **Production (Exabytes Linux)**: Managed by `systemd` (`sudo systemctl status smart-campus-server`).

### 3. Access & Frontend Development
- **Production / Built SPA**: Open `http://127.0.0.1:8000/dashboard/` (or `https://<domain>/dashboard/`). Self-enrollment portal is at `/enroll`.
- **Vite Hot-Reload Dev Server**:
  ```bash
  cd cloud/dashboard/frontend
  npm ci
  npm run dev        # http://127.0.0.1:5173 (proxies /api -> http://127.0.0.1:8000)
  ```
- **Lint & Production Build**:
  ```bash
  cd cloud/dashboard/frontend
  npm run lint       # ESLint (--max-warnings 0)
  npm run build      # Outputs to ../backend/app/static/vite/
  ```

---

## Admin Role Tiers

| Tier | Scope |
| :--- | :--- |
| `SUPER_ADMIN` | Full access across IAM, Infrastructure, Academics, RAG, Audit Trail exports, Remote Fleet Commands (`restart_service`/`reboot`), and PDPA Retention Maintenance. |
| `SYSTEM_ADMIN` | Manages users, Face ID, QR passes, edge devices, door controls, schedules, emergency overrides, muster roll-call, and access/surveillance logs. |
| `CONTENT_ADMIN` | Manages RAG knowledge base documents, speech configuration, and chatbot logs. |
