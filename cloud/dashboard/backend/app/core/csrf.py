from __future__ import annotations

import hmac
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from app.core.config import settings


class CSRFMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        has_auth_cookie = bool(
            request.cookies.get(settings.ACCESS_COOKIE_NAME)
            or request.cookies.get(settings.PORTAL_ACCESS_COOKIE_NAME)
        )
        if request.method not in {"GET", "HEAD", "OPTIONS"} and has_auth_cookie:
            expected = request.cookies.get(settings.CSRF_COOKIE_NAME)
            supplied = request.headers.get("X-CSRF-Token")
            if not expected or not supplied or not hmac.compare_digest(expected, supplied):
                return JSONResponse({"detail": "CSRF validation failed"}, status_code=403)
        return await call_next(request)
