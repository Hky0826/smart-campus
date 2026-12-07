import hashlib
import uuid
from datetime import datetime, timedelta, timezone
import jwt
import bcrypt
import re
import secrets
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session, joinedload
from app.core.config import settings
from app.core.database import get_db
from app.models.models import Admin, JWTSession, User

# We support OAuth2 password flow
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="api/auth/login")

def get_password_hash(password: str) -> str:
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(password.encode('utf-8'), salt).decode('utf-8')

def verify_password(plain_password: str, hashed_password: str) -> bool:
    try:
        return bcrypt.checkpw(plain_password.encode('utf-8'), hashed_password.encode('utf-8'))
    except Exception:
        return False


COMMON_PASSWORDS = {"password", "password123", "admin", "admin123", "qwerty", "welcome", "letmein", "changeme"}


def validate_strong_password(password: str, *, name_parts: tuple[str, ...] = ()) -> str:
    value = (password or "").strip()
    lowered = value.casefold()
    if len(value) < 14 or len(value) > 256:
        raise ValueError("Password must be between 14 and 256 characters")
    if lowered in COMMON_PASSWORDS or any(part and part.casefold() in lowered for part in name_parts if len(part) >= 3):
        raise ValueError("Password is too common or contains account-identifying text")
    if not re.search(r"[A-Za-z]", value) or not re.search(r"\d", value):
        raise ValueError("Password must contain letters and numbers")
    return value


def _utc_now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def issue_password_reset_token(admin, db, ttl_minutes: int = 15) -> str:
    raw = secrets.token_urlsafe(32)
    admin.reset_token_hash = hashlib.sha256(raw.encode()).hexdigest()
    admin.reset_token_expires_at = _utc_now_naive() + timedelta(minutes=ttl_minutes)
    db.flush()
    return raw

def create_access_token(data: dict, expires_delta: timedelta = None, *, session_uuid: str | None = None, jti: str | None = None) -> str:
    to_encode = data.copy()
    now = _utc_now_naive()
    if expires_delta:
        expire = now + expires_delta
    else:
        expire = now + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({
        "exp": expire,
        "iat": now,
        "jti": jti or uuid.uuid4().hex,
        "session_id": session_uuid or uuid.uuid4().hex,
        "principal_type": data.get("principal_type", "ADMIN"),
    })
    settings.validate_jwt_config()
    encoded_jwt = jwt.encode(to_encode, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)
    return encoded_jwt

def get_sha256_hash(token: str) -> str:
    return hashlib.sha256(token.encode('utf-8')).hexdigest()

def extract_request_token(request_or_ws, cookie_name: str | None = None) -> str | None:
    target_cookie = cookie_name or settings.ACCESS_COOKIE_NAME
    cookie = request_or_ws.cookies.get(target_cookie)
    if cookie:
        return cookie
    header = request_or_ws.headers.get("Authorization") or request_or_ws.headers.get("authorization") or ""
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return None

def _token_from_request(request: Request) -> str | None:
    return extract_request_token(request, settings.ACCESS_COOKIE_NAME)


def resolve_admin_session(
    token: str,
    db: Session,
    *,
    verify_exp: bool = True,
    load_admin: bool = True,
) -> tuple[str, JWTSession, Admin | None]:
    """Decode an admin JWT, resolve its active JWTSession, and optionally eager-load Admin+User.

    Raises HTTPException(401/403) when credentials are invalid, expired (if verify_exp=True),
    logged out, or deactivated.
    """
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        settings.validate_jwt_config()
        decode_kwargs = {"algorithms": [settings.JWT_ALGORITHM]}
        if not verify_exp:
            decode_kwargs["options"] = {"verify_exp": False}
        payload = jwt.decode(token, settings.JWT_SECRET, **decode_kwargs)
        admin_id: str = str(payload.get("sub")) if payload.get("sub") is not None else ""
        jti = payload.get("jti")
        session_uuid = payload.get("session_id")
        if not admin_id or not jti or not session_uuid or payload.get("principal_type") != "ADMIN":
            raise credentials_exception
    except jwt.PyJWTError:
        raise credentials_exception

    session = db.query(JWTSession).filter_by(jti=jti, session_uuid=session_uuid, is_revoked=False).first()
    # Legacy sessions are accepted only until the migration/rotation window is
    # closed; new sessions always use jti + session_uuid.
    if session is None:
        session = db.query(JWTSession).filter_by(token_hash=get_sha256_hash(token), is_revoked=False).first()
    if not session or (verify_exp and session.expires_at < _utc_now_naive()):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session has expired or has been logged out",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not load_admin:
        return admin_id, session, None

    admin = (
        db.query(Admin)
        .options(joinedload(Admin.user))
        .filter_by(admin_id=admin_id)
        .first()
    )
    if not admin or session.user_id != admin.user_id:
        raise credentials_exception
    if not admin.user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin account is deactivated")
    return admin_id, session, admin


def get_current_admin(request: Request, db: Session = Depends(get_db)) -> Admin:
    token = _token_from_request(request)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Could not validate credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )
    _admin_id, _session, admin = resolve_admin_session(token, db, verify_exp=True, load_admin=True)
    return admin

# Privilege Tier Route Guards
def verify_super_admin(admin: Admin = Depends(get_current_admin)):
    if admin.admin_type != "SUPER_ADMIN":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Unprivileged access: SUPER_ADMIN level required"
        )
    return admin

def verify_system_admin(admin: Admin = Depends(get_current_admin)):
    if admin.admin_type not in ["SUPER_ADMIN", "SYSTEM_ADMIN"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Unprivileged access: SYSTEM_ADMIN level required"
        )
    return admin

def verify_content_admin(admin: Admin = Depends(get_current_admin)):
    if admin.admin_type not in ["SUPER_ADMIN", "SYSTEM_ADMIN", "CONTENT_ADMIN"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Unprivileged access: CONTENT_ADMIN level required"
        )
    return admin


def _portal_token_from_request(request: Request) -> str | None:
    return extract_request_token(request, settings.PORTAL_ACCESS_COOKIE_NAME)


def get_current_portal_user(request: Request, db: Session = Depends(get_db)) -> User:
    """Authenticate a regular university user signed in via Google SSO to the Face ID portal."""
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Please sign in with your university Google account",
        headers={"WWW-Authenticate": "Bearer"},
    )
    token = _portal_token_from_request(request)
    if not token:
        raise credentials_exception
    try:
        settings.validate_jwt_config()
        payload = jwt.decode(token, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])
        user_id_raw = payload.get("sub")
        jti = payload.get("jti")
        session_uuid = payload.get("session_id")
        if user_id_raw is None or not jti or not session_uuid or payload.get("principal_type") != "USER_PORTAL":
            raise credentials_exception
        user_id = int(user_id_raw)
    except (jwt.PyJWTError, ValueError, TypeError):
        raise credentials_exception

    session = db.query(JWTSession).filter_by(
        jti=jti,
        session_uuid=session_uuid,
        principal_type="USER_PORTAL",
        is_revoked=False,
    ).first()
    if not session or session.expires_at < _utc_now_naive():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Your session has expired. Please sign in again.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user = db.query(User).filter_by(user_id=user_id).first()
    if not user or session.user_id != user.user_id:
        raise credentials_exception
    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Your account is deactivated")
    return user
