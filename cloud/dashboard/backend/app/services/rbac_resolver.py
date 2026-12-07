"""Shared RBAC + ABAC resolution service for Access Groups, Roles, and Individual Users.

Provides a single source of truth for resolving effective access policies on
campus Nodes (locations) and Edge Devices across:
- Cloud-to-edge sync payloads
- RBAC policy matrix and device detail APIs
- User effective-access calculation
- Campus wayfinding and floorplan visualization
"""

from __future__ import annotations

from dataclasses import dataclass, field
import datetime as dt
import json
import threading
import time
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
    Role,
    Staff,
    Student,
    User,
    UserRole,
    Visitor,
)

# Short-TTL in-process caches keyed by SQLAlchemy engine bind id.
# Automatically bypassed on SQLite (used by unit tests) so test isolation is never affected.
_CACHE_LOCK = threading.Lock()
_GROUP_MEMBERSHIP_CACHE: Dict[int, Tuple[float, Any]] = {}
_RULE_LOOKUP_CACHE: Dict[int, Tuple[float, Dict[str, Dict[Any, str]]]] = {}
_GROUP_CACHE_TTL_SECONDS = 15.0
_LOOKUP_CACHE_TTL_SECONDS = 30.0


def _is_sqlite_session(db: Session) -> bool:
    try:
        bind = db.get_bind()
        return getattr(getattr(bind, "dialect", None), "name", "") == "sqlite"
    except Exception:
        return True


def invalidate_rbac_cache() -> None:
    """Clear in-process RBAC/ABAC membership and lookup caches after writes."""
    with _CACHE_LOCK:
        _GROUP_MEMBERSHIP_CACHE.clear()
        _RULE_LOOKUP_CACHE.clear()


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

    now_utc = _naive_utc(now) or dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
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


@dataclass
class _FastUserIndex:
    """Lightweight column-projected, pre-indexed user dataset for fast ABAC rule evaluation."""

    active_user_ids: Set[int] = field(default_factory=set)
    roles_by_user: Dict[int, Set[str]] = field(default_factory=dict)
    users_by_role: Dict[str, Set[int]] = field(default_factory=dict)
    # Active student attributes: user_id -> (student_id, faculty_id, programme_id, study_level_upper, intake_int)
    active_students: Dict[int, Tuple[str, Optional[str], Optional[str], str, Optional[int]]] = field(default_factory=dict)
    users_by_programme: Dict[str, Set[int]] = field(default_factory=dict)
    users_by_student_faculty: Dict[str, Set[int]] = field(default_factory=dict)
    users_by_study_level: Dict[str, Set[int]] = field(default_factory=dict)
    users_by_intake: Dict[int, Set[int]] = field(default_factory=dict)
    # Staff & lecturer attributes
    staff_by_user: Dict[int, Tuple[Optional[str], str, str]] = field(default_factory=dict)  # (dept_id, staff_type_upper, pos_lower)
    lecturer_by_user: Dict[int, Tuple[Optional[str], Optional[str], str, Optional[str], str, str]] = field(default_factory=dict)
    users_by_lecturer_faculty: Dict[str, Set[int]] = field(default_factory=dict)
    users_by_department: Dict[str, Set[int]] = field(default_factory=dict)
    # Visitor windows: user_id -> (start_utc, expiry_utc)
    visitors_by_user: Dict[int, Tuple[Optional[dt.datetime], Optional[dt.datetime]]] = field(default_factory=dict)
    # Course enrollments: course_id -> set of (user_id, semester)
    users_by_course: Dict[int, Set[int]] = field(default_factory=dict)
    users_by_course_sem: Dict[Tuple[int, int], Set[int]] = field(default_factory=dict)


