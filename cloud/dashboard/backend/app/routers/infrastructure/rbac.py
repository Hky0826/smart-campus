"""Device/Node/Edge RBAC rules and unified RBAC matrix toggle endpoints."""

from fastapi import APIRouter

from .common import *  # noqa: F401,F403

router = APIRouter()

# ==========================================
# DEVICE RBAC CLEARANCE MATRIX CRUD
# ==========================================
@router.get("/device-rbac", response_model=List[schemas.DeviceRBACBase])
def list_device_rbac(device_id: Optional[str] = None, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    query = db.query(DeviceRBAC)
    if device_id:
        query = query.filter_by(device_id=device_id)
    return query.all()

@router.post("/device-rbac", response_model=schemas.DeviceRBACBase)
def grant_device_clearance(rbac_in: schemas.DeviceRBACBase, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    device = db.query(Device).filter_by(device_id=rbac_in.device_id).first()
    if not device:
        raise HTTPException(status_code=400, detail="Device not found")
    role = db.query(Role).filter_by(role_id=rbac_in.role_id).first()
    if not role:
        raise HTTPException(status_code=400, detail="Role not found")
        
    existing = db.query(DeviceRBAC).filter_by(device_id=rbac_in.device_id, role_id=rbac_in.role_id).first()
    if existing:
        raise HTTPException(status_code=400, detail="Device clearance rule already exists")
        
    rbac = DeviceRBAC(device_id=rbac_in.device_id, role_id=rbac_in.role_id)
    db.add(rbac)
    db.commit()
    if push_sync_to_all_edges and background_tasks:
        background_tasks.add_task(push_sync_to_all_edges)
    return rbac

@router.delete("/device-rbac/{device_id}/{role_id}")
def revoke_device_clearance(device_id: str, role_id: int, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    rbac = db.query(DeviceRBAC).filter_by(device_id=device_id, role_id=role_id).first()
    if not rbac:
        raise HTTPException(status_code=404, detail="Device clearance rule not found")
    db.delete(rbac)
    db.commit()
    if push_sync_to_all_edges and background_tasks:
        background_tasks.add_task(push_sync_to_all_edges)
    return {"detail": "Device clearance rule revoked successfully"}

@router.put("/devices/{device_id}/rbac", response_model=List[int])
def set_device_clearance(device_id: str, role_ids: List[int], background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    device = db.query(Device).filter_by(device_id=device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    db.query(DeviceRBAC).filter_by(device_id=device_id).delete()
    for r_id in role_ids:
        role = db.query(Role).filter_by(role_id=r_id).first()
        if role:
            db.add(DeviceRBAC(device_id=device_id, role_id=r_id))
    db.commit()
    if push_sync_to_all_edges and background_tasks:
        background_tasks.add_task(push_sync_to_all_edges)
    return role_ids

# ==========================================
# NODE RBAC CLEARANCE MATRIX CRUD
# ==========================================
@router.get("/node-rbac", response_model=List[schemas.NodeRBACBase])
def list_node_rbac(db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    return db.query(NodeRBAC).all()

@router.post("/node-rbac", response_model=schemas.NodeRBACBase)
def grant_node_clearance(rbac_in: schemas.NodeRBACBase, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    # Verify node and role exist
    node = db.query(Node).filter_by(node_id=rbac_in.node_id).first()
    if not node:
        raise HTTPException(status_code=400, detail="Node not found")
    role = db.query(Role).filter_by(role_id=rbac_in.role_id).first()
    if not role:
        raise HTTPException(status_code=400, detail="Role not found")
        
    existing = db.query(NodeRBAC).filter_by(node_id=rbac_in.node_id, role_id=rbac_in.role_id).first()
    if existing:
        raise HTTPException(status_code=400, detail="Clearance rule already exists")
        
    rbac = NodeRBAC(node_id=rbac_in.node_id, role_id=rbac_in.role_id)
    db.add(rbac)
    db.commit()
    return rbac

@router.delete("/node-rbac/{node_id}/{role_id}")
def revoke_node_clearance(node_id: int, role_id: int, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    rbac = db.query(NodeRBAC).filter_by(node_id=node_id, role_id=role_id).first()
    if not rbac:
        raise HTTPException(status_code=404, detail="Clearance rule not found")
    db.delete(rbac)
    db.commit()
    return {"detail": "Clearance rule revoked successfully"}

# ==========================================
# EDGE RBAC CLEARANCE MATRIX CRUD
# ==========================================
@router.get("/edge-rbac", response_model=List[schemas.EdgeRBACBase])
def list_edge_rbac(db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    return db.query(EdgeRBAC).all()

@router.post("/edge-rbac", response_model=schemas.EdgeRBACBase)
def grant_edge_clearance(rbac_in: schemas.EdgeRBACBase, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    # Verify edge and role exist
    edge = db.query(Edge).filter_by(edge_id=rbac_in.edge_id).first()
    if not edge:
        raise HTTPException(status_code=400, detail="Edge not found")
    role = db.query(Role).filter_by(role_id=rbac_in.role_id).first()
    if not role:
        raise HTTPException(status_code=400, detail="Role not found")
        
    existing = db.query(EdgeRBAC).filter_by(edge_id=rbac_in.edge_id, role_id=rbac_in.role_id).first()
    if existing:
        raise HTTPException(status_code=400, detail="Path Clearance rule already exists")
        
    rbac = EdgeRBAC(edge_id=rbac_in.edge_id, role_id=rbac_in.role_id)
    db.add(rbac)
    db.commit()
    return rbac

@router.delete("/edge-rbac/{edge_id}/{role_id}")
def revoke_edge_clearance(edge_id: int, role_id: int, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    rbac = db.query(EdgeRBAC).filter_by(edge_id=edge_id, role_id=role_id).first()
    if not rbac:
        raise HTTPException(status_code=404, detail="Clearance rule not found")
    db.delete(rbac)
    db.commit()
    return {"detail": "Clearance rule revoked successfully"}


class RbacMatrixToggleRequest(BaseModel):
    target_type: str  # "node" | "device"
    target_id: str
    role_id: int
    allowed: bool


class RbacMatrixToggleGroupRequest(BaseModel):
    target_type: str  # "node" | "device"
    target_id: str
    group_id: int
    allowed: bool


class RbacMatrixToggleUserRequest(BaseModel):
    target_type: str  # "node" | "device"
    target_id: str
    user_id: int
    allowed: bool


@router.get("/rbac-matrix")
def get_rbac_matrix(db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    roles = db.query(Role).options(selectinload(Role.users)).order_by(Role.role_id.asc()).all()
    groups = (
        db.query(AccessGroup)
        .options(selectinload(AccessGroup.roles), selectinload(AccessGroup.users))
        .order_by(AccessGroup.group_id.asc())
        .all()
    )
    nodes = (
        db.query(Node)
        .options(joinedload(Node.floorplan).joinedload(Floorplan.building))
        .order_by(Node.node_id.asc())
        .all()
    )
    def _is_corridor_node(n: Node) -> bool:
        if (n.node_type or "").strip().upper() == "CORRIDOR":
            return True
        lbl = (n.room_label or "").strip().lower()
        return lbl == "corridor" or lbl.startswith("corridor ") or lbl.startswith("corridor-")

    nodes = [n for n in nodes if not _is_corridor_node(n)]
    devices = db.query(Device).order_by(Device.device_id.asc()).all()

    node_policies = resolve_all_node_policies(db)
    device_policies = resolve_all_device_policies(db)
    _, _, group_dynamic_users, _ = _load_group_memberships_detailed(db)

    direct_user_ids: set[int] = set()
    for pol in node_policies.values():
        direct_user_ids.update(pol["direct_user_ids"])
    for pol in device_policies.values():
        direct_user_ids.update(pol["direct_user_ids"])

    users_by_id = {}
    if direct_user_ids:
        for u in db.query(User).filter(User.user_id.in_(direct_user_ids)).all():
            users_by_id[u.user_id] = {"user_id": u.user_id, "full_name": u.full_name, "email": u.email}

    def _node_entry(n: Node):
        pol = node_policies.get(n.node_id)
        d_uids = sorted(pol["direct_user_ids"]) if pol else []
        return {
            "node_id": n.node_id,
            "room_label": n.room_label or f"Node #{n.node_id}",
            "node_type": n.node_type,
            "floor_level": n.floorplan.floor_level if n.floorplan else None,
            "building_name": n.floorplan.building.building_name if n.floorplan and n.floorplan.building else "Unassigned",
            "group_ids": list(pol["group_ids"]) if pol else [],
            "role_ids": sorted(pol["direct_role_ids"]) if pol else [],
            "group_role_ids": sorted(pol["group_role_ids"]) if pol else [],
            "effective_role_ids": sorted(pol["effective_role_ids"]) if pol else [],
            "user_ids": d_uids,
            "direct_users": [users_by_id[uid] for uid in d_uids if uid in users_by_id],
        }

    def _device_entry(d: Device):
        pol = device_policies.get(d.device_id)
        n_pol = node_policies.get(d.node_id)
        d_uids = sorted(pol["direct_user_ids"]) if pol else []
        n_uids = sorted(n_pol["direct_user_ids"]) if n_pol else []
        return {
            "device_id": d.device_id,
            "device_name": d.device_name,
            "device_type": d.device_type,
            "node_id": d.node_id,
            "is_active": d.is_active,
            "uses_device_override": bool(pol and pol["uses_override"]),
            "group_ids": list(pol["group_ids"]) if pol else [],
            "inherited_group_ids": list(n_pol["group_ids"]) if n_pol else [],
            "role_ids": sorted(pol["direct_role_ids"]) if pol else [],
            "group_role_ids": sorted(pol["group_role_ids"]) if pol else [],
            "effective_role_ids": sorted(pol["effective_role_ids"]) if pol else [],
            "inherited_role_ids": sorted(n_pol["effective_role_ids"]) if n_pol else [],
            "user_ids": d_uids,
            "direct_users": [users_by_id[uid] for uid in d_uids if uid in users_by_id],
            "inherited_user_ids": sorted(n_pol["effective_user_ids"]) if n_pol else [],
            "inherited_users": [users_by_id[uid] for uid in n_uids if uid in users_by_id],
        }

    return {
        "roles": [
            {
                "role_id": r.role_id,
                "role_name": r.role_name,
                "user_count": len(r.users or []),
            }
            for r in roles
        ],
        "groups": [
            {
                "group_id": g.group_id,
                "group_name": g.group_name,
                "description": g.description,
                "role_ids": sorted([r.role_id for r in (g.roles or [])]),
                "role_names": [r.role_name for r in sorted(g.roles or [], key=lambda x: x.role_id)],
                "user_ids": sorted([u.user_id for u in (g.users or [])]),
                "user_count": len(g.users or []),
                "membership_rules": parse_membership_rules(getattr(g, "membership_rules", None)),
                "rule_summaries": build_rule_summaries(db, getattr(g, "membership_rules", None)),
                "dynamic_user_count": len(group_dynamic_users.get(g.group_id, set())),
            }
            for g in groups
        ],
        "nodes": [_node_entry(n) for n in nodes],
        "devices": [_device_entry(d) for d in devices],
    }


@router.put("/rbac-matrix/toggle")
def toggle_rbac_matrix(
    payload: RbacMatrixToggleRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    role = db.query(Role).filter_by(role_id=payload.role_id).first()
    if not role:
        raise HTTPException(status_code=404, detail="Role not found")

    if payload.target_type == "node":
        node_id = int(payload.target_id)
        existing = db.query(NodeRBAC).filter_by(node_id=node_id, role_id=payload.role_id).first()
        if payload.allowed and not existing:
            db.add(NodeRBAC(node_id=node_id, role_id=payload.role_id))
        elif not payload.allowed and existing:
            db.delete(existing)
    elif payload.target_type == "device":
        device_id = str(payload.target_id)
        existing = db.query(DeviceRBAC).filter_by(device_id=device_id, role_id=payload.role_id).first()
        if payload.allowed and not existing:
            db.add(DeviceRBAC(device_id=device_id, role_id=payload.role_id))
        elif not payload.allowed and existing:
            db.delete(existing)
    else:
        raise HTTPException(status_code=400, detail="target_type must be 'node' or 'device'")

    record_audit(
        db,
        actor_user_id=current_admin.user_id,
        action="rbac_matrix_toggle",
        target_type=payload.target_type,
        target_id=payload.target_id,
        result="success",
        details={"role_id": payload.role_id, "role_name": role.role_name, "allowed": payload.allowed},
    )
    db.commit()
    if push_sync_to_all_edges:
        background_tasks.add_task(push_sync_to_all_edges)
    return {"ok": True, "target_type": payload.target_type, "target_id": payload.target_id, "role_id": payload.role_id, "allowed": payload.allowed}


@router.put("/rbac-matrix/toggle-group")
def toggle_rbac_matrix_group(
    payload: RbacMatrixToggleGroupRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    group = db.query(AccessGroup).filter_by(group_id=payload.group_id).first()
    if not group:
        raise HTTPException(status_code=404, detail="Access group not found")

    if payload.target_type == "node":
        node_id = int(payload.target_id)
        node = db.query(Node).filter_by(node_id=node_id).first()
        if not node:
            raise HTTPException(status_code=404, detail="Node not found")
        existing = db.query(NodeAccessGroup).filter_by(node_id=node_id, group_id=payload.group_id).first()
        if payload.allowed and not existing:
            db.add(NodeAccessGroup(node_id=node_id, group_id=payload.group_id))
        elif not payload.allowed and existing:
            db.delete(existing)
    elif payload.target_type == "device":
        device_id = str(payload.target_id)
        device = db.query(Device).filter_by(device_id=device_id).first()
        if not device:
            raise HTTPException(status_code=404, detail="Device not found")
        existing = db.query(DeviceAccessGroup).filter_by(device_id=device_id, group_id=payload.group_id).first()
        if payload.allowed and not existing:
            db.add(DeviceAccessGroup(device_id=device_id, group_id=payload.group_id))
        elif not payload.allowed and existing:
            db.delete(existing)
    else:
        raise HTTPException(status_code=400, detail="target_type must be 'node' or 'device'")

    record_audit(
        db,
        actor_user_id=current_admin.user_id,
        action="rbac_matrix_toggle_group",
        target_type=payload.target_type,
        target_id=payload.target_id,
        result="success",
        details={"group_id": payload.group_id, "group_name": group.group_name, "allowed": payload.allowed},
    )
    db.commit()
    if push_sync_to_all_edges:
        background_tasks.add_task(push_sync_to_all_edges)
    return {"ok": True, "target_type": payload.target_type, "target_id": payload.target_id, "group_id": payload.group_id, "allowed": payload.allowed}


@router.put("/rbac-matrix/toggle-user")
def toggle_rbac_matrix_user(
    payload: RbacMatrixToggleUserRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    user = db.query(User).filter_by(user_id=payload.user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    if payload.target_type == "node":
        node_id = int(payload.target_id)
        node = db.query(Node).filter_by(node_id=node_id).first()
        if not node:
            raise HTTPException(status_code=404, detail="Node not found")
        existing = db.query(NodeUserAccess).filter_by(node_id=node_id, user_id=payload.user_id).first()
        if payload.allowed and not existing:
            db.add(NodeUserAccess(node_id=node_id, user_id=payload.user_id))
        elif not payload.allowed and existing:
            db.delete(existing)
    elif payload.target_type == "device":
        device_id = str(payload.target_id)
        device = db.query(Device).filter_by(device_id=device_id).first()
        if not device:
            raise HTTPException(status_code=404, detail="Device not found")
        existing = db.query(DeviceUserAccess).filter_by(device_id=device_id, user_id=payload.user_id).first()
        if payload.allowed and not existing:
            db.add(DeviceUserAccess(device_id=device_id, user_id=payload.user_id))
        elif not payload.allowed and existing:
            db.delete(existing)
    else:
        raise HTTPException(status_code=400, detail="target_type must be 'node' or 'device'")

    record_audit(
        db,
        actor_user_id=current_admin.user_id,
        action="rbac_matrix_toggle_user",
        target_type=payload.target_type,
        target_id=payload.target_id,
        result="success",
        details={"user_id": payload.user_id, "email": user.email, "allowed": payload.allowed},
    )
    db.commit()
    if push_sync_to_all_edges:
        background_tasks.add_task(push_sync_to_all_edges)
    return {"ok": True, "target_type": payload.target_type, "target_id": payload.target_id, "user_id": payload.user_id, "allowed": payload.allowed}


__all__ = [name for name in list(globals()) if not name.startswith("__")]
