# Campus Mapping, Wayfinding & AI Floorplan Services (`mapping_and_notification/`)

> **Production Integration Notice**: Campus Mapping, Multi-Floor A* Wayfinding, Notifications, and AI Floorplan Wall/Room Analysis are **natively integrated into the unified central server (`cloud/`)** and served in the Admin Dashboard at **`/dashboard/mapping-notification`** (API prefix `/api/mapping-notification`). You do **not** need to run the legacy standalone Node.js port-5000 backend or port-3000 React app in production.

## Active Components Used in Production

- **`ai-services/`** (loaded in-process by `cloud/run_cloud_services.py` and `cloud/dashboard/backend/app/routers/mapping.py`):
  - OpenCV wall/corridor/doorway-threshold detection and OCR-based room labeling (`src/config/semantic_rules.yaml`).
  - See [ai-services/README.md](ai-services/README.md) for the full computer-vision pipeline and semantic keyword configuration.

## Legacy Standalone Components (`backend/` & `frontend/`)

The `backend/` (Express/Node.js) and `frontend/` (Create React App) subfolders are retained only for historical reference and migration scripts:
- Production floorplan management, interactive Konva node/edge editing, RBAC pathway rules, and route previews live in `cloud/dashboard/frontend/src/pages/CampusMapPage.jsx`.
- Production API routes and A* routing live in `cloud/dashboard/backend/app/routers/mapping.py`.

## Running AI Services Tests

```bash
pytest mapping_and_notification/ai-services/tests -v
```
