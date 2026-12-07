"""JWT sessions, auth/surveillance/audit logs, CSV compliance exports, muster, alerts, and retention."""

from fastapi import APIRouter

from .common import *  # noqa: F401,F403
from .devices import _record_door_audit

router = APIRouter()

# ==========================================
# SECURITY AUDIT LOGS (SYSTEM_ADMIN or SUPER_ADMIN)
# ==========================================
@router.get("/jwt-sessions", response_model=List[schemas.JWTSessionResponse])
def list_jwt_sessions(
    skip: int = 0, 
    limit: int = 50, 
    admin_id: Optional[str] = None,
    db: Session = Depends(get_db), 
    current_admin=Depends(verify_system_admin)
):
    query = db.query(JWTSession)
    if admin_id is not None:
        query = query.join(User).join(Admin).filter(Admin.admin_id == admin_id)
    return query.order_by(JWTSession.issued_at.desc()).offset(skip).limit(limit).all()

@router.get("/auth-logs", response_model=List[schemas.AuthenticationLogResponse])
def list_auth_logs(
    skip: int = 0, 
    limit: int = 50, 
    email: Optional[str] = None,
    db: Session = Depends(get_db), 
    current_admin=Depends(verify_system_admin)
):
    query = db.query(AuthenticationLog)
    if email is not None:
        query = query.join(User).filter(User.email == email)
    return query.order_by(AuthenticationLog.timestamp.desc()).offset(skip).limit(limit).all()

@router.get("/surveillance-logs", response_model=List[schemas.SurveillanceLogResponse])
def list_surveillance_logs(
    skip: int = 0,
    limit: int = 50,
    email: Optional[str] = None,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin)
):
    query = db.query(SurveillanceLog)
    if email is not None:
        query = query.join(User).filter(User.email == email)
    return query.order_by(SurveillanceLog.timestamp.desc()).offset(skip).limit(limit).all()


@router.get("/auth-logs/{log_id}/image", include_in_schema=False)
def download_auth_log_image(log_id: int, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    """Serve private snapshot image captured for an unknown or spoofing access attempt."""
    log = db.query(AuthenticationLog).filter_by(log_id=log_id).first()
    if not log or not log.image_path:
        raise HTTPException(status_code=404, detail="Access log snapshot not found")
    path = safe_existing_path("auth_logs", log.image_path)
    return FileResponse(
        path,
        media_type="image/jpeg",
        headers={
            "Cache-Control": "no-store, private",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "inline",
        },
    )


@router.get("/surveillance-logs/{log_id}/image", include_in_schema=False)
def download_surveillance_image(log_id: int, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    log = db.query(SurveillanceLog).filter_by(log_id=log_id).first()
    if not log or not log.image_path:
        raise HTTPException(status_code=404, detail="Surveillance image not found")
    path = safe_existing_path("surveillance", log.image_path)
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "no-store, private", "X-Content-Type-Options": "nosniff", "Content-Disposition": "inline"})

