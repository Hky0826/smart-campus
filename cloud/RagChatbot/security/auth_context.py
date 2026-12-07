"""Single trusted JWT/session/user context resolver for text and audio."""

from __future__ import annotations

import datetime as dt
import hashlib
from typing import Optional

import jwt as pyjwt
from fastapi import HTTPException, status
from sqlalchemy.orm import Session, joinedload, selectinload

from RagChatbot.config import rag_settings
from RagChatbot.personalisation.schemas import AuthenticatedChatContext


def _decode_jwt(token: str) -> dict:
    try:
        return pyjwt.decode(token, rag_settings.JWT_SECRET, algorithms=[rag_settings.JWT_ALGORITHM])
    except pyjwt.ExpiredSignatureError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="JWT token has expired. Please re-authenticate.") from exc
    except pyjwt.PyJWTError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid authentication token.") from exc


def _resolve_user_session_with_user(token: str, db: Session, *, load_profiles: bool = False) -> tuple[dict, int, object, object]:
    """Resolve edge and dashboard JWTs through one user/session check, returning the active User."""
    from app.models.models import Admin, JWTSession, User

    payload = _decode_jwt(token)
    raw_user_id = payload.get("user_id")
    # Keep already-issued dashboard tokens usable until they expire.
    if raw_user_id is None and payload.get("admin_type") is not None:
        admin = db.query(Admin).filter_by(admin_id=str(payload.get("sub"))).first()
        raw_user_id = admin.user_id if admin else None
    if raw_user_id is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token payload missing user_id. Please re-authenticate.")
    try:
        user_id = int(raw_user_id)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid user identity in authentication token.") from exc

    jti = payload.get("jti")
    session_uuid = payload.get("session_id")
    if not jti or not session_uuid or not payload.get("iat") or not payload.get("principal_type"):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token is missing standardized session claims.")
    session = db.query(JWTSession).filter_by(jti=jti, session_uuid=session_uuid, is_revoked=False).first()
    now_utc = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    if not session:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session not found or has been revoked.")
    if session.expires_at and session.expires_at.replace(tzinfo=None) < now_utc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session has expired. Please re-authenticate.")
    if int(session.user_id) != user_id or session.principal_type not in {"USER", "ADMIN"}:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication session does not match the token user.")

    user_query = db.query(User)
    if load_profiles and hasattr(user_query, "options"):
        user_query = user_query.options(
            selectinload(User.roles),
            joinedload(User.student),
            joinedload(User.lecturer),
            joinedload(User.staff),
            joinedload(User.visitor),
            joinedload(User.admin),
        )
    user = user_query.filter_by(user_id=user_id, is_active=True).first()
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User is inactive or unavailable. Please re-authenticate.")
    return payload, user_id, session, user


def resolve_user_session(token: str, db: Session) -> tuple[dict, int, object]:
    """Resolve edge and dashboard JWTs through one user/session check."""
    payload, user_id, session, _user = _resolve_user_session_with_user(token, db, load_profiles=False)
    return payload, user_id, session


_DEFAULT_RESOLVE_USER_SESSION = resolve_user_session


def resolve_auth_context(
    token: Optional[str],
    db: Session,
    *,
    requested_device_id: Optional[str] = None,
) -> AuthenticatedChatContext:
    """Resolve identity from verified token and active DB session only."""
    if not token:
        return AuthenticatedChatContext(
            user_id=None,
            session_id=None,
            roles=("VISITOR",),
            authenticated=False,
            reason="anonymous",
        )
    from app.models.models import Device, User
    # If resolve_user_session has not been monkeypatched in tests, load User+profiles
    # in one eager query instead of querying User twice.
    if resolve_user_session is _DEFAULT_RESOLVE_USER_SESSION:
        payload, user_id, session, user = _resolve_user_session_with_user(token, db, load_profiles=True)
    else:
        payload, user_id, session = resolve_user_session(token, db)
        user_query = db.query(User)
        if hasattr(user_query, "options"):
            user_query = user_query.options(
                selectinload(User.roles),
                joinedload(User.student),
                joinedload(User.lecturer),
                joinedload(User.staff),
                joinedload(User.visitor),
                joinedload(User.admin),
            )
        user = user_query.filter_by(user_id=user_id, is_active=True).first()
    trusted_device = None
    if session.device_id:
        device_query = db.query(Device)
        if hasattr(device_query, "options"):
            device_query = device_query.options(joinedload(Device.node))
        trusted_device = (
            device_query
            .filter(Device.device_id == session.device_id, Device.is_active.is_(True))
            .first()
        )
    if requested_device_id is not None and requested_device_id != session.device_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Request device_id does not match the authenticated session device.",
        )
    role_names = {str(role.role_name).upper() for role in (user.roles or [])}

    # A linked identity profile is also an authoritative indication of the
    # user's applicable personal capability. This matters for accounts such
    # as administrators who also have a student or lecturer profile: the
    # personalisation layer must receive the complete role set instead of
    # relying on a single primary role assignment.
    if getattr(user, "student", None) is not None:
        role_names.add("STUDENT")
    if getattr(user, "lecturer", None) is not None:
        role_names.add("LECTURER")
    if getattr(user, "staff", None) is not None:
        role_names.add("STAFF")
    if getattr(user, "visitor", None) is not None:
        role_names.add("VISITOR")
    if getattr(user, "admin", None) is not None:
        role_names.add("ADMIN")
    roles = tuple(sorted(role_names))

    student_obj = getattr(user, "student", None)
    lecturer_obj = getattr(user, "lecturer", None)
    staff_obj = getattr(user, "staff", None)
    visitor_obj = getattr(user, "visitor", None)
    admin_obj = getattr(user, "admin", None)

    student_id = getattr(student_obj, "student_id", None)
    lecturer_id = getattr(lecturer_obj, "lecturer_id", None)
    staff_id = getattr(staff_obj, "staff_id", None)
    visitor_id = getattr(visitor_obj, "visitor_id", None) or getattr(visitor_obj, "id_number", None)
    admin_id = getattr(admin_obj, "admin_id", None)
    admin_type = getattr(admin_obj, "admin_type", None)

    program = getattr(student_obj, "program", None)
    faculty = getattr(student_obj, "faculty", None) or getattr(lecturer_obj, "faculty", None)
    department = getattr(staff_obj, "department", None) or getattr(admin_obj, "department", None)
    position_desc = getattr(lecturer_obj, "Position_desc", None) or getattr(staff_obj, "Position_desc", None)
    organization = getattr(visitor_obj, "organization", None)

    full_name = getattr(user, "full_name", None) or getattr(user, "name", None)
    given_name = getattr(user, "given_name", None)

    return AuthenticatedChatContext(
        user_id=user_id,
        session_id=int(session.session_id),
        roles=roles,
        student_id=student_id,
        lecturer_id=lecturer_id,
        staff_id=staff_id,
        visitor_id=visitor_id,
        admin_id=admin_id,
        admin_type=admin_type,
        program=program,
        faculty=faculty,
        department=department,
        position_desc=position_desc,
        organization=organization,
        device_id=getattr(session, "device_id", None),
        device_node_id=getattr(trusted_device, "node_id", None),
        device_label=getattr(getattr(trusted_device, "node", None), "room_label", None),
        given_name=given_name,
        full_name=full_name,
        authenticated=True,
    )
