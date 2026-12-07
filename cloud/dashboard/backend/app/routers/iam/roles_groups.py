"""Roles governance and Access Groups CRUD endpoints."""

from fastapi import APIRouter

from .common import *  # noqa: F401,F403

router = APIRouter()

# ==========================================
# ROLES GOVERNANCE (5 Fixed Core Institutional Roles)
# ==========================================
@router.get("/roles", response_model=List[schemas.RoleResponse])
def list_roles(db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    return db.query(Role).order_by(Role.role_id.asc()).all()


@router.post("/roles", response_model=schemas.RoleResponse)
def create_role(role_in: schemas.RoleCreate, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    raise HTTPException(
        status_code=403,
        detail=(
            "Custom role creation is disabled. Core institutional roles are fixed; "
            "use Access Groups with dynamic rules for fine-grained access control."
        ),
    )


@router.put("/roles/{role_id}", response_model=schemas.RoleResponse)
def update_role(
    role_id: int,
    role_in: schemas.RoleUpdate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    role = db.query(Role).filter_by(role_id=role_id).first()
    if not role:
        raise HTTPException(status_code=404, detail="Role not found")

    is_protected = bool(getattr(role, "is_system", False)) or role.role_name.upper() in SYSTEM_ROLE_NAMES
    if role_in.role_name is not None:
        role_name_upper = role_in.role_name.strip().upper()
        if is_protected and role_name_upper != role.role_name.upper():
            raise HTTPException(status_code=400, detail="System role names cannot be modified")
        if not role_name_upper:
            raise HTTPException(status_code=400, detail="Role name cannot be empty")
        existing = db.query(Role).filter_by(role_name=role_name_upper).first()
        if existing and existing.role_id != role_id:
            raise HTTPException(status_code=400, detail="Role name already registered")
        role.role_name = role_name_upper

    if role_in.description is not None:
        role.description = role_in.description

    record_audit(
        db,
        actor_user_id=current_admin.user_id,
        action="role_updated",
        target_type="role",
        target_id=str(role.role_id),
        result="success",
        details={"role_name": role.role_name, "description": role.description},
    )
    db.commit()
    db.refresh(role)
    _schedule_edge_sync(background_tasks)
    return role


@router.delete("/roles/{role_id}")
def delete_role(
    role_id: int,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    role = db.query(Role).filter_by(role_id=role_id).first()
    if not role:
        raise HTTPException(status_code=404, detail="Role not found")
    if bool(getattr(role, "is_system", False)) or role.role_name.upper() in SYSTEM_ROLE_NAMES:
        raise HTTPException(status_code=403, detail="System roles cannot be deleted")
    user_count = len(role.users)
    if user_count > 0:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot delete role: {user_count} active user(s) are associated with this role",
        )
    role_name = role.role_name
    db.delete(role)
    record_audit(
        db,
        actor_user_id=current_admin.user_id,
        action="role_deleted",
        target_type="role",
        target_id=str(role_id),
        result="success",
        details={"role_name": role_name},
    )
    db.commit()
    _schedule_edge_sync(background_tasks)
    return {"detail": "Role deleted successfully"}

# ==========================================
# ACCESS GROUPS CRUD (SYSTEM_ADMIN or SUPER_ADMIN)
# ==========================================
def _validate_and_normalize_membership_rules(
    db: Session,
    rules: Optional[List[schemas.AccessGroupRule]],
) -> List[dict]:
    if not rules:
        return []
    known_roles = {r.role_name.upper() for r in db.query(Role).all()}
    known_faculties = {f.faculty_id for f in db.query(Faculty).all()}
    known_programmes = {p.programme_id for p in db.query(Programme).all()}
    known_departments = {d.department_id for d in db.query(Department).all()}
    known_courses = {c.course_id for c in db.query(Course).all()}

    normalized = parse_membership_rules(rules)
    if len(normalized) != len(rules):
        raise HTTPException(status_code=400, detail="Each membership rule must specify at least one condition")

    for rule in normalized:
        if "semester" in rule and "course_id" not in rule:
            raise HTTPException(status_code=400, detail="A rule specifying 'semester' must also specify 'course_id'")
        if "role_name" in rule and rule["role_name"] not in known_roles:
            raise HTTPException(status_code=400, detail=f"Unknown role_name '{rule['role_name']}' in membership rule")
        if "faculty_id" in rule and rule["faculty_id"] not in known_faculties:
            raise HTTPException(status_code=400, detail=f"Unknown faculty_id '{rule['faculty_id']}' in membership rule")
        if "programme_id" in rule and rule["programme_id"] not in known_programmes:
            raise HTTPException(status_code=400, detail=f"Unknown programme_id '{rule['programme_id']}' in membership rule")
        if "department_id" in rule and rule["department_id"] not in known_departments:
            raise HTTPException(status_code=400, detail=f"Unknown department_id '{rule['department_id']}' in membership rule")
        if "course_id" in rule and rule["course_id"] not in known_courses:
            raise HTTPException(status_code=400, detail=f"Unknown course_id '{rule['course_id']}' in membership rule")

    return normalized


def _serialize_access_group(
    group: AccessGroup,
    db: Optional[Session] = None,
    *,
    dynamic_user_ids: Optional[set[int]] = None,
    rule_summaries: Optional[List[str]] = None,
) -> schemas.AccessGroupResponse:
    parsed_rules = parse_membership_rules(getattr(group, "membership_rules", None))
    if dynamic_user_ids is None:
        dynamic_user_ids = evaluate_membership_rules(db, parsed_rules) if (db is not None and parsed_rules) else set()
    if rule_summaries is None:
        rule_summaries = build_rule_summaries(db, parsed_rules) if (db is not None and parsed_rules) else []

    static_user_ids = {u.user_id for u in (group.users or []) if u.is_active}
    role_user_ids = {u.user_id for r in (group.roles or []) for u in (r.users or []) if u.is_active}
    effective_user_ids = static_user_ids | role_user_ids | set(dynamic_user_ids)

    return schemas.AccessGroupResponse(
        group_id=group.group_id,
        group_name=group.group_name,
        description=group.description,
        created_at=group.created_at,
        updated_at=getattr(group, "updated_at", None),
        roles=[schemas.RoleResponse.model_validate(r) for r in sorted(group.roles or [], key=lambda x: x.role_id)],
        users=[
            schemas.AccessGroupUserSummary(
                user_id=u.user_id,
                full_name=u.full_name,
                email=u.email,
                is_active=u.is_active,
            )
            for u in sorted(group.users or [], key=lambda x: (x.given_name.lower(), x.family_name.lower()))
        ],
        membership_rules=[schemas.AccessGroupRule(**r) for r in parsed_rules],
        rule_summaries=rule_summaries,
        dynamic_user_count=len(dynamic_user_ids),
        effective_user_count=len(effective_user_ids),
        node_count=len(group.node_links or []),
        device_count=len(group.device_links or []),
    )


@router.get("/access-groups", response_model=List[schemas.AccessGroupResponse])
def list_access_groups(db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    groups = (
        db.query(AccessGroup)
        .options(
            selectinload(AccessGroup.roles).selectinload(Role.users),
            selectinload(AccessGroup.users),
            selectinload(AccessGroup.node_links),
            selectinload(AccessGroup.device_links),
        )
        .order_by(AccessGroup.group_id.asc())
        .all()
    )
    _, _, group_dynamic_users, _ = _load_group_memberships_detailed(db)
    return [
        _serialize_access_group(
            g,
            db,
            dynamic_user_ids=group_dynamic_users.get(g.group_id, set()),
        )
        for g in groups
    ]


@router.post("/access-groups/preview-rules", response_model=schemas.AccessGroupPreviewResponse)
def preview_access_group_rules(
    payload: schemas.AccessGroupPreviewRequest,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    unique_role_ids = sorted(set(payload.role_ids or []))
    unique_user_ids = sorted(set(payload.user_ids or []))
    roles = (
        db.query(Role).options(selectinload(Role.users)).filter(Role.role_id.in_(unique_role_ids)).all()
        if unique_role_ids
        else []
    )
    if len(roles) != len(unique_role_ids):
        raise HTTPException(status_code=400, detail="One or more role_ids do not exist")
    users = db.query(User).filter(User.user_id.in_(unique_user_ids)).all() if unique_user_ids else []
    if len(users) != len(unique_user_ids):
        raise HTTPException(status_code=400, detail="One or more user_ids do not exist")

    normalized_rules = _validate_and_normalize_membership_rules(db, payload.membership_rules)
    dynamic_user_ids = evaluate_membership_rules(db, normalized_rules) if normalized_rules else set()
    role_user_ids = {u.user_id for r in roles for u in (r.users or []) if u.is_active}
    static_user_ids = {u.user_id for u in users if u.is_active}
    combined_ids = role_user_ids | static_user_ids | dynamic_user_ids

    matched_users = (
        db.query(User)
        .filter(User.user_id.in_(combined_ids), User.is_active.is_(True))
        .all()
        if combined_ids
        else []
    )
    matched_users_sorted = sorted(matched_users, key=lambda x: (x.given_name.lower(), x.family_name.lower(), x.user_id))
    return schemas.AccessGroupPreviewResponse(
        total_matched=len(matched_users_sorted),
        role_matched_count=len(role_user_ids),
        dynamic_matched_count=len(dynamic_user_ids),
        static_user_count=len(static_user_ids),
        rule_summaries=build_rule_summaries(db, normalized_rules),
        sample_users=[
            schemas.AccessGroupUserSummary(
                user_id=u.user_id,
                full_name=u.full_name,
                email=u.email,
                is_active=u.is_active,
            )
            for u in matched_users_sorted[:25]
        ],
    )


@router.post("/access-groups", response_model=schemas.AccessGroupResponse, status_code=status.HTTP_201_CREATED)
def create_access_group(
    group_in: schemas.AccessGroupCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    name = group_in.group_name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Group name is required")
    existing = db.query(AccessGroup).filter(func.lower(AccessGroup.group_name) == name.lower()).first()
    if existing:
        raise HTTPException(status_code=400, detail="An access group with this name already exists")

    unique_role_ids = sorted(set(group_in.role_ids or []))
    unique_user_ids = sorted(set(group_in.user_ids or []))
    roles = db.query(Role).filter(Role.role_id.in_(unique_role_ids)).all() if unique_role_ids else []
    if len(roles) != len(unique_role_ids):
        raise HTTPException(status_code=400, detail="One or more role_ids do not exist")
    users = db.query(User).filter(User.user_id.in_(unique_user_ids)).all() if unique_user_ids else []
    if len(users) != len(unique_user_ids):
        raise HTTPException(status_code=400, detail="One or more user_ids do not exist")

    normalized_rules = _validate_and_normalize_membership_rules(db, group_in.membership_rules)

    group = AccessGroup(
        group_name=name,
        description=group_in.description,
        membership_rules=normalized_rules or None,
    )
    group.roles = roles
    group.users = users
    db.add(group)
    db.flush()

    record_audit(
        db,
        actor_user_id=current_admin.user_id,
        action="access_group_created",
        target_type="access_group",
        target_id=str(group.group_id),
        result="success",
        details={
            "group_name": name,
            "role_ids": unique_role_ids,
            "user_ids": unique_user_ids,
            "membership_rules": normalized_rules,
        },
    )
    db.commit()
    db.refresh(group)
    _schedule_edge_sync(background_tasks)
    return _serialize_access_group(group, db)


@router.put("/access-groups/{group_id}", response_model=schemas.AccessGroupResponse)
def update_access_group(
    group_id: int,
    group_in: schemas.AccessGroupUpdate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    group = (
        db.query(AccessGroup)
        .options(
            selectinload(AccessGroup.roles).selectinload(Role.users),
            selectinload(AccessGroup.users),
            selectinload(AccessGroup.node_links),
            selectinload(AccessGroup.device_links),
        )
        .filter(AccessGroup.group_id == group_id)
        .first()
    )
    if not group:
        raise HTTPException(status_code=404, detail="Access group not found")

    if group_in.group_name is not None:
        name = group_in.group_name.strip()
        if not name:
            raise HTTPException(status_code=400, detail="Group name cannot be empty")
        existing = (
            db.query(AccessGroup)
            .filter(func.lower(AccessGroup.group_name) == name.lower(), AccessGroup.group_id != group_id)
            .first()
        )
        if existing:
            raise HTTPException(status_code=400, detail="An access group with this name already exists")
        group.group_name = name

    if group_in.description is not None:
        group.description = group_in.description

    if group_in.role_ids is not None:
        unique_role_ids = sorted(set(group_in.role_ids))
        roles = db.query(Role).filter(Role.role_id.in_(unique_role_ids)).all() if unique_role_ids else []
        if len(roles) != len(unique_role_ids):
            raise HTTPException(status_code=400, detail="One or more role_ids do not exist")
        group.roles = roles

    if group_in.user_ids is not None:
        unique_user_ids = sorted(set(group_in.user_ids))
        users = db.query(User).filter(User.user_id.in_(unique_user_ids)).all() if unique_user_ids else []
        if len(users) != len(unique_user_ids):
            raise HTTPException(status_code=400, detail="One or more user_ids do not exist")
        group.users = users

    if group_in.membership_rules is not None:
        normalized_rules = _validate_and_normalize_membership_rules(db, group_in.membership_rules)
        group.membership_rules = normalized_rules or None

    group.updated_at = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)

    record_audit(
        db,
        actor_user_id=current_admin.user_id,
        action="access_group_updated",
        target_type="access_group",
        target_id=str(group.group_id),
        result="success",
        details={
            "group_name": group.group_name,
            "role_ids": [r.role_id for r in group.roles],
            "user_ids": [u.user_id for u in group.users],
            "membership_rules": parse_membership_rules(group.membership_rules),
        },
    )
    db.commit()
    db.refresh(group)
    _schedule_edge_sync(background_tasks)
    return _serialize_access_group(group, db)


@router.delete("/access-groups/{group_id}")
def delete_access_group(
    group_id: int,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    group = db.query(AccessGroup).filter(AccessGroup.group_id == group_id).first()
    if not group:
        raise HTTPException(status_code=404, detail="Access group not found")
    name = group.group_name
    db.delete(group)
    record_audit(
        db,
        actor_user_id=current_admin.user_id,
        action="access_group_deleted",
        target_type="access_group",
        target_id=str(group_id),
        result="success",
        details={"group_name": name},
    )
    db.commit()
    _schedule_edge_sync(background_tasks)
    return {"detail": "Access group deleted successfully"}

