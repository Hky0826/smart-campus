import datetime
import sys
from pathlib import Path
from types import SimpleNamespace

from fastapi import BackgroundTasks, HTTPException
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.models.models import (
    Base,
    Building,
    Course,
    CourseEnrollment,
    Department,
    Device,
    Edge,
    Faculty,
    Floorplan,
    Lecturer,
    Node,
    Notification,
    Programme,
    Role,
    Staff,
    Student,
    SurveillanceLog,
    User,
    UserFaceEmbedding,
    Visitor,
)
from app.db_init import ensure_iam_governance_columns
from app.routers import academics, iam, infrastructure, mapping, references
from app.schemas import schemas
from app.services.mapping.navigation_engine import run_navigation
from app.services.rbac_resolver import (
    evaluate_membership_rules,
    resolve_all_device_policies,
    resolve_all_node_policies,
)


def _make_session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine)
    return SessionLocal()


def _seed_env(db):
    r_admin = Role(role_id=1, role_name="ADMIN", description="Admin")
    r_staff = Role(role_id=2, role_name="STAFF", description="Staff")
    r_lecturer = Role(role_id=3, role_name="LECTURER", description="Lecturer")
    r_student = Role(role_id=4, role_name="STUDENT", description="Student")
    db.add_all([r_admin, r_staff, r_lecturer, r_student])

    bldg = Building(building_id=1, building_name="Block A")
    fp = Floorplan(floorplan_id=1, building_id=1, floor_level="L1", image_path="/static/uploads/l1.png", scale_ratio=1.0)
    n_lobby = Node(node_id=1, floorplan_id=1, coord_x=0.0, coord_y=0.0, node_type="ENTRANCE", room_label="Main Lobby")
    n_lab = Node(node_id=2, floorplan_id=1, coord_x=10.0, coord_y=0.0, node_type="LABORATORY", room_label="AI Lab")
    n_server = Node(node_id=3, floorplan_id=1, coord_x=20.0, coord_y=0.0, node_type="OFFICE", room_label="Server Room")
    db.add_all([bldg, fp, n_lobby, n_lab, n_server])
    db.flush()

    db.add_all([
        Edge(edge_id=1, source_node_id=1, destination_node_id=2, weight_distance=10.0, is_accessible="ALLOW", is_bidirectional=True),
        Edge(edge_id=2, source_node_id=2, destination_node_id=3, weight_distance=10.0, is_accessible="ALLOW", is_bidirectional=True),
    ])

    dev_lab = Device(device_id="DEV-LAB", device_name="AI Lab Door", node_id=2, device_type="CLASSROOM", is_active=True)
    dev_srv = Device(device_id="DEV-SRV", device_name="Server Door", node_id=3, device_type="OFFICE", is_active=True)
    db.add_all([dev_lab, dev_srv])

    u_admin = User(user_id=1, given_name="Super", family_name="Admin", email="admin@campus.edu", is_active=True)
    u_admin.roles = [r_admin]

    u_staff = User(user_id=2, given_name="Sam", family_name="Staff", email="sam@campus.edu", is_active=True)
    u_staff.roles = [r_staff]

    u_student = User(user_id=3, given_name="Alice", family_name="Student", email="alice@campus.edu", is_active=True)
    u_student.roles = [r_student]

    u_student_2 = User(user_id=4, given_name="Bob", family_name="Student", email="bob@campus.edu", is_active=True)
    u_student_2.roles = [r_student]

    db.add_all([u_admin, u_staff, u_student, u_student_2])
    db.flush()

    for uid in (1, 2, 3, 4):
        db.add(UserFaceEmbedding(user_id=uid, template_name="front", model_name="arcface_r50", embedding=b"\x01" * 16))

    db.commit()
    return SimpleNamespace(user_id=1)