def _build_fast_user_index(db: Session, *, include_courses: bool = False) -> _FastUserIndex:
    idx = _FastUserIndex()
    try:
        active_rows = db.query(User.user_id).filter(User.is_active.is_(True)).all()
        idx.active_user_ids = {int(r[0]) for r in active_rows}
        if not idx.active_user_ids:
            return idx

        role_rows = (
            db.query(UserRole.user_id, Role.role_name)
            .join(Role, UserRole.role_id == Role.role_id)
            .all()
        )
        for uid, rname in role_rows:
            uid_i = int(uid)
            if uid_i not in idx.active_user_ids:
                continue
            r_up = str(rname).upper()
            idx.roles_by_user.setdefault(uid_i, set()).add(r_up)
            idx.users_by_role.setdefault(r_up, set()).add(uid_i)

        prog_study_level: Dict[str, str] = {
            pid: (slvl or "").upper()
            for pid, slvl in db.query(Programme.programme_id, Programme.study_level).all()
        }

        student_id_to_uid: Dict[str, int] = {}
        student_rows = (
            db.query(
                Student.user_id,
                Student.student_id,
                Student.faculty_id,
                Student.programme_id,
                Student.intake,
                Student.enrollment_status,
            )
            .all()
        )
        for uid, sid, fid, pid, intake, estatus in student_rows:
            uid_i = int(uid)
            if uid_i not in idx.active_user_ids or estatus != "ACTIVE":
                continue
            slvl_up = prog_study_level.get(pid, "") if pid else ""
            try:
                intake_i = int(intake) if intake is not None else None
            except (TypeError, ValueError):
                intake_i = None
            idx.active_students[uid_i] = (sid, fid, pid, slvl_up, intake_i)
            student_id_to_uid[sid] = uid_i
            if pid:
                idx.users_by_programme.setdefault(pid, set()).add(uid_i)
            if fid:
                idx.users_by_student_faculty.setdefault(fid, set()).add(uid_i)
            if slvl_up:
                idx.users_by_study_level.setdefault(slvl_up, set()).add(uid_i)
            if intake_i is not None:
                idx.users_by_intake.setdefault(intake_i, set()).add(uid_i)

        staff_by_sid: Dict[str, Tuple[Optional[str], str, str]] = {}
        staff_rows = db.query(Staff.user_id, Staff.staff_id, Staff.department_id, Staff.staff_type, Staff.position).all()
        for uid, st_id, did, stype, pos in staff_rows:
            uid_i = int(uid)
            st_up = str(stype or "ADMINISTRATIVE").upper()
            pos_lo = str(pos or "").lower()
            staff_by_sid[st_id] = (did, st_up, pos_lo)
            if uid_i in idx.active_user_ids:
                idx.staff_by_user[uid_i] = (did, st_up, pos_lo)
                if did:
                    idx.users_by_department.setdefault(did, set()).add(uid_i)

        lec_rows = db.query(Lecturer.user_id, Lecturer.faculty_id, Lecturer.staff_id, Lecturer.Position_desc).all()
        for uid, fid, st_id, pos_desc in lec_rows:
            uid_i = int(uid)
            if uid_i not in idx.active_user_ids:
                continue
            ls_did, ls_type, ls_pos = staff_by_sid.get(st_id, (None, "", "")) if st_id else (None, "", "")
            idx.lecturer_by_user[uid_i] = (fid, ls_did, str(pos_desc or "").lower(), ls_did, ls_type, ls_pos)
            if fid:
                idx.users_by_lecturer_faculty.setdefault(fid, set()).add(uid_i)
            if ls_did:
                idx.users_by_department.setdefault(ls_did, set()).add(uid_i)

        vis_rows = db.query(Visitor.user_id, Visitor.access_start, Visitor.access_expiry).all()
        for uid, vstart, vexp in vis_rows:
            uid_i = int(uid)
            if uid_i in idx.active_user_ids:
                idx.visitors_by_user[uid_i] = (_naive_utc(vstart), _naive_utc(vexp))

        if include_courses:
            enr_rows = (
                db.query(CourseEnrollment.student_id, CourseEnrollment.course_id, CourseEnrollment.semester)
                .filter(CourseEnrollment.status == "ENROLLED")
                .all()
            )
            for sid, cid, sem in enr_rows:
                uid_i = student_id_to_uid.get(sid)
                if uid_i is None:
                    continue
                cid_i, sem_i = int(cid), int(sem)
                idx.users_by_course.setdefault(cid_i, set()).add(uid_i)
                idx.users_by_course_sem.setdefault((cid_i, sem_i), set()).add(uid_i)
    except (OperationalError, ProgrammingError):
        db.rollback()
    return idx


