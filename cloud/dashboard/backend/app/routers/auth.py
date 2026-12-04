from fastapi import APIRouter, Depends, Form, HTTPException, status, Request, Response
from sqlalchemy.orm import Session
from datetime import datetime, timedelta
import jwt
import uuid
import logging
import hashlib

from app.core.database import get_db
from app.core.config import settings
from app.core.security import (
    verify_password, 
    create_access_token, 
    get_sha256_hash, 
    get_current_admin,
    oauth2_scheme,
    get_password_hash,
    validate_strong_password,
    issue_password_reset_token,
)
from app.core.rate_limit import client_ip, ensure_login_allowed, record_failed_login, clear_failed_logins
from app.core.security_headers import new_csrf_token
from app.models.models import Admin, User, JWTSession, AuthenticationLog
from app.schemas.schemas import LoginRequest, Token, AdminResponse
from app.schemas import schemas

router = APIRouter(prefix="/auth", tags=["Authentication"])
logger = logging.getLogger(__name__)

from fastapi.responses import RedirectResponse
from sqlalchemy import func
from urllib.parse import urlencode, urlparse
import base64
import hmac
import requests
import secrets
from app.core.rate_limit import enforce_limit

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_STATE_TTL_SECONDS = 300


def _issue_admin_session(admin: Admin, response: Response, db: Session) -> datetime:
    """Create a persistent JWTSession and set HttpOnly access + CSRF cookies.

    Cookie max_age includes SESSION_EXTEND_GRACE_MINUTES beyond the JWT exp so
    the browser still presents the signed cookie to POST /api/auth/extend after
    normal expiry, while all regular endpoints strictly enforce JWT exp and
    JWTSession.expires_at.
    """
    access_token_expires = timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    session_uuid = uuid.uuid4().hex
    jti = uuid.uuid4().hex
    expires_at = datetime.utcnow() + access_token_expires

    session = JWTSession(
        user_id=admin.user_id,
        token_hash="pending",
        issued_at=datetime.utcnow(),
        expires_at=expires_at,
        is_revoked=False,
        session_uuid=session_uuid,
        jti=jti,
        principal_type="ADMIN",
    )
    db.add(session)
    db.flush()
    access_token = create_access_token(
        data={
            "sub": str(admin.admin_id),
            "user_id": admin.user_id,
            "admin_type": admin.admin_type,
            "principal_type": "ADMIN",
        },
        expires_delta=access_token_expires,
        session_uuid=session_uuid,
        jti=jti,
    )
    session.token_hash = get_sha256_hash(access_token)
    db.commit()
    cookie_max_age = int(
        (settings.ACCESS_TOKEN_EXPIRE_MINUTES + max(0, settings.SESSION_EXTEND_GRACE_MINUTES)) * 60
    )
    response.set_cookie(
        settings.ACCESS_COOKIE_NAME,
        access_token,
        httponly=True,
        secure=settings.COOKIE_SECURE,
        samesite="lax",
        max_age=cookie_max_age,
        path="/",
    )
    response.set_cookie(
        settings.CSRF_COOKIE_NAME,
        new_csrf_token(),
        httponly=False,
        secure=settings.COOKIE_SECURE,
        samesite="lax",
        max_age=cookie_max_age,
        path="/",
    )
    return expires_at


def _issue_portal_session(user: User, response: Response, db: Session) -> None:
    """Create a scoped USER_PORTAL JWTSession and set HttpOnly portal + CSRF cookies."""
    access_token_expires = timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    session_uuid = uuid.uuid4().hex
    jti = uuid.uuid4().hex
    expires_at = datetime.utcnow() + access_token_expires

    session = JWTSession(
        user_id=user.user_id,
        token_hash="pending",
        issued_at=datetime.utcnow(),
        expires_at=expires_at,
        is_revoked=False,
        session_uuid=session_uuid,
        jti=jti,
        principal_type="USER_PORTAL",
    )
    db.add(session)
    db.flush()
    access_token = create_access_token(
        data={
            "sub": str(user.user_id),
            "user_id": user.user_id,
            "email": user.email,
            "principal_type": "USER_PORTAL",
        },
        expires_delta=access_token_expires,
        session_uuid=session_uuid,
        jti=jti,
    )
    session.token_hash = get_sha256_hash(access_token)
    db.commit()
    max_age = int(access_token_expires.total_seconds())
    response.set_cookie(
        settings.PORTAL_ACCESS_COOKIE_NAME,
        access_token,
        httponly=True,
        secure=settings.COOKIE_SECURE,
        samesite="lax",
        max_age=max_age,
        path="/",
    )
    response.set_cookie(
        settings.CSRF_COOKIE_NAME,
        new_csrf_token(),
        httponly=False,
        secure=settings.COOKIE_SECURE,
        samesite="lax",
        max_age=max_age,
        path="/",
    )


