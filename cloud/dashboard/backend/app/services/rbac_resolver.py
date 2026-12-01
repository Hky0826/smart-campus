"""Shared RBAC + ABAC resolution service for Access Groups, Roles, and Individual Users.

Provides a single source of truth for resolving effective access policies on
campus Nodes (locations) and Edge Devices across:
- Cloud-to-edge sync payloads
- RBAC policy matrix and device detail APIs
- User effective-access calculation
- Campus wayfinding and floorplan visualization
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple, TypedDict

from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session, joinedload, selectinload

from app.models.models import (
    AccessGroup,
    AccessGroupRole,
    AccessGroupUser,
    Course,
    CourseEnrollment,
    Department,
    DeviceAccessGroup,
    DeviceRBAC,
    DeviceUserAccess,
    Faculty,
    Lecturer,
    NodeAccessGroup,
    NodeRBAC,
    NodeUserAccess,
    Programme,
    Student,
    User,
)


class NodePolicy(TypedDict):
    group_ids: List[int]
    direct_role_ids: Set[int]
    group_role_ids: Set[int]
    effective_role_ids: Set[int]
    direct_user_ids: Set[int]
    group_user_ids: Set[int]
    effective_user_ids: Set[int]


class DevicePolicy(TypedDict):
    group_ids: List[int]
    direct_role_ids: Set[int]
    group_role_ids: Set[int]
    effective_role_ids: Set[int]
    direct_user_ids: Set[int]
    group_user_ids: Set[int]
    effective_user_ids: Set[int]
    uses_override: bool


def _safe_query_all(db: Session, model):
    """Query all rows, gracefully returning [] if a newly added table does not exist yet (e.g. partial test DBs)."""
    try:
        return db.query(model).all()
    except (OperationalError, ProgrammingError):
        db.rollback()
        return []


def _naive_utc(value: Optional[dt.datetime]) -> Optional[dt.datetime]:
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return value


def parse_membership_rules(raw_rules: Any) -> List[Dict[str, Any]]:
    """Normalize persisted JSON or Pydantic rule payloads into a clean list of rule dicts."""
    if not raw_rules:
        return []
    if isinstance(raw_rules, str):
        try:
            raw_rules = json.loads(raw_rules)
        except Exception:
            return []
    if not isinstance(raw_rules, list):
        return []

    normalized: List[Dict[str, Any]] = []
    for item in raw_rules:
        if hasattr(item, "model_dump"):
            item = item.model_dump()
        if not isinstance(item, dict):
            continue
        cleaned: Dict[str, Any] = {}
        for key in (
            "role_name",
            "faculty_id",
            "programme_id",
            "study_level",
            "intake",
            "course_id",
            "semester",
            "department_id",
            "staff_type",
            "position_contains",
        ):
            val = item.get(key)
            if val is None or val == "":
                continue
            if hasattr(val, "value"):
                val = val.value
            if key in {"role_name", "study_level", "staff_type"}:
                cleaned[key] = str(val).strip().upper()
            elif key in {"intake", "course_id", "semester"}:
                try:
                    cleaned[key] = int(val)
                except (TypeError, ValueError):
                    continue
            else:
                text_val = str(val).strip()
                if text_val:
                    cleaned[key] = text_val
        if cleaned:
            normalized.append(cleaned)
    return normalized


def _load_active_users_with_profiles(db: Session) -> List[User]:
    """Batch-load all active users and their institutional profiles in one query."""
    try:
        return (
            db.query(User)
            .options(
                selectinload(User.roles),
                joinedload(User.student).joinedload(Student.programme_rel),
                joinedload(User.staff),
                joinedload(User.lecturer).joinedload(Lecturer.staff),
                joinedload(User.visitor),
            )
            .filter(User.is_active.is_(True))
            .all()
        )
    except (OperationalError, ProgrammingError):
        db.rollback()
        return []


def _load_active_enrollments_by_student(db: Session) -> Dict[str, List[Tuple[int, int]]]:
    """Batch-load ENROLLED course enrollments keyed by student_id."""
    try:
        rows = (
            db.query(CourseEnrollment.student_id, CourseEnrollment.course_id, CourseEnrollment.semester)
            .filter(CourseEnrollment.status == "ENROLLED")
            .all()
        )
    except (OperationalError, ProgrammingError):
        db.rollback()
        return {}
    mapping: Dict[str, List[Tuple[int, int]]] = {}
    for student_id, course_id, semester in rows:
        mapping.setdefault(student_id, []).append((int(course_id), int(semester)))
    return mapping


def _rule_matches_user(
    user: User,
    rule: Dict[str, Any],
    *,
    active_enrollments_by_student: Dict[str, List[Tuple[int, int]]],
    now_utc: dt.datetime,
) -> bool:
    if not user.is_active or not rule:
        return False

    user_roles = {str(r.role_name).upper() for r in (user.roles or [])}
    role_name = rule.get("role_name")
    if role_name and role_name not in user_roles:
        return False

    student = getattr(user, "student", None)
    staff = getattr(user, "staff", None)
    lecturer = getattr(user, "lecturer", None)
    visitor = getattr(user, "visitor", None)
    lecturer_staff = getattr(lecturer, "staff", None) if lecturer else None

    student_only_keys = {"programme_id", "study_level", "intake", "course_id", "semester"}
    requires_active_student = role_name == "STUDENT" or any(k in rule for k in student_only_keys)
    active_student = student if (student is not None and student.enrollment_status == "ACTIVE") else None

    if requires_active_student and active_student is None:
        return False

    if "programme_id" in rule:
        if active_student is None or active_student.programme_id != rule["programme_id"]:
            return False

    if "study_level" in rule:
        lvl = (active_student.study_level if active_student else None) or ""
        if lvl.upper() != rule["study_level"]:
            return False

    if "intake" in rule:
        try:
            if int(active_student.intake) != int(rule["intake"]):
                return False
        except (AttributeError, TypeError, ValueError):
            return False

    if "course_id" in rule or "semester" in rule:
        if active_student is None or "course_id" not in rule:
            return False
        target_cid = int(rule["course_id"])
        target_sem = int(rule["semester"]) if "semester" in rule else None
        enrollments = active_enrollments_by_student.get(active_student.student_id, [])
        if not any(
            cid == target_cid and (target_sem is None or sem == target_sem)
            for cid, sem in enrollments
        ):
            return False

    if "faculty_id" in rule:
        fid = rule["faculty_id"]
        if role_name == "STUDENT" or any(k in rule for k in student_only_keys):
            if active_student is None or active_student.faculty_id != fid:
                return False
        elif role_name == "LECTURER":
            if lecturer is None or lecturer.faculty_id != fid:
                return False
        else:
            matches_student_fac = active_student is not None and active_student.faculty_id == fid
            matches_lecturer_fac = lecturer is not None and lecturer.faculty_id == fid
            if not (matches_student_fac or matches_lecturer_fac):
                return False

    if "department_id" in rule:
        did = rule["department_id"]
        staff_dept = staff.department_id if staff is not None else None
        lec_dept = lecturer_staff.department_id if lecturer_staff is not None else None
        if staff_dept != did and lec_dept != did:
            return False

    if "staff_type" in rule:
        effective_staff = staff or lecturer_staff
        if effective_staff is None:
            return False
        if str(getattr(effective_staff, "staff_type", "ADMINISTRATIVE") or "ADMINISTRATIVE").upper() != rule["staff_type"]:
            return False

    if "position_contains" in rule:
        needle = str(rule["position_contains"]).strip().lower()
        haystacks = [
            str(getattr(staff, "position", "") or "").lower(),
            str(getattr(lecturer, "Position_desc", "") or "").lower(),
            str(getattr(lecturer_staff, "position", "") or "").lower(),
        ]
        if not needle or not any(needle in h for h in haystacks if h):
            return False

    if role_name == "VISITOR":
        if visitor is None or visitor.access_expiry is None:
            return False
        expiry = _naive_utc(visitor.access_expiry)
        start = _naive_utc(visitor.access_start)
        if expiry is None or now_utc >= expiry:
            return False
        if start is not None and now_utc < start:
            return False

    return True


def evaluate_membership_rules(
    db: Session,
    rules: Any,
    *,
    users_cache: Optional[List[User]] = None,
    active_enrollments_by_student: Optional[Dict[str, List[Tuple[int, int]]]] = None,
    now: Optional[dt.datetime] = None,
) -> Set[int]:
    """Evaluate OR-of-AND ABAC membership rules, returning matched active user_ids.

    Empty or malformed rule sets fail closed by returning an empty set.
    """
    parsed = parse_membership_rules(rules)
    if not parsed:
        return set()

    if users_cache is None:
        users_cache = _load_active_users_with_profiles(db)
    if active_enrollments_by_student is None:
        needs_course = any("course_id" in r or "semester" in r for r in parsed)
        active_enrollments_by_student = _load_active_enrollments_by_student(db) if needs_course else {}

    now_utc = _naive_utc(now) or dt.datetime.utcnow()
    matched: Set[int] = set()
    for user in users_cache:
        for rule in parsed:
            if _rule_matches_user(
                user,
                rule,
                active_enrollments_by_student=active_enrollments_by_student,
                now_utc=now_utc,
            ):
                matched.add(user.user_id)
                break
    return matched


def build_rule_summaries(db: Session, rules: Any) -> List[str]:
    """Render concise human-readable summaries for dynamic AccessGroup rules."""
    parsed = parse_membership_rules(rules)
    if not parsed:
        return []

    fac_names = {f.faculty_id: f.faculty_name for f in _safe_query_all(db, Faculty)}
    prog_names = {p.programme_id: p.programme_name for p in _safe_query_all(db, Programme)}
    dept_names = {d.department_id: d.department_name for d in _safe_query_all(db, Department)}
    course_codes = {c.course_id: c.course_code for c in _safe_query_all(db, Course)}

    summaries: List[str] = []
    for rule in parsed:
        parts: List[str] = []
        if "role_name" in rule:
            parts.append(rule["role_name"])
        if "faculty_id" in rule:
            fid = rule["faculty_id"]
            parts.append(fac_names.get(fid, fid))
        if "programme_id" in rule:
            pid = rule["programme_id"]
            parts.append(prog_names.get(pid, pid))
        if "study_level" in rule:
            parts.append(rule["study_level"])
        if "intake" in rule:
            parts.append(f"Intake {rule['intake']}")
        if "course_id" in rule:
            cid = rule["course_id"]
            label = f"Course {course_codes.get(cid, f'#{cid}')}"
            if "semester" in rule:
                label += f" (Sem {rule['semester']})"
            parts.append(label)
        if "department_id" in rule:
            did = rule["department_id"]
            parts.append(dept_names.get(did, did))
        if "staff_type" in rule:
            parts.append(rule["staff_type"])
        if "position_contains" in rule:
            parts.append(f"Title~'{rule['position_contains']}'")
        if parts:
            summaries.append(" · ".join(parts))
    return summaries


def _load_group_memberships_detailed(
    db: Session,
) -> tuple[Dict[int, Set[int]], Dict[int, Set[int]], Dict[int, Set[int]], Dict[int, str]]:
    """Load group role memberships, static user overrides, and dynamically matched users."""
    group_roles: Dict[int, Set[int]] = {}
    group_static_users: Dict[int, Set[int]] = {}
    group_dynamic_users: Dict[int, Set[int]] = {}
    group_names: Dict[int, str] = {}

    groups = _safe_query_all(db, AccessGroup)
    for grp in groups:
        group_names[grp.group_id] = grp.group_name
    for gr in _safe_query_all(db, AccessGroupRole):
        group_roles.setdefault(gr.group_id, set()).add(gr.role_id)
    for gu in _safe_query_all(db, AccessGroupUser):
        group_static_users.setdefault(gu.group_id, set()).add(gu.user_id)

    parsed_by_group: Dict[int, List[Dict[str, Any]]] = {}
    any_rules = False
    any_course_rules = False
    for grp in groups:
        parsed = parse_membership_rules(getattr(grp, "membership_rules", None))
        if parsed:
            any_rules = True
            if any("course_id" in r or "semester" in r for r in parsed):
                any_course_rules = True
            parsed_by_group[grp.group_id] = parsed

    if any_rules:
        users_cache = _load_active_users_with_profiles(db)
        enrollments_cache = _load_active_enrollments_by_student(db) if any_course_rules else {}
        now_utc = dt.datetime.utcnow()
        for gid, parsed in parsed_by_group.items():
            matched = evaluate_membership_rules(
                db,
                parsed,
                users_cache=users_cache,
                active_enrollments_by_student=enrollments_cache,
                now=now_utc,
            )
            if matched:
                group_dynamic_users[gid] = matched

    return group_roles, group_static_users, group_dynamic_users, group_names


def _load_group_memberships(db: Session) -> tuple[Dict[int, Set[int]], Dict[int, Set[int]], Dict[int, str]]:
    group_roles, group_static_users, group_dynamic_users, group_names = _load_group_memberships_detailed(db)
    group_users: Dict[int, Set[int]] = {}
    for gid in set(group_static_users.keys()) | set(group_dynamic_users.keys()):
        group_users[gid] = set(group_static_users.get(gid, set())) | set(group_dynamic_users.get(gid, set()))
    return group_roles, group_users, group_names


def resolve_all_node_policies(db: Session) -> Dict[int, NodePolicy]:
    """Resolve direct, group-derived, and effective role/user policies for every node with any rule."""
    group_roles, group_users, _ = _load_group_memberships(db)

    node_groups: Dict[int, Set[int]] = {}
    for ng in _safe_query_all(db, NodeAccessGroup):
        node_groups.setdefault(ng.node_id, set()).add(ng.group_id)

    node_direct_roles: Dict[int, Set[int]] = {}
    for nr in _safe_query_all(db, NodeRBAC):
        node_direct_roles.setdefault(nr.node_id, set()).add(nr.role_id)

    node_direct_users: Dict[int, Set[int]] = {}
    for nu in _safe_query_all(db, NodeUserAccess):
        node_direct_users.setdefault(nu.node_id, set()).add(nu.user_id)

    all_node_ids = set(node_groups.keys()) | set(node_direct_roles.keys()) | set(node_direct_users.keys())
    policies: Dict[int, NodePolicy] = {}

    for node_id in all_node_ids:
        gids = sorted(node_groups.get(node_id, set()))
        d_roles = set(node_direct_roles.get(node_id, set()))
        d_users = set(node_direct_users.get(node_id, set()))

        g_roles: Set[int] = set()
        g_users: Set[int] = set()
        for gid in gids:
            g_roles.update(group_roles.get(gid, set()))
            g_users.update(group_users.get(gid, set()))

        policies[node_id] = NodePolicy(
            group_ids=gids,
            direct_role_ids=d_roles,
            group_role_ids=g_roles,
            effective_role_ids=d_roles | g_roles,
            direct_user_ids=d_users,
            group_user_ids=g_users,
            effective_user_ids=d_users | g_users,
        )

    return policies


def resolve_all_device_policies(db: Session) -> Dict[str, DevicePolicy]:
    """Resolve direct, group-derived, and effective role/user policies for every device with any rule."""
    group_roles, group_users, _ = _load_group_memberships(db)

    dev_groups: Dict[str, Set[int]] = {}
    for dg in _safe_query_all(db, DeviceAccessGroup):
        dev_groups.setdefault(dg.device_id, set()).add(dg.group_id)

    dev_direct_roles: Dict[str, Set[int]] = {}
    for dr in _safe_query_all(db, DeviceRBAC):
        dev_direct_roles.setdefault(dr.device_id, set()).add(dr.role_id)

    dev_direct_users: Dict[str, Set[int]] = {}
    for du in _safe_query_all(db, DeviceUserAccess):
        dev_direct_users.setdefault(du.device_id, set()).add(du.user_id)

    all_device_ids = set(dev_groups.keys()) | set(dev_direct_roles.keys()) | set(dev_direct_users.keys())
    policies: Dict[str, DevicePolicy] = {}

    for device_id in all_device_ids:
        gids = sorted(dev_groups.get(device_id, set()))
        d_roles = set(dev_direct_roles.get(device_id, set()))
        d_users = set(dev_direct_users.get(device_id, set()))

        g_roles: Set[int] = set()
        g_users: Set[int] = set()
        for gid in gids:
            g_roles.update(group_roles.get(gid, set()))
            g_users.update(group_users.get(gid, set()))

        uses_override = bool(gids or d_roles or d_users)
        policies[device_id] = DevicePolicy(
            group_ids=gids,
            direct_role_ids=d_roles,
            group_role_ids=g_roles,
            effective_role_ids=d_roles | g_roles,
            direct_user_ids=d_users,
            group_user_ids=g_users,
            effective_user_ids=d_users | g_users,
            uses_override=uses_override,
        )

    return policies


def resolve_node_effective_roles(db: Session, node_ids: Optional[Iterable[int]] = None) -> Dict[int, List[int]]:
    """Return sorted effective role_ids per node_id (direct NodeRBAC union NodeAccessGroup roles)."""
    policies = resolve_all_node_policies(db)
    if node_ids is not None:
        allowed = set(node_ids)
        return {nid: sorted(pol["effective_role_ids"]) for nid, pol in policies.items() if nid in allowed}
    return {nid: sorted(pol["effective_role_ids"]) for nid, pol in policies.items()}


def explain_user_access_for_target(
    *,
    user_id: int,
    user_role_ids: Set[int],
    role_name_map: Dict[int, str],
    group_ids: List[int],
    group_roles: Dict[int, Set[int]],
    group_users: Dict[int, Set[int]],
    group_names: Dict[int, str],
    direct_role_ids: Set[int],
    direct_user_ids: Set[int],
    scope_label: str,
    group_static_users: Optional[Dict[int, Set[int]]] = None,
    group_dynamic_users: Optional[Dict[int, Set[int]]] = None,
) -> tuple[bool, Optional[str]]:
    """Return (granted, human_readable_reason) for a user against a resolved node or device target."""
    reasons: List[str] = []

    if user_id in direct_user_ids:
        reasons.append(f"direct user access ({scope_label})")

    direct_role_matches = sorted(user_role_ids & direct_role_ids)
    if direct_role_matches:
        names = ", ".join(role_name_map.get(rid, str(rid)) for rid in direct_role_matches)
        reasons.append(f"role {names} ({scope_label})")

    for gid in group_ids:
        gname = group_names.get(gid, f"Group #{gid}")
        g_static_match = (
            user_id in group_static_users.get(gid, set())
            if group_static_users is not None
            else user_id in group_users.get(gid, set())
        )
        g_dynamic_match = (
            user_id in group_dynamic_users.get(gid, set())
            if group_dynamic_users is not None
            else False
        )
        g_role_matches = sorted(user_role_ids & group_roles.get(gid, set()))
        if g_static_match:
            reasons.append(f"group '{gname}' (direct user, {scope_label})")
        if g_dynamic_match:
            reasons.append(f"group '{gname}' (dynamic rule match, {scope_label})")
        if g_role_matches:
            names = ", ".join(role_name_map.get(rid, str(rid)) for rid in g_role_matches)
            reasons.append(f"group '{gname}' (role {names}, {scope_label})")

    if reasons:
        return True, "Allowed via " + "; ".join(reasons)
    return False, None
