import os
import sys
import uuid
import logging
from contextlib import asynccontextmanager

# Add the parent directory of 'app' to sys.path so Python can find the 'app' module
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Project root directory (e.g. /app or repo root)
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

# Cloud root directory for RagChatbot
cloud_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
if cloud_root not in sys.path:
    sys.path.insert(0, cloud_root)

# Add mapping AI services path to sys.path
ai_services_path = os.path.abspath(os.path.join(project_root, "mapping_and_notification", "ai-services"))
if ai_services_path not in sys.path:
    sys.path.insert(0, ai_services_path)

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import RedirectResponse, FileResponse, PlainTextResponse, JSONResponse
from fastapi.exceptions import RequestValidationError
from sqlalchemy import text

from app.routers import auth, iam, rag, infrastructure, academics, references, embeddings, self_enroll, surveillance
from app.routers.edge_auth import router as edge_auth_router
from sync.cloud_to_edge import cloud_sync_service as downstream_sync
from sync.edge_to_cloud import cloud_sync_service as upstream_sync
from app.core.database import Base, engine, SessionLocal
from app.core.config import settings
from app.core.csrf import CSRFMiddleware
from app.core.security import verify_system_admin
from app.core.security_headers import SecurityHeadersMiddleware
from RagChatbot.router import router as chatbot_router
from app.routers.mapping import router as mapping_router, public_router as mapping_public_router

@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings.validate_security()
    settings.ensure_storage_dirs()
    from app.db_init import (
        ensure_speech_tables_and_seed,
        ensure_device_provisioning_columns,
        ensure_kiosk_session_table,
        ensure_access_group_tables,
        ensure_biometric_consent_table,
        ensure_iam_governance_columns,
        ensure_rate_limit_tables,
    )
    from RagChatbot.retrieval.vector_store import vector_store
    with SessionLocal() as db:
        ensure_speech_tables_and_seed(db)
        ensure_device_provisioning_columns(db)
        ensure_kiosk_session_table(db)
        ensure_access_group_tables(db)
        ensure_biometric_consent_table(db)
        ensure_iam_governance_columns(db)
        ensure_rate_limit_tables(db)
        vector_store.load_from_db(db)

    # Populate missing campus node embeddings in a background thread so
    # cross-lingual semantic place search works without slowing server startup.
    try:
        from RagChatbot.config import rag_settings
        if rag_settings.GOOGLE_API_KEY:
            import threading

            def _bg_sync_node_embeddings():
                try:
                    from RagChatbot.services.node_embedding_service import sync_missing_node_embeddings
                    from RagChatbot.services.map_service import get_map_snapshot
                    with SessionLocal() as bg_db:
                        created = sync_missing_node_embeddings(bg_db)
                        if created > 0:
                            get_map_snapshot(bg_db, force_refresh=True)
                except Exception as exc:
                    logger.debug("Background node embedding sync skipped: %s", exc)

            threading.Thread(
                target=_bg_sync_node_embeddings,
                name="node-embedding-sync",
                daemon=True,
            ).start()
    except Exception:
        logger.debug("Background node embedding thread setup skipped", exc_info=True)
    yield


# Create the FastAPI app instance
_is_prod = settings.APP_ENV == "production"
app = FastAPI(
    title="Smart Campus Administrative Dashboard Backend",
    description="Enterprise-grade administrative API and database manager.",
    version="1.0.0",
    docs_url=None if _is_prod else "/docs",
    redoc_url=None if _is_prod else "/redoc",
    openapi_url=None if _is_prod else "/openapi.json",
    lifespan=lifespan,
)
logger = logging.getLogger("smart-campus.api")


# Middleware execution order (Starlette/FastAPI applies middlewares LIFO: last registered is outermost):
# CORSMiddleware -> correlation_context -> SecurityHeadersMiddleware -> block_legacy_private_paths -> CSRFMiddleware
app.add_middleware(CSRFMiddleware)


@app.middleware("http")
async def block_legacy_private_paths(request, call_next):
    if request.url.path.startswith(("/static/uploads", "/dashboard/uploads")):
        return PlainTextResponse("Not found", status_code=404)
    return await call_next(request)


app.add_middleware(SecurityHeadersMiddleware)