def _domain_matches_allowed(domain: str, allowed_domains: tuple[str, ...]) -> bool:
    if not allowed_domains:
        return True
    normalized = (domain or "").strip().lower().lstrip("@")
    if not normalized:
        return False
    return any(normalized == allowed or normalized.endswith(f".{allowed}") for allowed in allowed_domains)


def _resolve_return_origin(request: Request, explicit_origin: str | None = None) -> str:
    allowed = {origin.rstrip("/") for origin in settings.DASHBOARD_ORIGINS}
    candidates = []
    if explicit_origin:
        candidates.append(explicit_origin.strip())
    referer = request.headers.get("Referer") or request.headers.get("Origin")
    if referer:
        parsed = urlparse(referer)
        if parsed.scheme and parsed.netloc:
            candidates.append(f"{parsed.scheme}://{parsed.netloc}")
    for candidate in candidates:
        cleaned = candidate.rstrip("/")
        if cleaned in allowed:
            return cleaned
    return ""


def _sso_redirect_url(return_origin: str, path: str, error_code: str | None = None) -> str:
    base = f"{return_origin}{path}" if return_origin else path
    if error_code:
        return f"{base}?{urlencode({'sso_error': error_code})}"
    return base


def _exchange_google_code(code: str, code_verifier: str, redirect_uri: str) -> dict:
    resp = requests.post(
        GOOGLE_TOKEN_URL,
        data={
            "code": code,
            "client_id": settings.GOOGLE_CLIENT_ID,
            "client_secret": settings.GOOGLE_CLIENT_SECRET,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
            "code_verifier": code_verifier,
        },
        timeout=10,
    )
    if resp.status_code != 200:
        logger.warning("google_token_exchange_failed status=%s", resp.status_code)
        raise ValueError("Google token exchange failed")
    return resp.json()


def _verify_google_id_token(raw_id_token: str) -> dict:
    from google.oauth2 import id_token as google_id_token
    from google.auth.transport import requests as google_auth_requests

    return google_id_token.verify_oauth2_token(
        raw_id_token,
        google_auth_requests.Request(),
        settings.GOOGLE_CLIENT_ID,
    )


@router.get("/google/config")
def google_sso_config():
    """Public metadata so the login page knows whether Google SSO is enabled."""
    return {
        "enabled": settings.GOOGLE_SSO_ENABLED,
        "allowed_domains": list(settings.GOOGLE_ALLOWED_DOMAINS),
    }


