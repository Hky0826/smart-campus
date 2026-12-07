"""Self-service Face ID registration and biometric consent router for university users.

Users authenticate via University Google SSO (`flow=portal`), review and grant
explicit biometric consent (persisted in `biometric_consent_records`), and
register their own Face ID using the guided multi-pose live camera flow.
"""
from __future__ import annotations

import datetime
import os
from typing import Dict

import cv2
import numpy as np
from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Query, Request, Response, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.audit import record_audit
from app.core.config import settings
from app.core.database import get_db
from app.core.private_storage import safe_existing_path
from app.core.rate_limit import client_ip
from app.core.security import get_current_portal_user, get_sha256_hash
from app.models.models import JWTSession, User, UserFaceEmbedding, UserImage
from app.routers.iam import (
    _PUSH_SYNC_AVAILABLE,
    _push_sync_to_all_edges,
    _read_bounded,
    _replace_user_enrollment,
    get_yunet_detector,
)
from app.services.biometric_consent import (
    CONSENT_POLICY_VERSION,
    get_consent_policy_document,
    get_latest_consent,
    has_active_consent,
    record_consent_grant,
    record_consent_withdrawal,
    serialize_consent_status,
)
from app.services.live_face_enrollment import (
    ALL_VALID_LIVE_POSES,
    clear_live_session,
    live_enrollment_progress,
    prepare_crops_for_commit,
    process_live_frame,
    start_live_session,
)

router = APIRouter(prefix="/self-enroll", tags=["User Face ID Self-Enrollment"])


class ConsentSubmitRequest(BaseModel):
    policy_version: str
    acknowledgements: Dict[str, bool]


def _require_consent(db: Session, user: User) -> None:
    if not has_active_consent(db, user.user_id):
        raise HTTPException(
            status_code=403,
            detail="Explicit biometric consent is required before registering Face ID.",
        )


def _serialize_portal_user(db: Session, user: User) -> dict:
    # Query only template_name strings instead of loading raw binary embedding BLOBs
    emb_rows = (
        db.query(UserFaceEmbedding.template_name)
        .filter(UserFaceEmbedding.user_id == user.user_id)
        .all()
    )
    poses = sorted({row[0] for row in emb_rows if row[0]})
    embedding_count = len(emb_rows)
    roles = [r.role_name for r in (user.roles or [])]
    identity_code = None
    identity_type = None
    if user.student:
        identity_code = user.student.student_id
        identity_type = "Student"
    elif user.lecturer:
        identity_code = user.lecturer.lecturer_id
        identity_type = "Lecturer"
    elif user.staff:
        identity_code = user.staff.staff_id
        identity_type = "Staff"
    elif user.visitor:
        identity_code = user.visitor.visitor_id
        identity_type = "Visitor"

    latest_consent = get_latest_consent(db, user.user_id)
    return {
        "user_id": user.user_id,
        "given_name": user.given_name,
        "family_name": user.family_name,
        "full_name": user.full_name,
        "email": user.email,
        "roles": roles,
        "identity_type": identity_type,
        "identity_code": identity_code,
        "face_enrolled": embedding_count > 0,
        "enrolled_poses": poses,
        "embedding_count": embedding_count,
        "updated_at": user.updated_at.isoformat() if user.updated_at else None,
        "consent": serialize_consent_status(latest_consent),
    }


@router.get("/bootstrap")
def get_portal_bootstrap(
    request: Request,
    db: Session = Depends(get_db),
):
    """Single-round-trip bootstrap for /enroll: Google SSO config + optional signed-in user + consent policy."""
    google = {
        "enabled": settings.GOOGLE_SSO_ENABLED,
        "allowed_domains": list(settings.GOOGLE_ALLOWED_DOMAINS),
    }
    user_payload = None
    policy_payload = None
    try:
        user = get_current_portal_user(request, db)
        user_payload = _serialize_portal_user(db, user)
        if not user_payload["consent"]["has_consented"]:
            policy_payload = get_consent_policy_document()
    except HTTPException:
        user_payload = None

    return {
        "google": google,
        "user": user_payload,
        "policy": policy_payload,
    }


@router.get("/consent/policy")
def get_consent_policy():
    """Return the canonical biometric data processing & storage consent policy."""
    return get_consent_policy_document()


@router.get("/me")
def get_portal_me(
    current_user: User = Depends(get_current_portal_user),
    db: Session = Depends(get_db),
):
    return _serialize_portal_user(db, current_user)


@router.post("/logout")
def portal_logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    token = request.cookies.get(settings.PORTAL_ACCESS_COOKIE_NAME)
    if token:
        token_hash = get_sha256_hash(token)
        session = db.query(JWTSession).filter_by(token_hash=token_hash, principal_type="USER_PORTAL").first()
        if session:
            session.is_revoked = True
            db.commit()
    response.delete_cookie(settings.PORTAL_ACCESS_COOKIE_NAME, path="/")
    return {"detail": "Signed out of Face ID Portal"}