@app.middleware("http")
async def correlation_context(request: Request, call_next):
    correlation_id = request.headers.get("X-Correlation-ID")
    if not correlation_id or len(correlation_id) > 64 or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for ch in correlation_id):
        correlation_id = uuid.uuid4().hex
    request.state.correlation_id = correlation_id
    try:
        response = await call_next(request)
    except Exception:
        logger.exception("Unhandled request failure correlation_id=%s method=%s path=%s", correlation_id, request.method, request.url.path)
        response = JSONResponse(status_code=500, content={"detail": "Request could not be completed", "correlation_id": correlation_id})
    response.headers["X-Correlation-ID"] = correlation_id
    return response


# CORS Middleware Configuration
# Allows React frontend (e.g. running on Vite dev server port 5173) to consume APIs
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.DASHBOARD_ORIGINS),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "X-CSRF-Token", "X-Device-ID", "X-Device-Timestamp", "X-Device-Nonce", "X-Device-Signature"],
)

# Register API routers with '/api' prefix
app.include_router(auth.router, prefix="/api")
app.include_router(iam.router, prefix="/api")
app.include_router(self_enroll.router, prefix="/api")
app.include_router(embeddings.router, prefix="/api")
app.include_router(rag.router, prefix="/api")
app.include_router(infrastructure.router, prefix="/api")
app.include_router(surveillance.router, prefix="/api")
app.include_router(academics.router, prefix="/api")
app.include_router(references.router, prefix="/api")
app.include_router(downstream_sync.router, prefix="/api")
app.include_router(upstream_sync.router, prefix="/api")

# Edge authentication: issues user JWTs after face recognition
app.include_router(edge_auth_router, prefix="/api")

# RAG Chatbot endpoints – available to edge devices and admin UI
app.include_router(chatbot_router, prefix="/api")

# Native Campus Mapping, Navigation, Kiosk & Notification endpoints
app.include_router(mapping_router, prefix="/api/mapping")
app.include_router(mapping_router, prefix="/api/mapping-notification", include_in_schema=False)
app.include_router(mapping_public_router, include_in_schema=False)

# Mapping & Floorplan AI Computer Vision microservice endpoints (/api/v1/wall-detection, /api/v1/analyze/floorplan)
try:
    from src.api.router import api_router as ai_api_router
    app.include_router(ai_api_router, dependencies=[Depends(verify_system_admin)])
except Exception as exc:
    logger.warning("Mapping AI services router could not be mounted: %s", exc)


# Redirect root to /dashboard/
@app.get("/")
def redirect_to_dashboard():
    return RedirectResponse(url="/dashboard/")

# Mount only the built Vite dashboard assets (legacy un-bundled static files removed)
static_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
vite_dir = os.path.join(static_dir, "vite")
vite_index_path = os.path.join(vite_dir, "index.html")
os.makedirs(vite_dir, exist_ok=True)

@app.get("/dashboard", include_in_schema=False)
@app.get("/dashboard/", include_in_schema=False)
@app.get("/dashboard/{full_path:path}", include_in_schema=False)
@app.get("/enroll", include_in_schema=False)
@app.get("/enroll/", include_in_schema=False)
@app.get("/enroll/{full_path:path}", include_in_schema=False)
def dashboard_spa_fallback(full_path: str = ""):
    if os.path.isfile(vite_index_path):
        return FileResponse(vite_index_path)
    return PlainTextResponse("Dashboard build not found. Run 'npm run build' in cloud/dashboard/frontend.", status_code=503)

# Only the built Vite dashboard assets are served here. Private uploads are stored
# under settings.PRIVATE_STORAGE_ROOT and have authenticated download routes.
app.mount("/static/vite", StaticFiles(directory=vite_dir), name="static-vite-assets")

@app.get("/health", tags=["Health"])
@app.get("/api/health", tags=["Health"])
def health_check():
    return {"status": "healthy", "service": "Smart Campus Dashboard & AI API"}


@app.get("/api/health/ready", tags=["Health"])
def readiness_check():
    try:
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
        return {"status": "ready", "database": "ok"}
    except Exception:
        logger.exception("Readiness check failed: database unreachable")
        return JSONResponse(status_code=503, content={"status": "unready", "database": "error"})