def _resolve_google_redirect_uri(request: Request, return_origin: str) -> str:
    """Resolve the OAuth callback URI, supporting both local dev and HTTPS tunnels.

    When a request arrives through an allowed non-local origin (such as a VS Code
    Dev Tunnel or reverse-proxied public domain), use that origin's callback URL so
    Google redirects back to the same host and preserves the OAuth state cookie.
    """
    allowed = {origin.rstrip("/") for origin in settings.DASHBOARD_ORIGINS}

    forwarded_host = (request.headers.get("X-Forwarded-Host") or "").split(",")[0].strip()
    forwarded_proto = (request.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    host_header = (request.headers.get("Host") or "").strip()

    candidates: list[str] = []
    if forwarded_host:
        proto = forwarded_proto or "https"
        candidates.append(f"{proto}://{forwarded_host}")
    if host_header:
        proto = forwarded_proto or request.url.scheme or "http"
        candidates.append(f"{proto}://{host_header}")
    if return_origin:
        candidates.append(return_origin)

    for candidate in candidates:
        cleaned = candidate.rstrip("/")
        parsed = urlparse(cleaned)
        if cleaned in allowed and parsed.hostname not in {"localhost", "127.0.0.1"}:
            return f"{cleaned}/api/auth/google/callback"

    return settings.GOOGLE_REDIRECT_URI or str(request.url_for("google_callback"))


@router.get("/google/login")
def google_login(request: Request, origin: str | None = None, flow: str = "admin"):
    if not settings.GOOGLE_SSO_ENABLED:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Google SSO is not configured on this server",
        )

    normalized_flow = "portal" if (flow or "").strip().lower() == "portal" else "admin"
    settings.validate_security()
    return_origin = _resolve_return_origin(request, origin)
    redirect_uri = _resolve_google_redirect_uri(request, return_origin)

    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    code_verifier = secrets.token_urlsafe(64)
    code_challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )

    now = datetime.utcnow()
    state_cookie_token = jwt.encode(
        {
            "state": state,
            "nonce": nonce,
            "code_verifier": code_verifier,
            "redirect_uri": redirect_uri,
            "return_origin": return_origin,
            "flow": normalized_flow,
            "iat": now,
            "exp": now + timedelta(seconds=GOOGLE_STATE_TTL_SECONDS),
        },
        settings.JWT_SECRET,
        algorithm=settings.JWT_ALGORITHM,
    )

    params = {
        "client_id": settings.GOOGLE_CLIENT_ID,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "nonce": nonce,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    if len(settings.GOOGLE_ALLOWED_DOMAINS) == 1:
        params["hd"] = settings.GOOGLE_ALLOWED_DOMAINS[0]

    response = RedirectResponse(url=f"{GOOGLE_AUTH_URL}?{urlencode(params)}", status_code=status.HTTP_302_FOUND)
    response.set_cookie(
        settings.GOOGLE_OAUTH_STATE_COOKIE_NAME,
        state_cookie_token,
        httponly=True,
        secure=settings.COOKIE_SECURE,
        samesite="lax",
        max_age=GOOGLE_STATE_TTL_SECONDS,
        path="/api/auth/google",
    )
    return response


@router.get("/google/callback", name="google_callback")
def google_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    db: Session = Depends(get_db),
):
    ip_address = client_ip(request, settings.TRUSTED_PROXY_IPS)
    enforce_limit(f"google-sso:{ip_address}", 30, 900)

    def _error_redirect(error_code: str, return_origin: str = "", flow: str = "admin") -> RedirectResponse:
        error_path = "/enroll" if flow == "portal" else "/"
        resp = RedirectResponse(
            url=_sso_redirect_url(return_origin, error_path, error_code=error_code),
            status_code=status.HTTP_302_FOUND,
        )
        resp.delete_cookie(settings.GOOGLE_OAUTH_STATE_COOKIE_NAME, path="/api/auth/google")
        return resp

    if not settings.GOOGLE_SSO_ENABLED:
        return _error_redirect("sso_disabled")

    raw_state_cookie = request.cookies.get(settings.GOOGLE_OAUTH_STATE_COOKIE_NAME)
    if not raw_state_cookie:
        return _error_redirect("invalid_state")

    try:
        settings.validate_security()
        state_payload = jwt.decode(
            raw_state_cookie,
            settings.JWT_SECRET,
            algorithms=[settings.JWT_ALGORITHM],
        )
    except jwt.PyJWTError:
        return _error_redirect("invalid_state")

    return_origin = str(state_payload.get("return_origin") or "")
    flow = "portal" if str(state_payload.get("flow") or "") == "portal" else "admin"
    if error:
        logger.warning("google_sso_provider_error error=%s", error)
        return _error_redirect("access_denied" if error == "access_denied" else "oauth_failed", return_origin, flow)

    expected_state = str(state_payload.get("state") or "")
    expected_nonce = str(state_payload.get("nonce") or "")
    code_verifier = str(state_payload.get("code_verifier") or "")
    redirect_uri = str(state_payload.get("redirect_uri") or "")

    if not code or not state or not expected_state or not hmac.compare_digest(state, expected_state):
        return _error_redirect("invalid_state", return_origin, flow)

    try:
        token_data = _exchange_google_code(code, code_verifier, redirect_uri)
        raw_id_token = token_data.get("id_token")
        if not raw_id_token:
            return _error_redirect("oauth_failed", return_origin, flow)
        claims = _verify_google_id_token(raw_id_token)
    except Exception as exc:
        logger.warning("google_sso_verification_failed error=%s", exc.__class__.__name__)
        return _error_redirect("oauth_failed", return_origin, flow)

    if claims.get("iss") not in {"accounts.google.com", "https://accounts.google.com"}:
        return _error_redirect("oauth_failed", return_origin, flow)

    token_nonce = str(claims.get("nonce") or "")
    if not expected_nonce or not token_nonce or not hmac.compare_digest(token_nonce, expected_nonce):
        return _error_redirect("invalid_state", return_origin, flow)

    if claims.get("email_verified") is not True:
        return _error_redirect("email_unverified", return_origin, flow)

    email = str(claims.get("email") or "").strip().lower()
    if "@" not in email:
        return _error_redirect("oauth_failed", return_origin, flow)

    email_domain = email.rsplit("@", 1)[-1]
    hosted_domain = str(claims.get("hd") or "").strip().lower()
    if settings.GOOGLE_ALLOWED_DOMAINS:
        if not _domain_matches_allowed(email_domain, settings.GOOGLE_ALLOWED_DOMAINS) or not (
            hosted_domain and _domain_matches_allowed(hosted_domain, settings.GOOGLE_ALLOWED_DOMAINS)
        ):
            logger.warning(
                "google_sso_domain_rejected email_domain=%s hd=%s",
                email_domain,
                hosted_domain or "<none>",
            )
            return _error_redirect("domain_not_allowed", return_origin, flow)

    if flow == "portal":
        user = db.query(User).filter(func.lower(User.email) == email).first()
        if not user:
            logger.warning(
                "google_sso_portal_user_not_found account_hash=%s",
                hashlib.sha256(email.encode()).hexdigest()[:16],
            )
            return _error_redirect("not_registered", return_origin, flow)
        if not user.is_active:
            return _error_redirect("account_inactive", return_origin, flow)

        response = RedirectResponse(
            url=_sso_redirect_url(return_origin, "/enroll"),
            status_code=status.HTTP_302_FOUND,
        )
        response.delete_cookie(settings.GOOGLE_OAUTH_STATE_COOKIE_NAME, path="/api/auth/google")
        _issue_portal_session(user, response, db)
        return response

    admin = (
        db.query(Admin)
        .join(User, Admin.user_id == User.user_id)
        .filter(func.lower(User.email) == email)
        .first()
    )
    if not admin:
        logger.warning(
            "google_sso_not_admin account_hash=%s",
            hashlib.sha256(email.encode()).hexdigest()[:16],
        )
        return _error_redirect("not_registered", return_origin, flow)

    if not admin.user.is_active:
        return _error_redirect("account_inactive", return_origin, flow)

    response = RedirectResponse(
        url=_sso_redirect_url(return_origin, "/dashboard/overview"),
        status_code=status.HTTP_302_FOUND,
    )
    response.delete_cookie(settings.GOOGLE_OAUTH_STATE_COOKIE_NAME, path="/api/auth/google")
    _issue_admin_session(admin, response, db)
    return response