def test_access_group_crud_and_validation():
    db = _make_session()
    admin = _seed_env(db)
    bg = BackgroundTasks()

    # Create mixed group (multiple roles + individual user)
    created = iam.create_access_group(
        schemas.AccessGroupCreate(
            group_name="AI Lab Authorized",
            description="Staff, lecturers, and Alice",
            role_ids=[2, 3],
            user_ids=[3],
        ),
        background_tasks=bg,
        db=db,
        current_admin=admin,
    )
    assert created.group_name == "AI Lab Authorized"
    assert sorted(r.role_id for r in created.roles) == [2, 3]
    assert [u.user_id for u in created.users] == [3]

    # Duplicate name rejected (case-insensitive)
    with pytest.raises(HTTPException) as exc:
        iam.create_access_group(
            schemas.AccessGroupCreate(group_name="ai lab authorized"),
            background_tasks=bg,
            db=db,
            current_admin=admin,
        )
    assert exc.value.status_code == 400

    # Create user-only group (no roles)
    user_only = iam.create_access_group(
        schemas.AccessGroupCreate(
            group_name="Server Room Team",
            role_ids=[],
            user_ids=[4],
        ),
        background_tasks=bg,
        db=db,
        current_admin=admin,
    )
    assert user_only.roles == []
    assert [u.user_id for u in user_only.users] == [4]

    # Update group membership
    updated = iam.update_access_group(
        created.group_id,
        schemas.AccessGroupUpdate(role_ids=[2], user_ids=[3, 4]),
        background_tasks=bg,
        db=db,
        current_admin=admin,
    )
    assert [r.role_id for r in updated.roles] == [2]
    assert sorted(u.user_id for u in updated.users) == [3, 4]

    # List & Delete
    listed = iam.list_access_groups(db=db, current_admin=admin)
    assert len(listed) == 2
    iam.delete_access_group(user_only.group_id, background_tasks=bg, db=db, current_admin=admin)
    assert len(iam.list_access_groups(db=db, current_admin=admin)) == 1


def test_node_and_device_group_plus_individual_user_resolution():
    db = _make_session()
    admin = _seed_env(db)
    bg = BackgroundTasks()

    # Group 1: Staff + Lecturer + Alice (student user_id=3)
    grp_lab = iam.create_access_group(
        schemas.AccessGroupCreate(group_name="Lab Access", role_ids=[2, 3], user_ids=[3]),
        background_tasks=bg,
        db=db,
        current_admin=admin,
    )
    # Group 2: User-only group with Bob (user_id=4)
    grp_srv = iam.create_access_group(
        schemas.AccessGroupCreate(group_name="Server Team", role_ids=[], user_ids=[4]),
        background_tasks=bg,
        db=db,
        current_admin=admin,
    )

    # Assign Lab Access group to node 2 (AI Lab)
    infrastructure.toggle_rbac_matrix_group(
        infrastructure.RbacMatrixToggleGroupRequest(target_type="node", target_id="2", group_id=grp_lab.group_id, allowed=True),
        background_tasks=bg,
        db=db,
        current_admin=admin,
    )
    # Assign Lab Access to node 3 (Server Room), then override DEV-SRV with Server Team group (user-only!)
    infrastructure.toggle_rbac_matrix_group(
        infrastructure.RbacMatrixToggleGroupRequest(target_type="node", target_id="3", group_id=grp_lab.group_id, allowed=True),
        background_tasks=bg,
        db=db,
        current_admin=admin,
    )
    infrastructure.toggle_rbac_matrix_group(
        infrastructure.RbacMatrixToggleGroupRequest(target_type="device", target_id="DEV-SRV", group_id=grp_srv.group_id, allowed=True),
        background_tasks=bg,
        db=db,
        current_admin=admin,
    )

    # Also grant direct individual user access to Bob on node 2
    infrastructure.toggle_rbac_matrix_user(
        infrastructure.RbacMatrixToggleUserRequest(target_type="node", target_id="2", user_id=4, allowed=True),
        background_tasks=bg,
        db=db,
        current_admin=admin,
    )

    node_policies = resolve_all_node_policies(db)
    device_policies = resolve_all_device_policies(db)

    assert node_policies[2]["effective_role_ids"] == {2, 3}
    assert node_policies[2]["effective_user_ids"] == {3, 4}
    assert device_policies["DEV-SRV"]["uses_override"] is True
    assert device_policies["DEV-SRV"]["effective_role_ids"] == set()
    assert device_policies["DEV-SRV"]["effective_user_ids"] == {4}

    # Check effective access for Sam (STAFF):
    # - DEV-LAB inherits node 2 -> allowed via group 'Lab Access' (role STAFF)
    # - DEV-SRV is overridden by 'Server Team' (user 4 only) -> DENIED for Sam!
    sam_access = iam.get_user_effective_access(2, db=db, current_admin=admin)
    sam_doors = {d["device_id"]: d for d in sam_access["doors"]}
    assert sam_doors["DEV-LAB"]["can_unlock"] is True
    assert "Lab Access" in sam_doors["DEV-LAB"]["reason"]
    assert sam_doors["DEV-SRV"]["can_unlock"] is False

    # Check effective access for Alice (STUDENT, in Lab Access group as direct user):
    alice_access = iam.get_user_effective_access(3, db=db, current_admin=admin)
    alice_doors = {d["device_id"]: d for d in alice_access["doors"]}
    assert alice_doors["DEV-LAB"]["can_unlock"] is True
    assert "direct user" in alice_doors["DEV-LAB"]["reason"]
    assert alice_doors["DEV-SRV"]["can_unlock"] is False

    # Check effective access for Bob (STUDENT, direct user on node 2 + in Server Team group on DEV-SRV):
    bob_access = iam.get_user_effective_access(4, db=db, current_admin=admin)
    bob_doors = {d["device_id"]: d for d in bob_access["doors"]}
    assert bob_doors["DEV-LAB"]["can_unlock"] is True
    assert "direct user access" in bob_doors["DEV-LAB"]["reason"]
    assert bob_doors["DEV-SRV"]["can_unlock"] is True
    assert "Server Team" in bob_doors["DEV-SRV"]["reason"]

    # Check RBAC matrix response includes groups and direct users
    matrix = infrastructure.get_rbac_matrix(db=db, current_admin=admin)
    assert len(matrix["groups"]) == 2
    node2 = next(n for n in matrix["nodes"] if n["node_id"] == 2)
    assert grp_lab.group_id in node2["group_ids"]
    assert 4 in node2["user_ids"]
    dev_srv = next(d for d in matrix["devices"] if d["device_id"] == "DEV-SRV")
    assert dev_srv["uses_device_override"] is True
    assert grp_srv.group_id in dev_srv["group_ids"]

    # Check Device Detail reflects override and groups
    detail = infrastructure.get_device_detail("DEV-SRV", db=db, current_admin=admin)
    assert detail["device"]["uses_device_override"] is True
    assert detail["device"]["assigned_group_ids"] == [grp_srv.group_id]


