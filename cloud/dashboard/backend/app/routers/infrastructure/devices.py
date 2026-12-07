"""Dashboard stats, overview exceptions, and device provisioning/control endpoints."""

from fastapi import APIRouter

from .common import *  # noqa: F401,F403

router = APIRouter()

@router.get("/dashboard-stats")
def get_dashboard_stats(db: Session = Depends(get_db), current_admin=Depends(get_current_admin)):
    started = time.perf_counter()
    admin_type = current_admin.admin_type
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    online_cutoff = now - timedelta(minutes=5)
    since_24h = now - timedelta(hours=24)

    stats = {
        "users": 0,
        "active_users": 0,
        "inactive_users": 0,
        "face_enrolled_users": 0,
        "devices": 0,
        "online_devices": 0,
        "offline_devices": 0,
        "documents": 0,
        "courses": 0,
        "active_sessions": 0,
        "auth_attempts_24h": 0,
        "auth_failures_24h": 0,
        "db_latency_ms": 0.0,
    }
    if admin_type != "CONTENT_ADMIN":
        total_users = db.query(func.count(User.user_id)).scalar() or 0
        active_users = db.query(func.count(User.user_id)).filter(User.is_active.is_(True)).scalar() or 0
        face_enrolled_users = db.query(func.count(func.distinct(UserFaceEmbedding.user_id))).scalar() or 0
        total_devices = db.query(func.count(Device.device_id)).scalar() or 0
        online_devices = (
            db.query(func.count(Device.device_id))
            .filter(Device.is_active.is_(True), Device.last_heartbeat.isnot(None), Device.last_heartbeat >= online_cutoff)
            .scalar()
            or 0
        )
        stats["users"] = total_users
        stats["active_users"] = active_users
        stats["inactive_users"] = max(0, total_users - active_users)
        stats["face_enrolled_users"] = face_enrolled_users
        stats["devices"] = total_devices
        stats["online_devices"] = online_devices
        stats["offline_devices"] = max(0, total_devices - online_devices)
        stats["courses"] = db.query(func.count(Course.course_id)).scalar() or 0
        stats["active_sessions"] = (
            db.query(func.count(JWTSession.session_id))
            .filter(JWTSession.is_revoked.is_(False), JWTSession.expires_at > now)
            .scalar()
            or 0
        )
        stats["auth_attempts_24h"] = (
            db.query(func.count(AuthenticationLog.log_id))
            .filter(AuthenticationLog.timestamp >= since_24h)
            .scalar()
            or 0
        )
        stats["auth_failures_24h"] = (
            db.query(func.count(AuthenticationLog.log_id))
            .filter(AuthenticationLog.timestamp >= since_24h, AuthenticationLog.auth_status != "SUCCESS")
            .scalar()
            or 0
        )
    if admin_type != "SYSTEM_ADMIN":
        stats["documents"] = db.query(func.count(UploadedDocument.document_id)).scalar() or 0
    stats["db_latency_ms"] = round((time.perf_counter() - started) * 1000.0, 1)
    return stats

# ==========================================
# DEVICES CRUD (SYSTEM_ADMIN or SUPER_ADMIN)
# ==========================================
def _generate_device_id(db: Session, device_type: schemas.DeviceTypeEnum) -> str:
    prefixes = {
        "ENTRY_GATE": "ENTRY",
        "KIOSK": "KIOSK",
        "CLASSROOM": "CLASS",
        "OFFICE": "OFFICE",
        "SURVEILLANCE_CAM": "SURV",
        "SURVEILLANCE_HUB": "HUB",
        "OTHER": "EDGE",
    }
    type_name = getattr(device_type, "value", str(device_type))
    prefix = prefixes.get(type_name, "EDGE")
    for _ in range(20):
        candidate = f"{prefix}-{secrets.token_hex(4).upper()}"
        if not db.query(Device).filter_by(device_id=candidate).first():
            return candidate
    raise HTTPException(status_code=500, detail="Unable to allocate a unique device ID")