@router.post("/login", response_model=Token)
def login(
    request: Request,
    response: Response,
    email: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db)
):
    ip_address = client_ip(request, settings.TRUSTED_PROXY_IPS)
    login_key = f"{ip_address}:{email.strip().lower()}"
    ensure_login_allowed(login_key)
    
    # Locate admin by email (which is on the users table)
    admin = db.query(Admin).join(User, Admin.user_id == User.user_id).filter(
        User.email == email
    ).first()
    
    if not admin or not verify_password(password, admin.Password_hash):
        record_failed_login(login_key)
        logger.warning("failed_login ip_hash=%s account_hash=%s", hashlib.sha256(ip_address.encode()).hexdigest()[:16], hashlib.sha256(email.strip().lower().encode()).hexdigest()[:16])
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
        
    if not admin.user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin account is deactivated"
        )
        
    # Successful Login
    _issue_admin_session(admin, response, db)
    clear_failed_logins(login_key)
    
    return {
        "access_token": None,
        "token_type": "bearer",
        "admin_type": admin.admin_type,
        "email": admin.user.email,
        "full_name": admin.user.full_name,
        "admin_id": admin.admin_id,
        "must_change_password": bool(admin.must_change_password),
    }

@router.post("/login-json", response_model=Token)
def login_json(
    request: Request,
    response: Response,
    login_data: LoginRequest,
    db: Session = Depends(get_db)
):
    ip_address = client_ip(request, settings.TRUSTED_PROXY_IPS)
    login_key = f"{ip_address}:{login_data.email.strip().lower()}"
    ensure_login_allowed(login_key)
    
    admin = db.query(Admin).join(User, Admin.user_id == User.user_id).filter(
        User.email == login_data.email
    ).first()
    
    if not admin or not verify_password(login_data.password, admin.Password_hash):
        record_failed_login(login_key)
        logger.warning("failed_login ip_hash=%s account_hash=%s", hashlib.sha256(ip_address.encode()).hexdigest()[:16], hashlib.sha256(login_data.email.strip().lower().encode()).hexdigest()[:16])
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password"
        )
        
    if not admin.user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin account is deactivated"
        )
        
    _issue_admin_session(admin, response, db)
    clear_failed_logins(login_key)
    
    return {
        "access_token": None,
        "token_type": "bearer",
        "admin_type": admin.admin_type,
        "email": admin.user.email,
        "full_name": admin.user.full_name,
        "admin_id": admin.admin_id,
        "must_change_password": bool(admin.must_change_password),
    }

