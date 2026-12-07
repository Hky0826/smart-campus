# ==============================================================================
# Multi-Stage Dockerfile for Self-Hosted Smart Campus Server
# (Unified React Dashboard + FastAPI Backend + In-Process Mapping/AI Runtime)
# ==============================================================================

# ------------------------------------------------------------------------------
# Stage 1: Build React Dashboard Frontend
# ------------------------------------------------------------------------------
FROM node:20-alpine AS frontend-builder
WORKDIR /app/cloud/dashboard/frontend

COPY cloud/dashboard/frontend/package*.json ./
RUN npm ci --prefer-offline --no-audit

COPY cloud/dashboard/frontend/ ./

RUN mkdir -p /app/cloud/dashboard/backend/app/static/vite && \
    npm run build

# ------------------------------------------------------------------------------
# Stage 2: Python FastAPI Runtime
# ------------------------------------------------------------------------------
FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PORT=8000

WORKDIR /app

# Install system libraries needed by OpenCV and networking healthchecks
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ca-certificates \
    libgl1 \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# Create non-root runtime user
RUN groupadd --system appuser && \
    useradd --system --gid appuser --create-home --home-dir /home/appuser appuser

# 1. Install Python Backend Dependencies
COPY cloud/requirements.txt ./cloud/requirements.txt
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir torch==2.15.0 --index-url https://download.pytorch.org/whl/cpu && \
    pip install --no-cache-dir -r cloud/requirements.txt

# 2. Copy Application Source Code (Central Server + Shared Edge Common + In-Process AI Services)
COPY cloud/ ./cloud/
COPY shared/ ./shared/
COPY mapping_and_notification/ai-services/ ./mapping_and_notification/ai-services/

# 3. Seed default floorplan images into persistent runtime storage directory
COPY cloud/dashboard/backend/seed_floorplans/ /app/runtime-data/private/floorplans/

# 4. Copy built frontend static bundle from frontend-builder stage
COPY --from=frontend-builder /app/cloud/dashboard/backend/app/static/vite /app/cloud/dashboard/backend/app/static/vite

RUN mkdir -p /app/runtime-data/private /app/cloud/logs && \
    chown -R appuser:appuser /app/runtime-data /app/cloud/logs

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -fsS http://127.0.0.1:${PORT:-8000}/api/health || exit 1

CMD ["python", "/app/cloud/run_cloud_services.py"]
