# Mapping & Floorplan AI Services

Campus mapping, navigation, kiosk wayfinding, and notifications are now natively integrated into the unified Cloud FastAPI backend (`cloud/dashboard/backend/app/services/mapping/`) and Vite React dashboard (`cloud/dashboard/frontend/`).

This directory retains **`ai-services/`**, the Python computer-vision floorplan analysis microservice (wall detection, room/corridor extraction, OCR label detection) mounted in-process by `cloud/dashboard/backend/app/main.py` and `cloud/run_cloud_services.py`.

Default floorplan seed images are stored under `cloud/dashboard/backend/seed_floorplans/`.