@router.post("/logout")
def logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db)
):
    token = request.cookies.get(settings.ACCESS_COOKIE_NAME)
    if not token:
        auth = request.headers.get("Authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else None
    if not token:
        return {"detail": "Successfully logged out"}
    token_hash = get_sha256_hash(token)
    session = db.query(JWTSession).filter_by(token_hash=token_hash).first()
    if session:
        session.is_revoked = True
        db.commit()
    response.delete_cookie(settings.ACCESS_COOKIE_NAME, path="/")
    response.delete_cookie(settings.CSRF_COOKIE_NAME, path="/")
    return {"detail": "Successfully logged out"}

@router.get("/me", response_model=AdminResponse)
def get_me(current_admin: Admin = Depends(get_current_admin)):
    return current_admin


@router.get("/session")
def get_session_status(
    request: Request,
    db: Session = Depends(get_db),
):
    """Return current admin session expiry and whether it can still be extended."""
    token = request.cookies.get(settings.ACCESS_COOKIE_NAME)
    if not token:
        auth = request.headers.get("Authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else None
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="No active session")

    try:
        settings.validate_security()
        payload = jwt.decode(
            token,
            settings.JWT_SECRET,
            algorithms=[settings.JWT_ALGORITHM],
            options={"verify_exp": False},
        )
        admin_id = str(payload.get("sub")) if payload.get("sub") is not None else ""
        jti = payload.get("jti")
        session_uuid = payload.get("session_id")
        if not admin_id or not jti or not session_uuid or payload.get("principal_type") != "ADMIN":
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid session token")
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid session token") from exc

    session = db.query(JWTSession).filter_by(jti=jti, session_uuid=session_uuid, is_revoked=False).first()
    if session is None:
        session = db.query(JWTSession).filter_by(token_hash=get_sha256_hash(token), is_revoked=False).first()
    if not session:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session has been logged out")

    now = datetime.utcnow()
    grace_deadline = session.expires_at + timedelta(minutes=max(0, settings.SESSION_EXTEND_GRACE_MINUTES))
    expired = session.expires_at <= now
    can_extend = now <= grace_deadline
    return {
        "expired": expired,
        "can_extend": can_extend,
        "expires_at": session.expires_at.isoformat() + "Z",
        "expires_in_seconds": max(0, int((session.expires_at - now).total_seconds())),
        "grace_expires_at": grace_deadline.isoformat() + "Z",
    }


@router.post("/extend")
def extend_admin_session(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    """Extend an active or recently-expired admin session within SESSION_EXTEND_GRACE_MINUTES.

    Explicitly revoked sessions (logout, password change, admin revocation) cannot
    be extended. On success, the prior session is rotated (revoked) and fresh
    HttpOnly access + CSRF cookies are issued.
    """
    token = request.cookies.get(settings.ACCESS_COOKIE_NAME)
    if not token:
        auth = request.headers.get("Authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else None
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="No session cookie available to extend. Please sign in again.",
        )

    try:
        settings.validate_security()
        payload = jwt.decode(
            token,
            settings.JWT_SECRET,
            algorithms=[settings.JWT_ALGORITHM],
            options={"verify_exp": False},
        )
        admin_id = str(payload.get("sub")) if payload.get("sub") is not None else ""
        jti = payload.get("jti")
        session_uuid = payload.get("session_id")
        if not admin_id or not jti or not session_uuid or payload.get("principal_type") != "ADMIN":
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid session token. Please sign in again.",
            )
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid session token. Please sign in again.",
        ) from exc

    token_hash = get_sha256_hash(token)
    session = db.query(JWTSession).filter_by(jti=jti, session_uuid=session_uuid, is_revoked=False).first()
    if session is None:
        session = db.query(JWTSession).filter_by(token_hash=token_hash, is_revoked=False).first()
    if not session:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session has been logged out or revoked. Please sign in again.",
        )

    now = datetime.utcnow()
    grace_deadline = session.expires_at + timedelta(minutes=max(0, settings.SESSION_EXTEND_GRACE_MINUTES))
    if now > grace_deadline:
        session.is_revoked = True
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session extension window has expired. Please sign in again.",
        )

    admin = db.query(Admin).filter_by(admin_id=admin_id).first()
    if not admin or session.user_id != admin.user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Could not validate admin account. Please sign in again.",
        )
    if not admin.user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin account is deactivated",
        )

    # Rotate: revoke the old session so its token cannot be replayed, then issue a fresh one.
    session.is_revoked = True
    new_expires_at = _issue_admin_session(admin, response, db)
    return {
        "extended": True,
        "expires_at": new_expires_at.isoformat() + "Z",
        "expires_in_seconds": int(settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60),
        "admin_id": admin.admin_id,
        "admin_type": admin.admin_type,
        "email": admin.user.email,
        "full_name": admin.user.full_name,
        "user_id": admin.user_id,
    }