def test_navigation_engine_respects_node_access_group_roles():
    db = _make_session()
    admin = _seed_env(db)
    bg = BackgroundTasks()

    # Lobby (node 1) and AI Lab (node 2) both get "Staff Group" (role_id=2)
    grp = iam.create_access_group(
        schemas.AccessGroupCreate(group_name="Staff Only", role_ids=[2], user_ids=[]),
        background_tasks=bg,
        db=db,
        current_admin=admin,
    )
    for nid in ("1", "2"):
        infrastructure.toggle_rbac_matrix_group(
            infrastructure.RbacMatrixToggleGroupRequest(target_type="node", target_id=nid, group_id=grp.group_id, allowed=True),
            background_tasks=bg,
            db=db,
            current_admin=admin,
        )

    route = run_navigation(db, current_location=1, destination_node=2, rbac_role=2)
    assert [n["node_id"] for n in route["path"]] == [1, 2]


def test_system_role_immutability_and_governance_migration():
    db = _make_session()
    admin = _seed_env(db)
    r_visitor = Role(role_id=5, role_name="VISITOR", description="Visitor", is_system=False)
    r_legacy = Role(role_id=6, role_name="LEGACY_CUSTOM", description="Old custom role", is_system=False)
    db.add_all([r_visitor, r_legacy])
    db.commit()

    ensure_iam_governance_columns(db)
    db.expire_all()
    assert db.query(Role).filter_by(role_name="STUDENT").one().is_system is True
    assert db.query(Role).filter_by(role_name="VISITOR").one().is_system is True
    assert db.query(Role).filter_by(role_name="LEGACY_CUSTOM").one().is_system is False

    # POST /roles is disabled (403)
    with pytest.raises(HTTPException) as exc:
        iam.create_role(schemas.RoleCreate(role_name="PHD_STUDENT", description="Bad"), db=db, current_admin=admin)
    assert exc.value.status_code == 403

    bg = BackgroundTasks()
    # System role rename rejected (400), description update allowed (200)
    with pytest.raises(HTTPException) as exc_rename:
        iam.update_role(
            4,
            schemas.RoleUpdate(role_name="UNDERGRAD", description="Renamed"),
            background_tasks=bg,
            db=db,
            current_admin=admin,
        )
    assert exc_rename.value.status_code == 400

    updated = iam.update_role(
        4,
        schemas.RoleUpdate(role_name="STUDENT", description="University Student Affiliation"),
        background_tasks=bg,
        db=db,
        current_admin=admin,
    )
    assert updated.description == "University Student Affiliation"

    # System role delete rejected (403) even with 0 users
    with pytest.raises(HTTPException) as exc_del:
        iam.delete_role(5, background_tasks=bg, db=db, current_admin=admin)
    assert exc_del.value.status_code == 403

    # Unused legacy custom role can still be cleaned up
    res = iam.delete_role(6, background_tasks=bg, db=db, current_admin=admin)
    assert "deleted" in res["detail"].lower()