@router.get("/devices", response_model=List[schemas.DeviceResponse])
def list_devices(db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    devices = (
        db.query(Device)
        .options(
            joinedload(Device.device_rbac),
            joinedload(Device.parent_device),
            selectinload(Device.managed_cameras),
        )
        .all()
    )
    return [_serialize_device_response(d) for d in devices]


@router.post("/devices/claim", response_model=schemas.DeviceClaimResponse)
def claim_device(
    payload: schemas.DeviceClaimRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    """Unauthenticated one-time pairing-code exchange for edge devices (Access Control & Surveillance)."""
    client_ip = (request.client.host if request.client else "unknown") or "unknown"
    _check_claim_rate_limit(client_ip)

    normalized = _normalize_pairing_code(payload.pairing_code)
    if len(normalized) < 6:
        raise HTTPException(status_code=400, detail="Invalid pairing code format")

    code_hash = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    device = (
        db.query(Device)
        .filter(
            Device.pairing_code_hash == code_hash,
            Device.is_active.is_(True),
        )
        .first()
    )
    if not device:
        raise HTTPException(status_code=404, detail="Invalid or already used pairing code")
    if device.pairing_expires_at is None or device.pairing_expires_at < now:
        device.pairing_code_hash = None
        db.commit()
        raise HTTPException(status_code=410, detail="Pairing code has expired; generate a new code in the dashboard")

    fresh_secret = generate_device_secret()
    device.device_secret_ciphertext = encrypt_device_secret(fresh_secret)
    device.credential_rotated_at = now
    device.pairing_code_hash = None
    device.pairing_expires_at = None
    device.pairing_claimed_at = now
    device.last_heartbeat = now
    if payload.device_name and payload.device_name.strip() and not device.device_name:
        device.device_name = payload.device_name.strip()
    if payload.embedding_model or payload.app_version:
        telemetry = {}
        if device.telemetry_json:
            try:
                telemetry = json.loads(device.telemetry_json)
            except Exception:
                telemetry = {}
        if payload.embedding_model:
            telemetry["embedding_model"] = payload.embedding_model
        if payload.app_version:
            telemetry["app_version"] = payload.app_version
        telemetry["claimed_at"] = now.replace(tzinfo=timezone.utc).isoformat()
        device.telemetry_json = json.dumps(telemetry)

    db.commit()
    db.refresh(device)
    if push_sync_to_all_edges and background_tasks:
        background_tasks.add_task(push_sync_to_all_edges)

    return schemas.DeviceClaimResponse(
        device_id=device.device_id,
        device_name=device.device_name,
        device_type=getattr(device.device_type, "value", str(device.device_type)),
        node_id=device.node_id,
        device_secret=fresh_secret,
        server_utc_time=datetime.now(timezone.utc).isoformat(),
    )


@router.get("/devices/{device_id}", response_model=schemas.DeviceResponse)
def get_device(device_id: str, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    device = db.query(Device).options(joinedload(Device.device_rbac)).filter_by(device_id=device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    return _serialize_device_response(device)


@router.post("/devices", response_model=schemas.DeviceResponse)
def create_device(
    device_in: schemas.DeviceCreate,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    device_id = device_in.device_id or _generate_device_id(db, device_in.device_type)
    existing = db.query(Device).filter_by(device_id=device_id).first()
    if existing:
        raise HTTPException(status_code=400, detail="Device ID already registered")
        
    # Check node exists
    node = db.query(Node).filter_by(node_id=device_in.node_id).first()
    if not node:
        raise HTTPException(status_code=400, detail="Node ID does not exist")

    type_value = getattr(device_in.device_type, "value", str(device_in.device_type)).upper()
    parent_id = (device_in.parent_device_id or "").strip() or None
    if parent_id:
        if type_value != "SURVEILLANCE_CAM":
            raise HTTPException(
                status_code=400,
                detail="Only SURVEILLANCE_CAM devices can be attached to a SURVEILLANCE_HUB",
            )
        parent_dev = db.query(Device).filter_by(device_id=parent_id).first()
        if not parent_dev or str(getattr(parent_dev, "device_type", "") or "").upper() != "SURVEILLANCE_HUB":
            raise HTTPException(status_code=400, detail="Parent device must be an existing SURVEILLANCE_HUB")

    raw_stream_src = (device_in.stream_source or "").strip()
    stream_source_ciphertext = encrypt_device_secret(raw_stream_src) if raw_stream_src else None

    provisioned_secret = generate_device_secret()
    pairing_code = _generate_pairing_code()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    pairing_expires_at = now + timedelta(minutes=PAIRING_CODE_TTL_MINUTES)
    device = Device(
        device_id=device_id,
        device_name=device_in.device_name,
        node_id=device_in.node_id,
        device_type=device_in.device_type,
        parent_device_id=parent_id,
        stream_source_ciphertext=stream_source_ciphertext,
        ip_address=device_in.ip_address,
        is_active=device_in.is_active,
        installed_at=now,
        device_secret_ciphertext=encrypt_device_secret(provisioned_secret),
        credential_rotated_at=now,
        pairing_code_hash=None if parent_id else _hash_pairing_code(pairing_code),
        pairing_expires_at=None if parent_id else pairing_expires_at,
        pairing_claimed_at=now if parent_id else None,
    )
    db.add(device)
    db.flush()

    if device_in.allowed_role_ids:
        for r_id in device_in.allowed_role_ids:
            role = db.query(Role).filter_by(role_id=r_id).first()
            if role:
                db.add(DeviceRBAC(device_id=device.device_id, role_id=r_id))

    db.commit()
    db.refresh(device)
    if parent_id:
        _notify_hub_cameras_changed(db, parent_id)
    resp = _serialize_device_response(device)
    if not parent_id:
        resp.provisioned_secret = provisioned_secret
        _attach_pairing_bundle(resp, pairing_code, pairing_expires_at, request)
    if push_sync_to_all_edges and background_tasks:
        background_tasks.add_task(push_sync_to_all_edges)
    return resp


@router.post("/devices/{device_id}/pairing-code", response_model=schemas.DeviceResponse)
def issue_device_pairing_code(
    device_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    """Generate a fresh 15-minute one-time pairing code & QR payload to pair or re-pair a device."""
    device = db.query(Device).options(joinedload(Device.device_rbac)).filter_by(device_id=device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    pairing_code = _generate_pairing_code()
    expires_at = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=PAIRING_CODE_TTL_MINUTES)
    device.pairing_code_hash = _hash_pairing_code(pairing_code)
    device.pairing_expires_at = expires_at
    device.pairing_claimed_at = None
    db.commit()
    db.refresh(device)
    resp = _serialize_device_response(device)
    _attach_pairing_bundle(resp, pairing_code, expires_at, request)
    return resp


@router.get("/devices/{device_id}/access-config", response_model=schemas.AccessControlConfigSchema)
def get_device_access_config(device_id: str, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    """Retrieve the cloud-managed Access Control settings (merged with defaults) for a device."""
    device = db.query(Device).filter_by(device_id=device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    saved = {}
    if getattr(device, "access_config_json", None):
        try:
            saved = json.loads(device.access_config_json)
        except Exception:
            saved = {}
    return schemas.AccessControlConfigSchema(**saved)


@router.put("/devices/{device_id}/access-config")
def update_device_access_config(
    device_id: str,
    config_in: schemas.AccessControlConfigSchema,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    """Save per-device Access Control thresholds/variables and push them live to the edge device."""
    device = db.query(Device).filter_by(device_id=device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    config_dict = config_in.model_dump()
    device.access_config_json = json.dumps(config_dict, separators=(",", ":"))
    db.commit()
    pushed_over_ws = (
        bool(push_access_config_to_edge(device.device_id, config_dict))
        if callable(push_access_config_to_edge)
        else False
    )
    if push_sync_to_all_edges and background_tasks and not pushed_over_ws:
        background_tasks.add_task(push_sync_to_all_edges)
    return {
        "device_id": device.device_id,
        "access_config": config_dict,
        "pushed_over_ws": pushed_over_ws,
    }


def _record_door_audit(
    db: Session,
    *,
    current_admin,
    request: Request,
    action: str,
    target_type: str,
    target_id: str,
    result: str,
    details: dict,
) -> None:
    try:
        actor_user_id = getattr(current_admin, "user_id", None)
        if actor_user_id is None and isinstance(current_admin, dict):
            actor_user_id = current_admin.get("user_id")
        record_audit(
            db,
            actor_user_id=actor_user_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            result=result,
            correlation_id=getattr(getattr(request, "state", None), "correlation_id", None),
            source_ip=request.client.host if request and request.client else None,
            details=details,
        )
        db.commit()
    except Exception:
        db.rollback()


@router.post("/devices/{device_id}/remote-unlock")
def remote_unlock_device(
    device_id: str,
    payload: schemas.RemoteUnlockRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    """Send a live momentary remote unlock command to an online edge door controller."""
    device = db.query(Device).filter_by(device_id=device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    actor = getattr(current_admin, "username", None) or getattr(current_admin, "email", None) or "admin"
    pushed = (
        bool(
            push_remote_unlock_to_edge(
                device.device_id,
                duration_seconds=payload.duration_seconds,
                force=payload.force,
                reason=payload.reason,
                actor=str(actor),
            )
        )
        if callable(push_remote_unlock_to_edge)
        else False
    )
    _record_door_audit(
        db,
        current_admin=current_admin,
        request=request,
        action="device.remote_unlock",
        target_type="device",
        target_id=device.device_id,
        result="success" if pushed else "offline",
        details={
            "duration_seconds": payload.duration_seconds,
            "force": payload.force,
            "reason": payload.reason,
            "pushed_over_ws": pushed,
        },
    )
    if not pushed:
        raise HTTPException(
            status_code=503,
            detail="Device is not currently connected over WebSocket; remote unlock could not be delivered.",
        )
    return {
        "device_id": device.device_id,
        "unlocked": True,
        "duration_seconds": payload.duration_seconds,
        "pushed_over_ws": True,
    }


@router.put("/devices/{device_id}/door-mode")
def update_device_door_mode(
    device_id: str,
    payload: schemas.DoorModeUpdateRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    """Set and persist a door's operational mode (NORMAL, HOLD_OPEN, LOCKDOWN, EVACUATION_UNLOCK)."""
    device = db.query(Device).filter_by(device_id=device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    saved = {}
    if getattr(device, "access_config_json", None):
        try:
            saved = json.loads(device.access_config_json)
        except Exception:
            saved = {}
    saved["door_mode"] = payload.mode
    merged = schemas.AccessControlConfigSchema(**saved).model_dump()
    device.access_config_json = json.dumps(merged, separators=(",", ":"))
    db.commit()

    actor = getattr(current_admin, "username", None) or getattr(current_admin, "email", None) or "admin"
    pushed = (
        bool(
            push_door_mode_to_edge(
                device.device_id,
                payload.mode,
                reason=payload.reason,
                actor=str(actor),
            )
        )
        if callable(push_door_mode_to_edge)
        else False
    )
    if push_sync_to_all_edges and background_tasks and not pushed:
        background_tasks.add_task(push_sync_to_all_edges)

    _record_door_audit(
        db,
        current_admin=current_admin,
        request=request,
        action=f"device.door_mode.{payload.mode.lower()}",
        target_type="device",
        target_id=device.device_id,
        result="success" if pushed else "queued",
        details={"mode": payload.mode, "reason": payload.reason, "pushed_over_ws": pushed},
    )
    if payload.mode in {"LOCKDOWN", "EVACUATION_UNLOCK"}:
        from app.services.security_alerts import security_alert_manager
        security_alert_manager.emit(
            event_type="EMERGENCY_OVERRIDE",
            severity="CRITICAL",
            title=f"Door {payload.mode.replace('_', ' ').title()}: {device.device_name}",
            message=f"{actor} set {device.device_name} ({device.device_id}) to {payload.mode}.",
            device_id=device.device_id,
            device_name=device.device_name,
            metadata={"mode": payload.mode, "actor": str(actor), "reason": payload.reason},
        )
    return {
        "device_id": device.device_id,
        "door_mode": payload.mode,
        "pushed_over_ws": pushed,
    }


@router.post("/devices/{device_id}/command")
def send_device_command(
    device_id: str,
    payload: schemas.DeviceCommandRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_super_admin),
):
    """Send a remote fleet management command (force_sync, restart_service, reboot) to an online edge device."""
    device = db.query(Device).filter_by(device_id=device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    actor = getattr(current_admin, "username", None) or getattr(current_admin, "email", None) or "super_admin"
    pushed = (
        bool(push_device_command_to_edge(device.device_id, payload.command, actor=str(actor)))
        if callable(push_device_command_to_edge)
        else False
    )
    _record_door_audit(
        db,
        current_admin=current_admin,
        request=request,
        action=f"device.command.{payload.command}",
        target_type="device",
        target_id=device.device_id,
        result="success" if pushed else "offline",
        details={"command": payload.command, "pushed_over_ws": pushed},
    )
    if not pushed:
        raise HTTPException(
            status_code=503,
            detail="Device is not currently connected over WebSocket; command could not be delivered.",
        )
    return {
        "device_id": device.device_id,
        "command": payload.command,
        "pushed_over_ws": True,
    }


@router.post("/emergency/door-mode")
def set_campus_emergency_door_mode(
    payload: schemas.CampusEmergencyModeRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    """Broadcast an emergency LOCKDOWN, EVACUATION_UNLOCK, or NORMAL restore across access-control doors."""
    query = db.query(Device).filter(Device.is_active == True)  # noqa: E712
    if payload.building_id is not None:
        query = (
            query.join(Node, Device.node_id == Node.node_id)
            .join(Floorplan, Node.floorplan_id == Floorplan.floorplan_id)
            .filter(Floorplan.building_id == payload.building_id)
        )
    devices = [
        d for d in query.all()
        if str(getattr(d, "device_type", "") or "").upper() not in {"SURVEILLANCE_CAM", "SURVEILLANCE_HUB"}
    ]

    actor = getattr(current_admin, "username", None) or getattr(current_admin, "email", None) or "admin"
    pushed_ids: list[str] = []
    queued_ids: list[str] = []

    for device in devices:
        saved = {}
        if getattr(device, "access_config_json", None):
            try:
                saved = json.loads(device.access_config_json)
            except Exception:
                saved = {}
        saved["door_mode"] = payload.mode
        merged = schemas.AccessControlConfigSchema(**saved).model_dump()
        device.access_config_json = json.dumps(merged, separators=(",", ":"))

    db.commit()

    for device in devices:
        pushed = (
            bool(
                push_door_mode_to_edge(
                    device.device_id,
                    payload.mode,
                    reason=payload.reason or f"campus_{payload.mode.lower()}",
                    actor=str(actor),
                )
            )
            if callable(push_door_mode_to_edge)
            else False
        )
        if pushed:
            pushed_ids.append(device.device_id)
        else:
            queued_ids.append(device.device_id)

    _record_door_audit(
        db,
        current_admin=current_admin,
        request=request,
        action=f"campus.emergency.{payload.mode.lower()}",
        target_type="building" if payload.building_id is not None else "campus",
        target_id=str(payload.building_id) if payload.building_id is not None else "all",
        result="success",
        details={
            "mode": payload.mode,
            "reason": payload.reason,
            "total_devices": len(devices),
            "pushed_count": len(pushed_ids),
            "queued_count": len(queued_ids),
        },
    )
    if payload.mode in {"LOCKDOWN", "EVACUATION_UNLOCK"}:
        from app.services.security_alerts import security_alert_manager
        security_alert_manager.emit(
            event_type="EMERGENCY_OVERRIDE",
            severity="CRITICAL",
            title=f"Campus-Wide {payload.mode.replace('_', ' ').title()}",
            message=f"{actor} triggered {payload.mode} across {len(devices)} access-control doors ({len(pushed_ids)} pushed live).",
            device_id="campus",
            device_name="All Campus Doors",
            metadata={"mode": payload.mode, "total_devices": len(devices), "pushed_count": len(pushed_ids)},
        )
    return {
        "mode": payload.mode,
        "building_id": payload.building_id,
        "total_devices": len(devices),
        "pushed_over_ws": pushed_ids,
        "queued_for_reconnect": queued_ids,
    }


@router.post("/devices/{device_id}/rotate-credential")
def rotate_device_credential(device_id: str, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    device = db.query(Device).filter_by(device_id=device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    secret = generate_device_secret()
    device.device_secret_ciphertext = encrypt_device_secret(secret)
    device.credential_rotated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.commit()
    pushed_over_ws = bool(push_rotate_secret_to_edge(device.device_id, secret)) if callable(push_rotate_secret_to_edge) else False
    return {
        "device_id": device.device_id,
        "provisioned_secret": secret,
        "pushed_over_ws": pushed_over_ws,
        "warning": "Store this secret in deployment secret storage; it will not be shown again.",
    }

@router.put("/devices/{device_id}", response_model=schemas.DeviceResponse)
def update_device(device_id: str, device_in: schemas.DeviceUpdate, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    device = db.query(Device).filter_by(device_id=device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
        
    # Check node if updated
    if device_in.node_id is not None:
        node = db.query(Node).filter_by(node_id=device_in.node_id).first()
        if not node:
            raise HTTPException(status_code=400, detail="Node ID does not exist")

    old_parent_id = device.parent_device_id
    updates = device_in.model_dump(exclude_unset=True, exclude={"allowed_role_ids", "stream_source"})

    next_type = getattr(updates.get("device_type", device.device_type), "value", str(updates.get("device_type", device.device_type))).upper()
    if "parent_device_id" in updates:
        new_parent = (updates["parent_device_id"] or "").strip() or None
        if new_parent:
            if next_type != "SURVEILLANCE_CAM":
                raise HTTPException(
                    status_code=400,
                    detail="Only SURVEILLANCE_CAM devices can be attached to a SURVEILLANCE_HUB",
                )
            if new_parent == device_id:
                raise HTTPException(status_code=400, detail="Device cannot be its own parent hub")
            parent_dev = db.query(Device).filter_by(device_id=new_parent).first()
            if not parent_dev or str(getattr(parent_dev, "device_type", "") or "").upper() != "SURVEILLANCE_HUB":
                raise HTTPException(status_code=400, detail="Parent device must be an existing SURVEILLANCE_HUB")
        updates["parent_device_id"] = new_parent

    for field, val in updates.items():
        setattr(device, field, val)

    if "stream_source" in device_in.model_fields_set:
        raw_src = (device_in.stream_source or "").strip()
        device.stream_source_ciphertext = encrypt_device_secret(raw_src) if raw_src else None

    if device_in.allowed_role_ids is not None:
        db.query(DeviceRBAC).filter_by(device_id=device_id).delete()
        for r_id in device_in.allowed_role_ids:
            role = db.query(Role).filter_by(role_id=r_id).first()
            if role:
                db.add(DeviceRBAC(device_id=device_id, role_id=r_id))
        
    db.commit()
    db.refresh(device)
    for affected_hub in {old_parent_id, device.parent_device_id}:
        if affected_hub:
            _notify_hub_cameras_changed(db, affected_hub)
    resp = _serialize_device_response(device)
    if push_sync_to_all_edges and background_tasks:
        background_tasks.add_task(push_sync_to_all_edges)
    return resp

@router.post("/devices/{device_id}/heartbeat")
def record_heartbeat(device_id: str, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    device = db.query(Device).filter_by(device_id=device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    ws_online = bool(is_device_ws_connected(device_id)) if callable(is_device_ws_connected) else False
    recent_inbound = bool(device.last_heartbeat and (now - device.last_heartbeat).total_seconds() <= 120)
    if ws_online or recent_inbound:
        if ws_online:
            device.last_heartbeat = now
            db.commit()
            db.refresh(device)
        return {
            "device_id": device_id,
            "status": "active",
            "last_heartbeat": device.last_heartbeat,
            "ws_connected": ws_online,
            "mode": "websocket" if ws_online else "inbound_heartbeat",
        }

    if not (device.ip_address or "").strip():
        raise HTTPException(status_code=502, detail="Device is offline (no active WebSocket or recent heartbeat).")

    base_url = _device_base_url(device.ip_address)
    probe = _probe_device(base_url)
    if not probe["ok"]:
        raise HTTPException(
            status_code=502,
            detail="Device is offline."
        )

    device.last_heartbeat = now
    db.commit()
    db.refresh(device)
    return {
        "device_id": device_id,
        "status": "active",
        "last_heartbeat": device.last_heartbeat,
        "checked_url": probe["url"],
        "status_code": probe["status_code"],
    }

@router.delete("/devices/{device_id}")
def delete_device(device_id: str, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    device = db.query(Device).filter_by(device_id=device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")

    # Authentication and surveillance logs are audit records and deliberately
    # retain their device reference. Preserve those records by deactivating a
    # device instead of deleting it when history exists.
    parent_hub_id = device.parent_device_id
    auth_log_count = db.query(AuthenticationLog).filter_by(device_id=device_id).count()
    surveillance_log_count = db.query(SurveillanceLog).filter_by(device_id=device_id).count()
    if auth_log_count or surveillance_log_count:
        device.is_active = False
        db.commit()
        if parent_hub_id:
            _notify_hub_cameras_changed(db, parent_hub_id)
        return {
            "detail": "Device deactivated because audit logs reference it; audit history was preserved.",
            "device_id": device_id,
            "deleted": False,
            "deactivated": True,
        }

    try:
        db.delete(device)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Device cannot be deleted because another record references it. Deactivate it instead.",
        ) from exc
    if parent_hub_id:
        _notify_hub_cameras_changed(db, parent_hub_id)
    return {"detail": "Device deleted successfully"}


# ==========================================
# ENTERPRISE OPERATIONS: EXCEPTIONS, DEVICE DETAIL, RBAC MATRIX & PAGINATED LOGS
# ==========================================
@router.get("/overview-exceptions")
def get_overview_exceptions(db: Session = Depends(get_db), current_admin=Depends(get_current_admin)):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    online_cutoff = now - timedelta(minutes=5)
    since_24h = now - timedelta(hours=24)
    expiry_cutoff = now + timedelta(hours=48)

    alerts = []
    if current_admin.admin_type != "CONTENT_ADMIN":
        offline_devices = (
            db.query(Device)
            .filter(Device.is_active.is_(True), or_(Device.last_heartbeat.is_(None), Device.last_heartbeat < online_cutoff))
            .limit(10)
            .all()
        )
        if offline_devices:
            alerts.append({
                "id": "offline-devices",
                "severity": "critical",
                "title": f"{len(offline_devices)} active device(s) offline",
                "description": ", ".join(d.device_name for d in offline_devices[:4]) + ("..." if len(offline_devices) > 4 else ""),
                "action_label": "Inspect Devices",
                "action_path": "/dashboard/devices",
            })

        spoof_24h = (
            db.query(func.count(AuthenticationLog.log_id))
            .filter(AuthenticationLog.timestamp >= since_24h, AuthenticationLog.auth_status == "SPOOFING")
            .scalar()
            or 0
        )
        if spoof_24h > 0:
            alerts.append({
                "id": "spoofing-alerts",
                "severity": "critical",
                "title": f"{spoof_24h} spoofing attempt(s) detected in 24h",
                "description": "Review failed liveness checks in Access Logs.",
                "action_label": "Review Spoof Logs",
                "action_path": "/dashboard/access-logs?status=SPOOFING",
            })

        face_exists = exists().where(UserFaceEmbedding.user_id == User.user_id)
        unenrolled_active = (
            db.query(func.count(User.user_id))
            .filter(User.is_active.is_(True), ~face_exists)
            .scalar()
            or 0
        )
        if unenrolled_active > 0:
            alerts.append({
                "id": "unenrolled-users",
                "severity": "warning",
                "title": f"{unenrolled_active} active user(s) missing Face ID",
                "description": "These accounts cannot unlock biometric doors until enrolled.",
                "action_label": "View Unenrolled",
                "action_path": "/dashboard/users?status=ACTIVE&face_status=NOT_ENROLLED",
            })

        expiring_visitors = (
            db.query(func.count(Visitor.visitor_id))
            .filter(Visitor.access_expiry.isnot(None), Visitor.access_expiry <= expiry_cutoff)
            .scalar()
            or 0
        )
        if expiring_visitors > 0:
            alerts.append({
                "id": "expiring-visitors",
                "severity": "info",
                "title": f"{expiring_visitors} visitor pass(es) expired or expiring within 48h",
                "description": "Verify whether temporary visitor credentials should be extended or deactivated.",
                "action_label": "Review Visitors",
                "action_path": "/dashboard/users?role_id=5",
            })

    # 7-day auth activity time series
    series = []
    if current_admin.admin_type != "CONTENT_ADMIN":
        start_day = (now - timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0)
        logs = (
            db.query(AuthenticationLog.timestamp, AuthenticationLog.auth_status)
            .filter(AuthenticationLog.timestamp >= start_day)
            .all()
        )
        buckets = {}
        for i in range(7):
            day_key = (start_day + timedelta(days=i)).strftime("%Y-%m-%d")
            buckets[day_key] = {"date": day_key, "label": (start_day + timedelta(days=i)).strftime("%b %d"), "success": 0, "failed": 0}
        for ts, st in logs:
            if not ts:
                continue
            key = ts.strftime("%Y-%m-%d")
            if key in buckets:
                if st == "SUCCESS":
                    buckets[key]["success"] += 1
                else:
                    buckets[key]["failed"] += 1
        series = list(buckets.values())

    return {"alerts": alerts, "auth_series_7d": series}


@router.get("/devices/{device_id}/detail")
def get_device_detail(device_id: str, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    dev = (
        db.query(Device)
        .options(
            joinedload(Device.device_rbac),
            joinedload(Device.node).joinedload(Node.floorplan).joinedload(Floorplan.building),
        )
        .filter(Device.device_id == device_id)
        .first()
    )
    if not dev:
        raise HTTPException(status_code=404, detail="Device not found")

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    since_24h = now - timedelta(hours=24)
    online_cutoff = now - timedelta(minutes=5)
    is_online = bool(dev.is_active and dev.last_heartbeat and dev.last_heartbeat >= online_cutoff)

    recent_logs = (
        db.query(AuthenticationLog)
        .options(joinedload(AuthenticationLog.user))
        .filter(AuthenticationLog.device_id == device_id)
        .order_by(AuthenticationLog.timestamp.desc())
        .limit(25)
        .all()
    )
    attempts_24h = db.query(func.count(AuthenticationLog.log_id)).filter(
        AuthenticationLog.device_id == device_id, AuthenticationLog.timestamp >= since_24h
    ).scalar() or 0
    failures_24h = db.query(func.count(AuthenticationLog.log_id)).filter(
        AuthenticationLog.device_id == device_id,
        AuthenticationLog.timestamp >= since_24h,
        AuthenticationLog.auth_status != "SUCCESS",
    ).scalar() or 0

    node_policies = resolve_all_node_policies(db)
    device_policies = resolve_all_device_policies(db)
    node_pol = node_policies.get(dev.node_id)
    dev_pol = device_policies.get(dev.device_id)

    node_rbac_ids = sorted(node_pol["direct_role_ids"]) if node_pol else []
    node_effective_role_ids = sorted(node_pol["effective_role_ids"]) if node_pol else []
    node_group_ids = list(node_pol["group_ids"]) if node_pol else []
    node_direct_user_ids = sorted(node_pol["direct_user_ids"]) if node_pol else []
    node_effective_user_ids = sorted(node_pol["effective_user_ids"]) if node_pol else []

    dev_rbac_ids = sorted(dev_pol["direct_role_ids"]) if dev_pol else []
    dev_effective_role_ids = sorted(dev_pol["effective_role_ids"]) if dev_pol else []
    dev_group_ids = list(dev_pol["group_ids"]) if dev_pol else []
    dev_direct_user_ids = sorted(dev_pol["direct_user_ids"]) if dev_pol else []
    dev_effective_user_ids = sorted(dev_pol["effective_user_ids"]) if dev_pol else []
    uses_override = bool(dev_pol and dev_pol["uses_override"])

    user_ids_to_load = set(dev_direct_user_ids) | set(node_direct_user_ids)
    users_by_id = {}
    if user_ids_to_load:
        for u in db.query(User).filter(User.user_id.in_(user_ids_to_load)).all():
            users_by_id[u.user_id] = {"user_id": u.user_id, "full_name": u.full_name, "email": u.email}

    return {
        "device": {
            "device_id": dev.device_id,
            "device_name": dev.device_name,
            "device_type": dev.device_type,
            "node_id": dev.node_id,
            "room_label": dev.node.room_label if dev.node else None,
            "floor_level": dev.node.floorplan.floor_level if dev.node and dev.node.floorplan else None,
            "building_name": dev.node.floorplan.building.building_name if dev.node and dev.node.floorplan and dev.node.floorplan.building else None,
            "ip_address": dev.ip_address,
            "callback_url": dev.callback_url,
            "is_active": dev.is_active,
            "is_online": is_online,
            "last_heartbeat": dev.last_heartbeat.isoformat() if dev.last_heartbeat else None,
            "installed_at": dev.installed_at.isoformat() if dev.installed_at else None,
            "credential_rotated_at": dev.credential_rotated_at.isoformat() if dev.credential_rotated_at else None,
            "allowed_role_ids": dev_rbac_ids,
            "effective_role_ids": dev_effective_role_ids,
            "inherited_node_role_ids": node_effective_role_ids,
            "assigned_group_ids": dev_group_ids,
            "inherited_node_group_ids": node_group_ids,
            "allowed_user_ids": dev_direct_user_ids,
            "allowed_users": [users_by_id[uid] for uid in dev_direct_user_ids if uid in users_by_id],
            "effective_user_ids": dev_effective_user_ids,
            "inherited_node_user_ids": node_effective_user_ids,
            "inherited_node_users": [users_by_id[uid] for uid in node_direct_user_ids if uid in users_by_id],
            "uses_device_override": uses_override,
        },
        "metrics_24h": {
            "attempts": attempts_24h,
            "failures": failures_24h,
            "success_rate": round(((attempts_24h - failures_24h) / attempts_24h) * 100, 1) if attempts_24h else 100.0,
        },
        "recent_logs": [
            {
                "log_id": l.log_id,
                "user_id": l.user_id,
                "email": l.user.email if l.user else None,
                "full_name": l.user.full_name if l.user else "Unknown",
                "auth_status": l.auth_status,
                "confidence_score": l.confidence_score,
                "reason": l.reason or l.decision_reason,
                "timestamp": l.timestamp.isoformat() if l.timestamp else None,
            }
            for l in recent_logs
        ],
    }



__all__ = [name for name in list(globals()) if not name.startswith("__")]