@router.post("/password/change")
def change_password(
    body: dict,
    current_admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """Change a password and revoke every prior session for the account."""
    try:
        password = validate_strong_password(body.get("password", ""), name_parts=(current_admin.user.given_name, current_admin.user.family_name, current_admin.user.email))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Password does not meet security requirements") from exc
    current_admin.password_hash = get_password_hash(password)
    current_admin.must_change_password = False
    current_admin.reset_token_hash = None
    current_admin.reset_token_expires_at = None
    for session in current_admin.user.sessions:
        session.is_revoked = True
    db.commit()
    return {"detail": "Password changed; sign in again"}


@router.post("/password-reset/request")
def request_password_reset(body: schemas.PasswordResetRequest, request: Request, db: Session = Depends(get_db)):
    """Always return the same response; delivery is handled out of band."""
    from app.core.rate_limit import enforce_limit
    enforce_limit(f"password-reset:{client_ip(request, settings.TRUSTED_PROXY_IPS)}", 5, 900)
    admin = db.query(Admin).join(User, Admin.user_id == User.user_id).filter(User.email == str(body.email)).first()
    if admin and admin.user.is_active:
        issue_password_reset_token(admin, db)
        db.commit()
        logger.info("password_reset_requested account_hash=%s", hashlib.sha256(str(body.email).encode()).hexdigest()[:16])
    return {"detail": "If the account exists, reset instructions will be sent"}


@router.post("/password-reset/confirm")
def confirm_password_reset(body: schemas.PasswordResetConfirm, db: Session = Depends(get_db)):
    token_hash = hashlib.sha256(body.token.encode()).hexdigest()
    admin = db.query(Admin).filter(Admin.reset_token_hash == token_hash).first()
    if not admin or not admin.reset_token_expires_at or admin.reset_token_expires_at <= datetime.utcnow():
        raise HTTPException(status_code=400, detail="Reset token is invalid or expired")
    try:
        password = validate_strong_password(body.password, name_parts=(admin.user.given_name, admin.user.family_name, admin.user.email))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Password does not meet security requirements") from exc
    admin.password_hash = get_password_hash(password)
    admin.must_change_password = False
    admin.reset_token_hash = None
    admin.reset_token_expires_at = None
    for session in admin.user.sessions:
        session.is_revoked = True
    db.commit()
    return {"detail": "Password reset successful; sign in again"}