def _seed_academic_org(db):
    r_admin = Role(role_id=1, role_name="ADMIN", is_system=True)
    r_staff = Role(role_id=2, role_name="STAFF", is_system=True)
    r_lecturer = Role(role_id=3, role_name="LECTURER", is_system=True)
    r_student = Role(role_id=4, role_name="STUDENT", is_system=True)
    r_visitor = Role(role_id=5, role_name="VISITOR", is_system=True)
    db.add_all([r_admin, r_staff, r_lecturer, r_student, r_visitor])

    bldg = Building(building_id=1, building_name="FCI Block")
    fp = Floorplan(floorplan_id=1, building_id=1, floor_level=1, image_path="/static/uploads/f1.png", scale_ratio=1.0)
    n_lobby = Node(node_id=1, floorplan_id=1, coord_x=0.0, coord_y=0.0, node_type="ENTRANCE", room_label="Lobby")
    n_phd = Node(node_id=2, floorplan_id=1, coord_x=10.0, coord_y=0.0, node_type="LABORATORY", room_label="PhD Research Lab")
    n_sec = Node(node_id=3, floorplan_id=1, coord_x=20.0, coord_y=0.0, node_type="OFFICE", room_label="Security Control")
    n_course = Node(node_id=4, floorplan_id=1, coord_x=30.0, coord_y=0.0, node_type="LABORATORY", room_label="Robotics Studio")
    db.add_all([bldg, fp, n_lobby, n_phd, n_sec, n_course])
    db.flush()

    db.add_all([
        Device(device_id="DEV-PHD", device_name="PhD Lab Door", node_id=2, device_type="CLASSROOM", is_active=True),
        Device(device_id="DEV-SEC", device_name="Security Room Door", node_id=3, device_type="OFFICE", is_active=True),
        Device(device_id="DEV-COURSE", device_name="Robotics Door", node_id=4, device_type="CLASSROOM", is_active=True),
    ])

    # Acting head STF-00001 can lead multiple faculties/departments/programmes
    u_head = User(user_id=1, given_name="Chief", family_name="Admin", email="chief@campus.edu", is_active=True)
    u_head.roles = [r_admin, r_staff]
    u_sec = User(user_id=2, given_name="Siti", family_name="Security", email="siti@campus.edu", is_active=True)
    u_sec.roles = [r_staff]
    u_phd = User(user_id=3, given_name="Aina", family_name="PhD", email="aina@campus.edu", is_active=True)
    u_phd.roles = [r_student]
    u_deg = User(user_id=4, given_name="Bob", family_name="Degree", email="bob@campus.edu", is_active=True)
    u_deg.roles = [r_student]
    u_vis_ok = User(user_id=5, given_name="Valid", family_name="Visitor", email="vis1@ext.org", is_active=True)
    u_vis_ok.roles = [r_visitor]
    u_vis_exp = User(user_id=6, given_name="Expired", family_name="Visitor", email="vis2@ext.org", is_active=True)
    u_vis_exp.roles = [r_visitor]
    db.add_all([u_head, u_sec, u_phd, u_deg, u_vis_ok, u_vis_exp])
    db.flush()

    for uid in (1, 2, 3, 4, 5, 6):
        db.add(UserFaceEmbedding(user_id=uid, template_name="front", model_name="arcface_r50", embedding=b"\x01" * 16))

    db.add_all([
        Department(department_id="DEP-IT", department_name="IT Operations", manager_id="STF-00001"),
        Department(department_id="DEP-SEC", department_name="Campus Security", manager_id="STF-00001"),
        Faculty(faculty_id="FAC-FCI", faculty_name="Faculty of Computing", dean_id="STF-00001"),
        Faculty(faculty_id="FAC-BUS", faculty_name="Faculty of Business", dean_id="STF-00001"),
        Programme(programme_id="PRG-PHD-CS", programme_name="PhD in Computer Science", faculty_id="FAC-FCI", study_level="PHD", hop_id="STF-00001"),
        Programme(programme_id="PRG-BSC-CS", programme_name="BSc Computer Science", faculty_id="FAC-FCI", study_level="DEGREE", hop_id="STF-00001"),
    ])
    db.flush()

    db.add_all([
        Staff(staff_id="STF-00001", user_id=1, department_id="DEP-IT", position="Director", staff_type="ADMINISTRATIVE"),
        Staff(staff_id="STF-00002", user_id=2, department_id="DEP-SEC", position="Lead Security Officer", staff_type="SECURITY"),
        Student(
            student_id="QIU-202407-000001",
            user_id=3,
            programme_id="PRG-PHD-CS",
            faculty_id="FAC-FCI",
            intake=202407,
            enrollment_status="ACTIVE",
            enrolled_since=datetime.date(2024, 7, 1),
        ),
        Student(
            student_id="QIU-202407-000002",
            user_id=4,
            programme_id="PRG-BSC-CS",
            faculty_id="FAC-FCI",
            intake=202407,
            enrollment_status="ACTIVE",
            enrolled_since=datetime.date(2024, 7, 1),
        ),
        Visitor(
            visitor_id="VIS-000001",
            user_id=5,
            id_number="A111",
            access_start=datetime.datetime.utcnow() - datetime.timedelta(hours=1),
            access_expiry=datetime.datetime.utcnow() + datetime.timedelta(days=1),
            registered_by=1,
        ),
        Visitor(
            visitor_id="VIS-000002",
            user_id=6,
            id_number="A222",
            access_start=datetime.datetime.utcnow() - datetime.timedelta(days=2),
            access_expiry=datetime.datetime.utcnow() - datetime.timedelta(hours=1),
            registered_by=1,
        ),
        Course(course_id=10, course_code="ROB401", course_name="Robotics Lab", credit_hours=3, programme_id="PRG-BSC-CS", course_level="UNDERGRADUATE", is_active=True),
        CourseEnrollment(student_id="QIU-202407-000002", course_id=10, semester=202607, academic_year="2025/2026", status="ENROLLED"),
    ])
    db.commit()
    return SimpleNamespace(user_id=1)