@router.get("/last-known-locations", response_model=List[schemas.LastKnownLocationResponse])
def list_last_known_locations(
    active_only: bool = True,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    query = db.query(User).options(
        joinedload(User.location).joinedload(Node.floorplan).joinedload(Floorplan.building)
    )
    if active_only:
        query = query.filter(User.is_active == True)

    users = query.order_by(User.last_seen.is_(None), User.last_seen.desc(), User.user_id.asc()).all()
    results = []
    for user in users:
        node = user.location
        floorplan = node.floorplan if node is not None else None
        building = floorplan.building if floorplan is not None else None
        results.append(
            schemas.LastKnownLocationResponse(
                user_id=user.user_id,
                email=user.email,
                full_name=user.full_name,
                is_active=user.is_active,
                last_seen=user.last_seen,
                last_known_location=user.last_known_location,
                room_label=node.room_label if node is not None else None,
                floor_level=floorplan.floor_level if floorplan is not None else None,
                building_name=building.building_name if building is not None else None,
            )
        )
    return results

@router.post("/auth-logs", response_model=schemas.AuthenticationLogResponse)
def create_auth_log(
    log_in: schemas.AuthenticationLogCreate, 
    device: Device = Depends(require_signed_device_request),
    db: Session = Depends(get_db)
):
    """Compatibility shim; signed device identity is authoritative."""
    bind_device_id(log_in.device_id, device)
    if log_in.auth_status not in {"SUCCESS", "FAILED", "SPOOFING"}:
        raise HTTPException(status_code=422, detail="Invalid authentication status")
    if log_in.user_id is not None and not db.query(User).filter_by(user_id=log_in.user_id).first():
        raise HTTPException(status_code=422, detail="Unknown user")
    existing = db.query(AuthenticationLog).filter_by(sync_key=log_in.sync_key).first()
    if existing:
        return existing

    user_id = log_in.user_id
    if user_id is None and log_in.email:
        user = db.query(User).filter_by(email=log_in.email).first()
        if user:
            user_id = user.user_id
            
    auth_status = log_in.auth_status
    if not auth_status and log_in.status:
        auth_status = log_in.status
        
    log = AuthenticationLog(
        sync_key=log_in.sync_key,
        user_id=user_id,
        device_id=device.device_id,
        auth_status=auth_status or "FAILED",
        confidence_score=log_in.confidence_score,
        face_count=log_in.face_count,
        reason=log_in.reason,
        spoofing_checked=log_in.spoofing_checked,
        spoofing_passed=log_in.spoofing_passed,
        image_path=log_in.image_path,
        node_id=device.node_id,
        policy_version=log_in.policy_version,
        decision_reason=log_in.decision_reason,
        correlation_id=log_in.correlation_id,
        timestamp=datetime.now(timezone.utc).replace(tzinfo=None)
    )
    db.add(log)
    db.commit()
    db.refresh(log)
    return log




@router.delete("/jwt-sessions/{session_id}")
def revoke_jwt_session(session_id: int, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    session = db.query(JWTSession).filter_by(session_id=session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    session.is_revoked = True
    record_audit(
        db,
        actor_user_id=current_admin.user_id,
        action="jwt_session_revoked",
        target_type="jwt_session",
        target_id=session_id,
        result="success",
        details={"target_user_id": session.user_id},
    )
    db.commit()
    return {"detail": "Session revoked successfully", "session_id": session_id}


@router.get("/auth-logs/paginated")
def list_auth_logs_paginated(
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    q: str = Query("", max_length=120),
    auth_status: str = Query("ALL", alias="status"),
    device_id: Optional[str] = Query(None),
    user_id: Optional[int] = Query(None),
    role_id: Optional[int] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    query = db.query(AuthenticationLog).options(
        joinedload(AuthenticationLog.user),
        joinedload(AuthenticationLog.device),
        joinedload(AuthenticationLog.node),
    )
    term = (q or "").strip()
    if term:
        pat = f"%{term}%"
        full_name_expr, rev_name_expr = _user_full_name_expressions(db)
        search_clauses = [
            User.email.ilike(pat),
            User.given_name.ilike(pat),
            User.family_name.ilike(pat),
            full_name_expr.ilike(pat),
            rev_name_expr.ilike(pat),
            AuthenticationLog.device_id.ilike(pat),
            Device.device_name.ilike(pat),
            Node.room_label.ilike(pat),
            AuthenticationLog.reason.ilike(pat),
            AuthenticationLog.decision_reason.ilike(pat),
        ]
        if term.lower() in "unknown":
            search_clauses.append(AuthenticationLog.user_id.is_(None))
        query = (
            query.outerjoin(AuthenticationLog.user)
            .outerjoin(AuthenticationLog.device)
            .outerjoin(AuthenticationLog.node)
            .filter(or_(*search_clauses))
        )
    if auth_status and auth_status.upper() != "ALL":
        query = query.filter(AuthenticationLog.auth_status == auth_status.upper())
    if device_id:
        query = query.filter(AuthenticationLog.device_id == device_id)
    if user_id is not None:
        query = query.filter(AuthenticationLog.user_id == user_id)
    if role_id is not None:
        query = query.filter(
            exists().where(
                UserRole.user_id == AuthenticationLog.user_id,
                UserRole.role_id == role_id,
            )
        )
    dt_from, dt_to = parse_campus_date_range(date_from, date_to)
    if dt_from is not None:
        query = query.filter(AuthenticationLog.timestamp >= dt_from)
    if dt_to is not None:
        query = query.filter(AuthenticationLog.timestamp <= dt_to)

    total = query.count()
    total_pages = max(1, (total + page_size - 1) // page_size)
    safe_page = min(page, total_pages)
    rows = query.order_by(AuthenticationLog.timestamp.desc()).offset((safe_page - 1) * page_size).limit(page_size).all()

    user_ids = {r.user_id for r in rows if r.user_id is not None}
    roles_by_user: dict[int, list[str]] = {}
    if user_ids:
        role_rows = (
            db.query(UserRole.user_id, Role.role_name)
            .join(Role, Role.role_id == UserRole.role_id)
            .filter(UserRole.user_id.in_(user_ids))
            .all()
        )
        for uid, rname in role_rows:
            roles_by_user.setdefault(uid, []).append(rname)

    return {
        "items": [
            {
                "log_id": r.log_id,
                "user_id": r.user_id,
                "email": r.user.email if r.user else "",
                "full_name": r.user.full_name if r.user else "Unknown",
                "roles": roles_by_user.get(r.user_id, []) if r.user_id is not None else [],
                "device_id": r.device_id,
                "device_name": r.device.device_name if r.device else r.device_id,
                "node_id": r.node_id,
                "node_label": r.node.room_label if r.node else None,
                "auth_status": r.auth_status,
                "confidence_score": r.confidence_score,
                "spoofing_passed": r.spoofing_passed,
                "reason": r.reason or r.decision_reason,
                "policy_version": r.policy_version,
                "has_image": bool(r.image_path and not str(r.image_path).startswith("/") and ":" not in str(r.image_path)),
                "timestamp": r.timestamp.isoformat() if r.timestamp else None,
            }
            for r in rows
        ],
        "total": total,
        "page": safe_page,
        "page_size": page_size,
        "total_pages": total_pages,
    }


@router.get("/surveillance-logs/paginated")
def list_surveillance_logs_paginated(
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    q: str = Query("", max_length=120),
    recognition_status: str = Query("ALL", alias="status"),
    device_id: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    query = db.query(SurveillanceLog).options(
        joinedload(SurveillanceLog.user),
        joinedload(SurveillanceLog.device),
    )
    term = (q or "").strip()
    if term:
        pat = f"%{term}%"
        full_name_expr, rev_name_expr = _user_full_name_expressions(db)
        search_clauses = [
            User.email.ilike(pat),
            User.given_name.ilike(pat),
            User.family_name.ilike(pat),
            full_name_expr.ilike(pat),
            rev_name_expr.ilike(pat),
            SurveillanceLog.device_id.ilike(pat),
            Device.device_name.ilike(pat),
            SurveillanceLog.matched_template.ilike(pat),
        ]
        if term.lower() in "unknown":
            search_clauses.append(SurveillanceLog.user_id.is_(None))
        query = (
            query.outerjoin(SurveillanceLog.user)
            .outerjoin(SurveillanceLog.device)
            .filter(or_(*search_clauses))
        )
    if recognition_status and recognition_status.upper() != "ALL":
        query = query.filter(SurveillanceLog.recognition_status == recognition_status.upper())
    if device_id:
        query = query.filter(SurveillanceLog.device_id == device_id)
    dt_from, dt_to = parse_campus_date_range(date_from, date_to)
    if dt_from is not None:
        query = query.filter(SurveillanceLog.timestamp >= dt_from)
    if dt_to is not None:
        query = query.filter(SurveillanceLog.timestamp <= dt_to)

    total = query.count()
    total_pages = max(1, (total + page_size - 1) // page_size)
    safe_page = min(page, total_pages)
    rows = query.order_by(SurveillanceLog.timestamp.desc()).offset((safe_page - 1) * page_size).limit(page_size).all()

    return {
        "items": [
            {
                "log_id": r.log_id,
                "user_id": r.user_id,
                "full_name": r.user.full_name if r.user else "Unknown",
                "email": r.user.email if r.user else "",
                "device_id": r.device_id,
                "device_name": r.device.device_name if r.device else r.device_id,
                "recognition_status": r.recognition_status,
                "confidence_score": r.confidence_score,
                "matched_template": r.matched_template,
                "face_count": r.face_count,
                "has_image": bool(r.image_path and not str(r.image_path).startswith("/") and ":" not in str(r.image_path)),
                "timestamp": r.timestamp.isoformat() if r.timestamp else None,
            }
            for r in rows
        ],
        "total": total,
        "page": safe_page,
        "page_size": page_size,
        "total_pages": total_pages,
    }


@router.get("/audit-events/paginated")
def list_audit_events_paginated(
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    q: str = Query("", max_length=120),
    target_type: str = Query("ALL"),
    result: str = Query("ALL"),
    db: Session = Depends(get_db),
    current_admin=Depends(verify_super_admin),
):
    query = db.query(AdministratorAuditEvent)
    term = (q or "").strip()
    if term:
        pat = f"%{term}%"
        query = query.filter(
            or_(
                AdministratorAuditEvent.action.ilike(pat),
                AdministratorAuditEvent.target_type.ilike(pat),
                AdministratorAuditEvent.target_id.ilike(pat),
                AdministratorAuditEvent.source_ip.ilike(pat),
            )
        )
    if target_type and target_type.upper() != "ALL":
        query = query.filter(AdministratorAuditEvent.target_type == target_type)
    if result and result.upper() != "ALL":
        query = query.filter(AdministratorAuditEvent.result == result.lower())

    total = query.count()
    total_pages = max(1, (total + page_size - 1) // page_size)
    safe_page = min(page, total_pages)
    events = query.order_by(AdministratorAuditEvent.created_at.desc()).offset((safe_page - 1) * page_size).limit(page_size).all()

    actor_ids = {e.actor_user_id for e in events if e.actor_user_id is not None}
    actors = {
        u.user_id: {"full_name": u.full_name, "email": u.email}
        for u in (db.query(User).filter(User.user_id.in_(actor_ids)).all() if actor_ids else [])
    }

    return {
        "items": [
            {
                "event_id": e.event_id,
                "actor_user_id": e.actor_user_id,
                "actor_name": actors.get(e.actor_user_id, {}).get("full_name", "System"),
                "actor_email": actors.get(e.actor_user_id, {}).get("email", ""),
                "action": e.action,
                "target_type": e.target_type,
                "target_id": e.target_id,
                "result": e.result,
                "correlation_id": e.correlation_id,
                "source_ip": e.source_ip,
                "details": e.details or {},
                "created_at": e.created_at.isoformat() if e.created_at else None,
            }
            for e in events
        ],
        "total": total,
        "page": safe_page,
        "page_size": page_size,
        "total_pages": total_pages,
    }


def _csv_cell(value) -> str:
    """Neutralize spreadsheet formula injection in exported CSV cells."""
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def _build_csv_response(filename: str, headers: list[str], rows: list[list]) -> StreamingResponse:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    for row in rows:
        writer.writerow([_csv_cell(cell) for cell in row])
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/auth-logs/export.csv")
def export_auth_logs_csv(
    request: Request,
    q: str = Query("", max_length=120),
    status_filter: str = Query("ALL", alias="status"),
    role_id: Optional[int] = Query(None),
    device_id: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    """Export filtered authentication logs as a CSV compliance report (max 10,000 rows)."""
    query = db.query(AuthenticationLog).options(
        joinedload(AuthenticationLog.user).selectinload(User.roles),
        joinedload(AuthenticationLog.device),
    )
    term = (q or "").strip()
    if term:
        pat = f"%{term}%"
        query = query.outerjoin(AuthenticationLog.user).outerjoin(AuthenticationLog.device).filter(
            or_(
                User.email.ilike(pat),
                User.given_name.ilike(pat),
                User.family_name.ilike(pat),
                AuthenticationLog.device_id.ilike(pat),
                Device.device_name.ilike(pat),
            )
        )
    if status_filter and status_filter.upper() != "ALL":
        query = query.filter(AuthenticationLog.auth_status == status_filter.upper())
    if role_id is not None:
        query = query.filter(
            exists().where(
                (UserRole.user_id == AuthenticationLog.user_id) & (UserRole.role_id == role_id)
            )
        )
    if device_id:
        query = query.filter(AuthenticationLog.device_id == device_id)
    dt_from, dt_to = parse_campus_date_range(date_from, date_to)
    if dt_from is not None:
        query = query.filter(AuthenticationLog.timestamp >= dt_from)
    if dt_to is not None:
        query = query.filter(AuthenticationLog.timestamp <= dt_to)

    logs = query.order_by(AuthenticationLog.timestamp.desc()).limit(10000).all()
    _record_door_audit(
        db,
        current_admin=current_admin,
        request=request,
        action="auth_logs.export_csv",
        target_type="auth_log",
        target_id="bulk",
        result="success",
        details={"row_count": len(logs), "status": status_filter},
    )
    rows = [
        [
            r.log_id,
            r.timestamp.isoformat() if r.timestamp else "",
            r.auth_status,
            r.user_id or "",
            r.user.full_name if r.user else "Unknown",
            r.user.email if r.user else "",
            ", ".join(ur.role.role_name for ur in (r.user.roles if r.user else []) if ur.role),
            r.device_id,
            r.device.device_name if r.device else r.device_id,
            round(float(r.confidence_score), 4) if r.confidence_score is not None else "",
        ]
        for r in logs
    ]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    return _build_csv_response(
        f"access_logs_{stamp}.csv",
        ["log_id", "timestamp_utc", "status", "user_id", "full_name", "email", "roles", "device_id", "device_name", "confidence"],
        rows,
    )


@router.get("/audit-events/export.csv")
def export_audit_events_csv(
    request: Request,
    q: str = Query("", max_length=120),
    target_type: str = Query("ALL"),
    result: str = Query("ALL"),
    db: Session = Depends(get_db),
    current_admin=Depends(verify_super_admin),
):
    """Export filtered administrator audit events as a CSV compliance report (max 10,000 rows)."""
    query = db.query(AdministratorAuditEvent)
    term = (q or "").strip()
    if term:
        pat = f"%{term}%"
        query = query.filter(
            or_(
                AdministratorAuditEvent.action.ilike(pat),
                AdministratorAuditEvent.target_type.ilike(pat),
                AdministratorAuditEvent.target_id.ilike(pat),
                AdministratorAuditEvent.source_ip.ilike(pat),
            )
        )
    if target_type and target_type.upper() != "ALL":
        query = query.filter(AdministratorAuditEvent.target_type == target_type)
    if result and result.upper() != "ALL":
        query = query.filter(AdministratorAuditEvent.result == result.lower())

    events = query.order_by(AdministratorAuditEvent.created_at.desc()).limit(10000).all()
    actor_ids = {e.actor_user_id for e in events if e.actor_user_id is not None}
    actors = {
        u.user_id: {"full_name": u.full_name, "email": u.email}
        for u in (db.query(User).filter(User.user_id.in_(actor_ids)).all() if actor_ids else [])
    }
    rows = [
        [
            e.event_id,
            e.created_at.isoformat() if e.created_at else "",
            actors.get(e.actor_user_id, {}).get("full_name", "System"),
            actors.get(e.actor_user_id, {}).get("email", ""),
            e.action,
            e.target_type,
            e.target_id or "",
            e.result,
            e.source_ip or "",
            json.dumps(e.details or {}, separators=(",", ":")),
        ]
        for e in events
    ]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    return _build_csv_response(
        f"audit_trail_{stamp}.csv",
        ["event_id", "created_at_utc", "actor_name", "actor_email", "action", "target_type", "target_id", "result", "source_ip", "details"],
        rows,
    )


@router.get("/emergency/muster")
def get_emergency_muster_roll_call(
    building_id: Optional[int] = Query(None),
    since_hours: int = Query(12, ge=1, le=168),
    export_format: str = Query("json", alias="format"),
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    """Emergency Muster Roll-Call: list active users last seen inside campus buildings within `since_hours`."""
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=since_hours)
    query = (
        db.query(User)
        .options(
            joinedload(User.location).joinedload(Node.floorplan).joinedload(Floorplan.building),
            selectinload(User.roles).joinedload(UserRole.role),
        )
        .filter(
            User.is_active == True,  # noqa: E712
            User.last_known_location.isnot(None),
            User.last_seen.isnot(None),
            User.last_seen >= cutoff,
        )
    )
    if building_id is not None:
        query = (
            query.join(Node, User.last_known_location == Node.node_id)
            .join(Floorplan, Node.floorplan_id == Floorplan.floorplan_id)
            .filter(Floorplan.building_id == building_id)
        )

    users = query.order_by(User.last_seen.desc(), User.user_id.asc()).all()
    by_building: dict[str, int] = {}
    occupants = []
    for u in users:
        node = u.location
        fp = node.floorplan if node is not None else None
        bldg = fp.building if fp is not None else None
        bldg_name = bldg.building_name if bldg is not None else "Unassigned"
        by_building[bldg_name] = by_building.get(bldg_name, 0) + 1
        occupants.append(
            {
                "user_id": u.user_id,
                "full_name": u.full_name,
                "email": u.email,
                "roles": [ur.role.role_name for ur in (u.roles or []) if ur.role],
                "building_id": bldg.building_id if bldg is not None else None,
                "building_name": bldg_name,
                "floor_level": fp.floor_level if fp is not None else None,
                "room_label": node.room_label if node is not None else "",
                "last_seen": u.last_seen.isoformat() if u.last_seen else None,
            }
        )

    if export_format.lower() == "csv":
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
        rows = [
            [
                o["user_id"],
                o["full_name"],
                o["email"],
                ", ".join(o["roles"]),
                o["building_name"],
                o["floor_level"] if o["floor_level"] is not None else "",
                o["room_label"],
                o["last_seen"] or "",
            ]
            for o in occupants
        ]
        return _build_csv_response(
            f"emergency_muster_{stamp}.csv",
            ["user_id", "full_name", "email", "roles", "building", "floor", "room_label", "last_seen_utc"],
            rows,
        )

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "since_hours": since_hours,
        "building_id": building_id,
        "total_present": len(occupants),
        "by_building": [{"building_name": k, "count": v} for k, v in sorted(by_building.items())],
        "occupants": occupants,
    }


@router.get("/security-alerts")
def list_security_alerts(
    include_acknowledged: bool = Query(False),
    offline_threshold_seconds: int = Query(180, ge=30, le=3600),
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    """Return active real-time security alerts (spoofing, repeated denials, emergency overrides, offline devices)."""
    from app.services.security_alerts import security_alert_manager

    security_alert_manager.check_offline_devices(db, offline_threshold_seconds=offline_threshold_seconds)
    items = security_alert_manager.list_alerts(include_acknowledged=include_acknowledged)
    unacked_count = sum(1 for item in items if not item.get("acknowledged"))
    return {
        "items": items,
        "unacknowledged_count": unacked_count,
    }


@router.post("/security-alerts/{alert_id}/ack")
def acknowledge_security_alert(
    alert_id: str,
    current_admin=Depends(verify_system_admin),
):
    """Acknowledge an active security alert."""
    from app.services.security_alerts import security_alert_manager

    actor = getattr(current_admin, "username", None) or getattr(current_admin, "email", None) or "admin"
    updated = security_alert_manager.acknowledge(alert_id, actor=str(actor))
    if not updated:
        raise HTTPException(status_code=404, detail="Security alert not found")
    return updated


@router.post("/maintenance/biometric-retention")
def trigger_biometric_retention(
    dry_run: bool = Query(True),
    snapshot_retention_days: int = Query(90, ge=1, le=3650),
    visitor_grace_days: int = Query(7, ge=0, le=365),
    db: Session = Depends(get_db),
    current_admin=Depends(verify_super_admin),
):
    """Preview (dry_run=true) or execute PDPA biometric retention and aged snapshot purge."""
    from app.services.biometric_retention import run_biometric_retention_purge

    actor_user_id = getattr(current_admin, "user_id", None)
    return run_biometric_retention_purge(
        db,
        snapshot_retention_days=snapshot_retention_days,
        visitor_grace_days=visitor_grace_days,
        dry_run=dry_run,
        actor_user_id=actor_user_id,
    )

__all__ = [name for name in list(globals()) if not name.startswith("__")]
