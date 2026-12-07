import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.device_auth import canonical_request, sign_request
from app.core.config import Settings


def test_device_signature_binds_body_path_and_query():
    signature = sign_request("device-secret", "POST", "/api/sync/upstream/logs", "a=1", "1", "n" * 16, b"body")
    assert signature != sign_request("device-secret", "POST", "/api/sync/upstream/logs", "a=1", "1", "n" * 16, b"changed")
    assert canonical_request("POST", "/a", "", "1", "n" * 16, b"") != canonical_request("POST", "/b", "", "1", "n" * 16, b"")


def test_jwt_secret_has_no_default_fallback(monkeypatch):
    settings = Settings()
    settings.JWT_SECRET = ""
    try:
        settings.validate_security()
    except RuntimeError as exc:
        assert "JWT_SECRET" in str(exc)
    else:
        raise AssertionError("missing JWT_SECRET must fail validation")


def test_ai_floorplan_endpoints_require_admin_auth(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app

    client = TestClient(app)
    dummy_file = {"file": ("floor.png", b"fake-png-bytes", "image/png")}

    resp_wall = client.post("/api/v1/wall-detection", files=dummy_file)
    assert resp_wall.status_code == 401

    resp_analyze = client.post("/api/v1/analyze/floorplan", files=dummy_file)
    assert resp_analyze.status_code == 401


def test_readiness_and_csrf_error_include_security_and_correlation_headers():
    from fastapi.testclient import TestClient
    from app.main import app

    client = TestClient(app)

    ready_resp = client.get("/api/health/ready")
    assert ready_resp.status_code in {200, 503}
    assert "X-Correlation-ID" in ready_resp.headers
    assert ready_resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert ready_resp.headers.get("X-Frame-Options") == "SAMEORIGIN"

    # A mutating request carrying an auth cookie without X-CSRF-Token should be 403
    # AND still carry correlation + security headers.
    csrf_resp = client.post(
        "/api/auth/logout",
        cookies={"access_token": "dummy-cookie-value"},
    )
    assert csrf_resp.status_code == 403
    assert "X-Correlation-ID" in csrf_resp.headers
    assert csrf_resp.headers.get("X-Content-Type-Options") == "nosniff"