def test_dynamic_membership_rules_lifecycle_revocation_and_edge_sync():
    from pathlib import Path
    import sys as _sys
    _cloud_root = str(Path(__file__).resolve().parents[3])
    if _cloud_root not in _sys.path:
        _sys.path.insert(0, _cloud_root)
    from sync.cloud_to_edge.cloud_sync_service import SQLAlchemyDownstreamHandler
    _repo_root = str(Path(__file__).resolve().parents[4])
    if _repo_root not in _sys.path:
        _sys.path.insert(0, _repo_root)
    from access_control.facial_recognition.src.access_policy import evaluate_access

    db = _make_session()
    admin = _seed_academic_org(db)
    bg = BackgroundTasks()

    # Persisted Staff.staff_type and Student.study_level via Programme
    assert db.query(Staff).filter_by(staff_id="STF-00002").one().staff_type == "SECURITY"
    assert db.query(Student).filter_by(student_id="QIU-202407-000001").one().study_level == "PHD"

    # Validation: semester without course_id fails, unknown programme fails
    with pytest.raises(HTTPException):
        iam.preview_access_group_rules(
            schemas.AccessGroupPreviewRequest(membership_rules=[schemas.AccessGroupRule(semester=202607)]),
            db=db,
            current_admin=admin,
        )
    with pytest.raises(HTTPException):
        iam.preview_access_group_rules(
            schemas.AccessGroupPreviewRequest(membership_rules=[schemas.AccessGroupRule(programme_id="PRG-NOPE")]),
            db=db,
            current_admin=admin,
        )

    # Preview PhD + active Visitor (OR-of-AND)
    preview = iam.preview_access_group_rules(
        schemas.AccessGroupPreviewRequest(
            membership_rules=[
                schemas.AccessGroupRule(role_name="STUDENT", faculty_id="FAC-FCI", study_level=schemas.StudyLevelEnum.PHD),
                schemas.AccessGroupRule(role_name="VISITOR"),
            ]
        ),
        db=db,
        current_admin=admin,
    )
    assert preview.total_matched == 2
    assert {u.user_id for u in preview.sample_users} == {3, 5}  # u_vis_exp (6) excluded automatically!

    # Create dynamic groups for PhD Lab, Security Staff, and Course ROB401
    grp_phd = iam.create_access_group(
        schemas.AccessGroupCreate(
            group_name="FCI PhD Researchers",
            membership_rules=[schemas.AccessGroupRule(role_name="STUDENT", faculty_id="FAC-FCI", study_level=schemas.StudyLevelEnum.PHD)],
        ),
        background_tasks=bg,
        db=db,
        current_admin=admin,
    )
    grp_sec = iam.create_access_group(
        schemas.AccessGroupCreate(
            group_name="Campus Security Team",
            membership_rules=[
                schemas.AccessGroupRule(
                    role_name="STAFF",
                    department_id="DEP-SEC",
                    staff_type=schemas.StaffTypeEnum.SECURITY,
                    position_contains="security",
                )
            ],
        ),
        background_tasks=bg,
        db=db,
        current_admin=admin,
    )
    grp_course = iam.create_access_group(
        schemas.AccessGroupCreate(
            group_name="ROB401 Enrolled Cohort",
            membership_rules=[schemas.AccessGroupRule(course_id=10, semester=202607)],
        ),
        background_tasks=bg,
        db=db,
        current_admin=admin,
    )
    assert grp_phd.dynamic_user_count == 1
    assert grp_sec.dynamic_user_count == 1
    assert grp_course.dynamic_user_count == 1

    # Assign groups to nodes
    infrastructure.toggle_rbac_matrix_group(
        infrastructure.RbacMatrixToggleGroupRequest(target_type="node", target_id="2", group_id=grp_phd.group_id, allowed=True),
        background_tasks=bg, db=db, current_admin=admin,
    )
    infrastructure.toggle_rbac_matrix_group(
        infrastructure.RbacMatrixToggleGroupRequest(target_type="node", target_id="3", group_id=grp_sec.group_id, allowed=True),
        background_tasks=bg, db=db, current_admin=admin,
    )
    infrastructure.toggle_rbac_matrix_group(
        infrastructure.RbacMatrixToggleGroupRequest(target_type="node", target_id="4", group_id=grp_course.group_id, allowed=True),
        background_tasks=bg, db=db, current_admin=admin,
    )

    # Check effective access & audit reason for PhD student Aina (user 3)
    aina_eff = iam.get_user_effective_access(3, db=db, current_admin=admin)
    aina_doors = {d["device_id"]: d for d in aina_eff["doors"]}
    assert aina_doors["DEV-PHD"]["can_unlock"] is True
    assert "dynamic rule match" in aina_doors["DEV-PHD"]["reason"]
    assert aina_doors["DEV-COURSE"]["can_unlock"] is False

    # Check Kiosk global nodes honors AccessGroup roles
    grp_staff_group = iam.create_access_group(
        schemas.AccessGroupCreate(group_name="Staff Lounge Group", role_ids=[2], user_ids=[]),
        background_tasks=bg,
        db=db,
        current_admin=admin,
    )
    infrastructure.toggle_rbac_matrix_group(
        infrastructure.RbacMatrixToggleGroupRequest(target_type="node", target_id="3", group_id=grp_staff_group.group_id, allowed=True),
        background_tasks=bg,
        db=db,
        current_admin=admin,
    )
    kiosk_staff = mapping.kiosk_global_nodes(role="STAFF", db=db, _=None)
    kiosk_visitor = mapping.kiosk_global_nodes(role="VISITOR", db=db, _=None)
    assert any(n["node_id"] == 3 for n in kiosk_staff) is True
    assert any(n["node_id"] == 3 for n in kiosk_visitor) is False

    # Check cloud-to-edge sync payload includes dynamic user_id=3 on node 2 and edge evaluate_access allows
    sync_payload = SQLAlchemyDownstreamHandler().get_delta_updates(db, None)
    node2_users = [x.user_id for x in sync_payload["node_user_access"] if x.node_id == 2]
    assert node2_users == [3]
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    decision = evaluate_access(
        user_id=3,
        is_active=True,
        user_role_ids=[4],
        allowed_role_ids=[],
        allowed_user_ids=node2_users,
        node_id=2,
        policy_version=sync_payload["policy_version"],
        policy_synced_at=now_utc,
        now=now_utc,
    )
    assert decision.allowed is True

    # Lifecycle revocation 1: Graduate Aina -> immediately removed from PhD lab & edge sync!
    iam.update_student(
        "QIU-202407-000001",
        schemas.StudentUpdate(enrollment_status=schemas.EnrollmentStatusEnum.GRADUATED),
        background_tasks=bg,
        db=db,
        current_admin=admin,
    )
    sync_after_grad = SQLAlchemyDownstreamHandler().get_delta_updates(db, None)
    node2_users_after = [x.user_id for x in sync_after_grad["node_user_access"] if x.node_id == 2]
    assert node2_users_after == []
    denied = evaluate_access(
        user_id=3,
        is_active=True,
        user_role_ids=[4],
        allowed_role_ids=[],
        allowed_user_ids=node2_users_after,
        node_id=2,
        policy_version=sync_after_grad["policy_version"],
        policy_synced_at=now_utc,
        now=now_utc,
    )
    assert denied.allowed is False

    # Lifecycle revocation 2: Withdraw Bob from ROB401 -> immediately removed from node 4!
    enr = db.query(CourseEnrollment).filter_by(student_id="QIU-202407-000002", course_id=10).one()
    academics.update_enrollment(
        enr.enrollment_id,
        schemas.CourseEnrollmentUpdate(status=schemas.EnrollmentStatusAcademicEnum.WITHDRAWN),
        background_tasks=bg,
        db=db,
        current_admin=admin,
    )
    assert 4 not in resolve_all_node_policies(db)[4]["effective_user_ids"]

    # Lifecycle revocation 3: Reassign Siti's staff_type -> immediately removed from Security Control!
    iam.update_staff(
        "STF-00002",
        schemas.StaffUpdate(staff_type=schemas.StaffTypeEnum.ADMINISTRATIVE),
        background_tasks=bg,
        db=db,
        current_admin=admin,
    )
    assert 2 not in resolve_all_node_policies(db)[3]["effective_user_ids"]

    # RBAC matrix exposes rule_summaries & dynamic_user_count
    matrix = infrastructure.get_rbac_matrix(db=db, current_admin=admin)
    assert any("rule_summaries" in g and "dynamic_user_count" in g for g in matrix["groups"])