@router.post("/consent")
def submit_biometric_consent(
    body: ConsentSubmitRequest,
    request: Request,
    current_user: User = Depends(get_current_portal_user),
    db: Session = Depends(get_db),
):
    if body.policy_version != CONSENT_POLICY_VERSION:
        raise HTTPException(
            status_code=409,
            detail="The consent policy version has been updated. Please refresh and review the latest notice.",
        )

    ip_address = client_ip(request, settings.TRUSTED_PROXY_IPS)
    user_agent = request.headers.get("User-Agent", "")
    try:
        record = record_consent_grant(
            db,
            user=current_user,
            acknowledgements=body.acknowledgements,
            ip_address=ip_address,
            user_agent=user_agent,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    record_audit(
        db,
        actor_user_id=current_user.user_id,
        action="BIOMETRIC_CONSENT_GRANTED",
        target_type="user",
        target_id=current_user.user_id,
        result="SUCCESS",
        correlation_id=getattr(request.state, "correlation_id", None),
        source_ip=ip_address,
        details={"consent_version": record.consent_version, "policy_sha256": record.policy_sha256},
    )
    db.commit()
    return {
        "detail": "Biometric consent recorded.",
        "consent": serialize_consent_status(record),
    }


@router.post("/consent/withdraw")
def withdraw_biometric_consent(
    request: Request,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_portal_user),
    db: Session = Depends(get_db),
):
    """Withdraw biometric consent and permanently erase stored face photos and embeddings."""
    ip_address = client_ip(request, settings.TRUSTED_PROXY_IPS)
    user_agent = request.headers.get("User-Agent", "")

    # Delete stored private face files on disk
    existing_images = db.query(UserImage).filter_by(user_id=current_user.user_id).all()
    for img in existing_images:
        try:
            path = safe_existing_path("faces", img.image_path)
            if os.path.isfile(path):
                os.unlink(path)
        except Exception:
            pass

    db.query(UserImage).filter_by(user_id=current_user.user_id).delete()
    db.query(UserFaceEmbedding).filter_by(user_id=current_user.user_id).delete()
    clear_live_session(current_user.user_id)

    record = record_consent_withdrawal(
        db,
        user=current_user,
        ip_address=ip_address,
        user_agent=user_agent,
    )
    current_user.updated_at = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)

    record_audit(
        db,
        actor_user_id=current_user.user_id,
        action="BIOMETRIC_CONSENT_WITHDRAWN_AND_DATA_ERASED",
        target_type="user",
        target_id=current_user.user_id,
        result="SUCCESS",
        correlation_id=getattr(request.state, "correlation_id", None),
        source_ip=ip_address,
        details={"consent_version": record.consent_version},
    )
    db.commit()

    if _PUSH_SYNC_AVAILABLE and _push_sync_to_all_edges is not None:
        background_tasks.add_task(_push_sync_to_all_edges)

    return {
        "detail": "Consent withdrawn and all stored Face ID photos and biometric templates permanently deleted.",
        "consent": serialize_consent_status(record),
        "face_enrolled": False,
    }


@router.post("/live/start")
def self_enroll_live_start(
    current_user: User = Depends(get_current_portal_user),
    db: Session = Depends(get_db),
):
    _require_consent(db, current_user)
    start_live_session(current_user.user_id)
    return {"detail": "Live face enrollment session started."}


@router.post("/live/frame")
def self_enroll_live_frame(
    target_pose: str = Query(...),
    force_capture: bool = Query(False),
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_portal_user),
    db: Session = Depends(get_db),
):
    _require_consent(db, current_user)
    if target_pose not in ALL_VALID_LIVE_POSES:
        raise HTTPException(status_code=400, detail=f"Invalid target pose: {target_pose}")

    try:
        file_bytes = _read_bounded(file.file, settings.MAX_BIOMETRIC_BYTES)
        nparr = np.frombuffer(file_bytes, np.uint8)
        img = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
        if img is None:
            raise HTTPException(status_code=400, detail="Invalid image frame")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid image upload") from exc

    detector = get_yunet_detector()
    return process_live_frame(
        user_id=current_user.user_id,
        target_pose=target_pose,
        img=img,
        detector=detector,
        force_capture=force_capture,
    )


@router.get("/live/progress")
def self_enroll_live_progress(
    current_user: User = Depends(get_current_portal_user),
):
    return {"progress": live_enrollment_progress.get(current_user.user_id, 0)}


@router.post("/live/complete")
def self_enroll_live_complete(
    request: Request,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_portal_user),
    db: Session = Depends(get_db),
):
    _require_consent(db, current_user)
    live_enrollment_progress[current_user.user_id] = 10
    try:
        try:
            crops = prepare_crops_for_commit(current_user.user_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        live_enrollment_progress[current_user.user_id] = 55
        _replace_user_enrollment(db, current_user, crops)
        live_enrollment_progress[current_user.user_id] = 100

        ip_address = client_ip(request, settings.TRUSTED_PROXY_IPS)
        record_audit(
            db,
            actor_user_id=current_user.user_id,
            action="SELF_FACE_ID_ENROLLED",
            target_type="user",
            target_id=current_user.user_id,
            result="SUCCESS",
            correlation_id=getattr(request.state, "correlation_id", None),
            source_ip=ip_address,
            details={"poses": ",".join(sorted(crops.keys()))},
        )
        db.commit()
        clear_live_session(current_user.user_id)

        if _PUSH_SYNC_AVAILABLE and _push_sync_to_all_edges is not None:
            background_tasks.add_task(_push_sync_to_all_edges)

        return {
            "detail": "Your Face ID has been registered and synced to campus terminals.",
            "face_enrolled": current_user.face_enrolled,
            "enrolled_poses": sorted(crops.keys()),
        }
    finally:
        live_enrollment_progress.pop(current_user.user_id, None)