def _eval_rule_fast(rule: Dict[str, Any], idx: _FastUserIndex, now_utc: dt.datetime) -> Set[int]:
    """Evaluate a single AND-rule using pre-indexed set intersections (O(candidates), not O(all users))."""
    if not rule:
        return set()

    role_name = rule.get("role_name")
    student_only_keys = {"programme_id", "study_level", "intake", "course_id", "semester"}
    requires_active_student = role_name == "STUDENT" or any(k in rule for k in student_only_keys)

    # Start from the smallest indexed candidate set
    candidate_sets: List[Set[int]] = []
    if role_name:
        candidate_sets.append(idx.users_by_role.get(role_name, set()))
    if requires_active_student:
        candidate_sets.append(set(idx.active_students.keys()))
    if "programme_id" in rule:
        candidate_sets.append(idx.users_by_programme.get(rule["programme_id"], set()))
    if "study_level" in rule:
        candidate_sets.append(idx.users_by_study_level.get(rule["study_level"], set()))
    if "intake" in rule:
        candidate_sets.append(idx.users_by_intake.get(int(rule["intake"]), set()))
    if "course_id" in rule or "semester" in rule:
        if "course_id" not in rule:
            return set()
        cid = int(rule["course_id"])
        if "semester" in rule:
            candidate_sets.append(idx.users_by_course_sem.get((cid, int(rule["semester"])), set()))
        else:
            candidate_sets.append(idx.users_by_course.get(cid, set()))
    if "faculty_id" in rule:
        fid = rule["faculty_id"]
        if role_name == "STUDENT" or any(k in rule for k in student_only_keys):
            candidate_sets.append(idx.users_by_student_faculty.get(fid, set()))
        elif role_name == "LECTURER":
            candidate_sets.append(idx.users_by_lecturer_faculty.get(fid, set()))
        else:
            candidate_sets.append(
                idx.users_by_student_faculty.get(fid, set()) | idx.users_by_lecturer_faculty.get(fid, set())
            )
    if "department_id" in rule:
        candidate_sets.append(idx.users_by_department.get(rule["department_id"], set()))

    if candidate_sets:
        candidate_sets.sort(key=len)
        candidates = set(candidate_sets[0])
        for s in candidate_sets[1:]:
            candidates &= s
            if not candidates:
                return set()
    else:
        candidates = set(idx.active_user_ids)

    # Secondary attribute filters (staff_type, position_contains, visitor window)
    needs_staff_type = "staff_type" in rule
    needs_pos = "position_contains" in rule
    needs_visitor = role_name == "VISITOR"
    if not (needs_staff_type or needs_pos or needs_visitor):
        return candidates

    needle = str(rule.get("position_contains") or "").strip().lower() if needs_pos else ""
    if needs_pos and not needle:
        return set()

    result: Set[int] = set()
    for uid in candidates:
        st = idx.staff_by_user.get(uid)
        lec = idx.lecturer_by_user.get(uid)
        if needs_staff_type:
            eff_type = st[1] if st is not None else (lec[4] if lec is not None and lec[4] else "")
            if eff_type != rule["staff_type"]:
                continue
        if needs_pos:
            haystacks = [
                st[2] if st is not None else "",
                lec[2] if lec is not None else "",
                lec[5] if lec is not None else "",
            ]
            if not any(needle in h for h in haystacks if h):
                continue
        if needs_visitor:
            vis = idx.visitors_by_user.get(uid)
            if vis is None or vis[1] is None:
                continue
            vstart, vexp = vis
            if now_utc >= vexp:
                continue
            if vstart is not None and now_utc < vstart:
                continue
        result.add(uid)
    return result


def build_rule_summaries(db: Session, rules: Any) -> List[str]:
    """Render concise human-readable summaries for dynamic AccessGroup rules."""
    parsed = parse_membership_rules(rules)
    if not parsed:
        return []

    use_cache = not _is_sqlite_session(db)
    bind_key = id(db.get_bind()) if use_cache else 0
    lookups = None
    if use_cache:
        with _CACHE_LOCK:
            cached = _RULE_LOOKUP_CACHE.get(bind_key)
            if cached and (time.monotonic() - cached[0]) < _LOOKUP_CACHE_TTL_SECONDS:
                lookups = cached[1]

    if lookups is None:
        lookups = {
            "fac": {f.faculty_id: f.faculty_name for f in _safe_query_all(db, Faculty)},
            "prog": {p.programme_id: p.programme_name for p in _safe_query_all(db, Programme)},
            "dept": {d.department_id: d.department_name for d in _safe_query_all(db, Department)},
            "course": {c.course_id: c.course_code for c in _safe_query_all(db, Course)},
        }
        if use_cache:
            with _CACHE_LOCK:
                _RULE_LOOKUP_CACHE[bind_key] = (time.monotonic(), lookups)

    fac_names = lookups["fac"]
    prog_names = lookups["prog"]
    dept_names = lookups["dept"]
    course_codes = lookups["course"]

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
    use_cache = not _is_sqlite_session(db)
    bind_key = id(db.get_bind()) if use_cache else 0
    if use_cache:
        with _CACHE_LOCK:
            cached = _GROUP_MEMBERSHIP_CACHE.get(bind_key)
            if cached and (time.monotonic() - cached[0]) < _GROUP_CACHE_TTL_SECONDS:
                return cached[1]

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
        idx = _build_fast_user_index(db, include_courses=any_course_rules)
        now_utc = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
        for gid, parsed in parsed_by_group.items():
            matched: Set[int] = set()
            for rule in parsed:
                matched |= _eval_rule_fast(rule, idx, now_utc)
            if matched:
                group_dynamic_users[gid] = matched

    result = (group_roles, group_static_users, group_dynamic_users, group_names)
    if use_cache:
        with _CACHE_LOCK:
            _GROUP_MEMBERSHIP_CACHE[bind_key] = (time.monotonic(), result)
    return result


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