def test_surveillance_logs_pagination_and_notification_retry_delete():
    db = _make_session()
    admin = _seed_academic_org(db)

    db.add_all([
        SurveillanceLog(sync_key="s1", user_id=2, device_id="DEV-SEC", recognition_status="RECOGNIZED", confidence_score=0.88, matched_template="front"),
        SurveillanceLog(sync_key="s2", user_id=None, device_id="DEV-SEC", recognition_status="UNKNOWN", confidence_score=0.22, matched_template=None),
    ])
    notif = Notification(
        recipient_user_id=2,
        event_type="APPOINTMENT_REMINDER",
        title="Meeting Reminder",
        body="Room 101",
        status="FAILED",
        attempt_count=1,
        delivery_error="Previous timeout",
    )
    db.add(notif)
    db.commit()

    page_unknown = infrastructure.list_surveillance_logs_paginated(
        page=1, page_size=10, q="unknown", recognition_status="ALL", device_id=None, date_from=None, date_to=None, db=db, current_admin=admin
    )
    assert page_unknown["total"] == 1
    assert page_unknown["items"][0]["recognition_status"] == "UNKNOWN"

    page_rec = infrastructure.list_surveillance_logs_paginated(
        page=1, page_size=10, q="Siti", recognition_status="RECOGNIZED", device_id="DEV-SEC", date_from=None, date_to=None, db=db, current_admin=admin
    )
    assert page_rec["total"] == 1
    assert page_rec["items"][0]["full_name"] == "Siti Security"

    retried = academics.retry_notification(notif.notification_id, db=db, current_admin=admin)
    assert retried.attempt_count == 2
    assert retried.status in {"QUEUED", "RETRYING"}

    del_res = academics.delete_notification(notif.notification_id, db=db, current_admin=admin)
    assert "deleted" in del_res["detail"].lower()

