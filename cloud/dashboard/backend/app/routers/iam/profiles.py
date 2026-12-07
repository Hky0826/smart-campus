"""Role-specific profile CRUD endpoints (students, lecturers, staff, visitors, admins)."""

from fastapi import APIRouter

from .common import *  # noqa: F401,F403
from .users import delete_user

router = APIRouter()


def _eager_profile_query(db: Session, model):
    """Eager-load user sub-profiles, roles, and embeddings to avoid N+1 serialization queries."""
    return db.query(model).options(
        joinedload(model.user).selectinload(User.roles),
        joinedload(model.user).selectinload(User.embeddings),
        joinedload(model.user).joinedload(User.student),
        joinedload(model.user).joinedload(User.lecturer),
        joinedload(model.user).joinedload(User.staff),
        joinedload(model.user).joinedload(User.visitor),
        joinedload(model.user).joinedload(User.admin),
    )


# ==========================================
# STUDENTS PROFILE CRUD (SYSTEM_ADMIN or SUPER_ADMIN)
# ==========================================
@router.get("/students", response_model=List[schemas.StudentResponse])
def list_students(db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    return _eager_profile_query(db, Student).all()

@router.post("/students", response_model=schemas.StudentResponse)
def create_student(student_in: schemas.StudentCreate, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    intake = normalize_intake(student_in.intake)
    student_id = student_in.student_id
    if not student_id:
        student_id = generate_global_student_id(db, intake)
    elif not student_id.startswith(f"QIU-{intake}-"):
        raise HTTPException(status_code=400, detail="Student ID prefix must match the intake")
    else:
        if db.query(Student).filter_by(student_id=student_id).first():
            raise HTTPException(status_code=400, detail="Student ID already exists")

    # 2. Get or create User
    if student_in.user_id is not None:
        user = db.query(User).filter_by(user_id=student_in.user_id).first()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        if db.query(Student).filter_by(user_id=user.user_id).first():
            raise HTTPException(status_code=400, detail="This user already has a Student profile")
    else:
        if not student_in.user:
            raise HTTPException(status_code=400, detail="User registration data is required for a new user")
        if db.query(User).filter_by(email=student_in.user.email).first():
            raise HTTPException(status_code=400, detail="email already taken")
            
        role_ids = []
        if student_in.user.role_ids:
            role_ids.extend(student_in.user.role_ids)
        if student_in.user.role_id and student_in.user.role_id not in role_ids:
            role_ids.append(student_in.user.role_id)
            
        roles = []
        if role_ids:
            roles = db.query(Role).filter(Role.role_id.in_(role_ids)).all()
            
        user = User(
            given_name=student_in.user.given_name,
            family_name=student_in.user.family_name,
            email=student_in.user.email,
            is_active=student_in.user.is_active
        )
        if roles:
            user.roles = roles
            
        db.add(user)
        db.flush()
        
    # 3. Create Student
    fac = resolve_faculty(db, student_in.faculty_id, student_in.faculty) if (student_in.faculty_id or student_in.faculty) else None
    prog = resolve_programme(
        db,
        programme_id=student_in.programme_id,
        programme_name=student_in.program,
        faculty_id=fac.faculty_id if fac else None,
    )
    if fac is None:
        fac = resolve_faculty(db, prog.faculty_id)
    student = Student(
        student_id=student_id,
        user_id=user.user_id,
        programme_id=prog.programme_id,
        faculty_id=fac.faculty_id,
        intake=intake,
        enrollment_status=student_in.enrollment_status,
        enrolled_since=student_in.enrolled_since
    )
    db.add(student)
    _touch_user(user)
    db.commit()
    db.refresh(student)
    _schedule_edge_sync(background_tasks)
    return student

@router.put("/students/{student_id}", response_model=schemas.StudentResponse)
def update_student(student_id: str, student_in: schemas.StudentUpdate, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    student = db.query(Student).filter_by(student_id=student_id).first()
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")
        
    student_data = student_in.model_dump(exclude_unset=True)
    user_data = student_data.pop("user", None)
    program = student_data.pop("program", None)
    faculty = student_data.pop("faculty", None)
    programme_id = student_data.pop("programme_id", None)
    faculty_id = student_data.pop("faculty_id", None)
    student_data.pop("study_level", None)
    
    # Update Student fields
    for field, val in student_data.items():
        if hasattr(student, field):
            setattr(student, field, val)
        
    if faculty_id or faculty:
        fac = resolve_faculty(db, faculty_id, faculty)
        student.faculty_id = fac.faculty_id
        if programme_id or program:
            prog = resolve_programme(db, programme_id, program, fac.faculty_id)
            student.programme_id = prog.programme_id
    elif programme_id or program:
        prog = resolve_programme(db, programme_id, program, student.faculty_id)
        student.programme_id = prog.programme_id
        
    # Update User fields if provided
    if user_data:
        apply_user_update(db, student.user, user_data)
    _touch_user(student.user)
            
    db.commit()
    db.refresh(student)
    _schedule_edge_sync(background_tasks)
    return student

@router.delete("/students/{student_id}")
def delete_student(student_id: str, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    student = db.query(Student).filter_by(student_id=student_id).first()
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")
    user = student.user
    db.delete(student)
    db.flush()
    _touch_user(user)
    check_and_delete_user_if_orphaned(db, user)
    db.commit()
    _schedule_edge_sync(background_tasks)
    return {"detail": "Student profile deleted successfully"}

# ==========================================
# LECTURERS PROFILE CRUD (SYSTEM_ADMIN or SUPER_ADMIN)
# ==========================================
@router.get("/lecturers", response_model=List[schemas.LecturerResponse])
def list_lecturers(db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    return _eager_profile_query(db, Lecturer).all()

@router.post("/lecturers", response_model=schemas.LecturerResponse)
def create_lecturer(lecturer_in: schemas.LecturerCreate, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    # 1. Determine lecturer_id
    lecturer_id = lecturer_in.lecturer_id
    if not lecturer_id:
        lecturer_id = generate_unique_id(db, Lecturer, "LEC-", "lecturer_id")
    else:
        if db.query(Lecturer).filter_by(lecturer_id=lecturer_id).first():
            raise HTTPException(status_code=400, detail="Lecturer ID already exists")
            
    # 2. Get or create User
    if lecturer_in.user_id is not None:
        user = db.query(User).filter_by(user_id=lecturer_in.user_id).first()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        if db.query(Lecturer).filter_by(user_id=user.user_id).first():
            raise HTTPException(status_code=400, detail="This user already has a Lecturer profile")
    else:
        if not lecturer_in.user:
            raise HTTPException(status_code=400, detail="User registration data is required for a new user")
        if db.query(User).filter_by(email=lecturer_in.user.email).first():
            raise HTTPException(status_code=400, detail="email already taken")
            
        role_ids = []
        if lecturer_in.user.role_ids:
            role_ids.extend(lecturer_in.user.role_ids)
        if lecturer_in.user.role_id and lecturer_in.user.role_id not in role_ids:
            role_ids.append(lecturer_in.user.role_id)
            
        roles = []
        if role_ids:
            roles = db.query(Role).filter(Role.role_id.in_(role_ids)).all()
            
        user = User(
            given_name=lecturer_in.user.given_name,
            family_name=lecturer_in.user.family_name,
            email=lecturer_in.user.email,
            is_active=lecturer_in.user.is_active
        )
        if roles:
            user.roles = roles
            
        db.add(user)
        db.flush()
        
    # Find or create Staff record first for the Lecturer!
    staff = db.query(Staff).filter_by(user_id=user.user_id).first()
    dept = resolve_department(db, lecturer_in.department_id, lecturer_in.department)
    if not staff:
        staff = Staff(
            staff_id=generate_unique_id(db, Staff, "STF-", "staff_id"),
            user_id=user.user_id,
            department_id=dept.department_id,
            position=lecturer_in.position,
            office_node_id=lecturer_in.office_node_id
        )
        db.add(staff)
        db.flush()
        
    fac = resolve_faculty(db, lecturer_in.faculty_id, lecturer_in.faculty)
    
    lecturer = Lecturer(
        lecturer_id=lecturer_id,
        user_id=user.user_id,
        staff_id=staff.staff_id,
        faculty_id=fac.faculty_id,
        Position_desc=lecturer_in.position,
        office_node_id=lecturer_in.office_node_id
    )
    db.add(lecturer)
    _touch_user(user)
    db.commit()
    db.refresh(lecturer)
    _schedule_edge_sync(background_tasks)
    return lecturer

@router.put("/lecturers/{lecturer_id}", response_model=schemas.LecturerResponse)
def update_lecturer(lecturer_id: str, lecturer_in: schemas.LecturerUpdate, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    lecturer = db.query(Lecturer).filter_by(lecturer_id=lecturer_id).first()
    if not lecturer:
        raise HTTPException(status_code=404, detail="Lecturer not found")
        
    lecturer_data = lecturer_in.model_dump(exclude_unset=True)
    user_data = lecturer_data.pop("user", None)
    department = lecturer_data.pop("department", None)
    faculty = lecturer_data.pop("faculty", None)
    department_id = lecturer_data.pop("department_id", None)
    faculty_id = lecturer_data.pop("faculty_id", None)
    position = lecturer_data.pop("position", None)
    is_head_of_department = lecturer_data.pop("is_head_of_department", None)
    office_node_id = lecturer_data.pop("office_node_id", None)
    
    # Update Lecturer fields
    for field, val in lecturer_data.items():
        if hasattr(lecturer, field):
            setattr(lecturer, field, val)
        
    if position is not None:
        lecturer.Position_desc = position
        if lecturer.staff:
            lecturer.staff.position = position
            
    if office_node_id is not None:
        lecturer.office_node_id = office_node_id
        if lecturer.staff:
            lecturer.staff.office_node_id = office_node_id
            
    if department_id is not None or department is not None:
        dept = resolve_department(db, department_id, department)
        if lecturer.staff:
            lecturer.staff.department_id = dept.department_id
            
    if faculty_id is not None or faculty is not None:
        fac = resolve_faculty(db, faculty_id, faculty)
        lecturer.faculty_id = fac.faculty_id
        
    if user_data:
        apply_user_update(db, lecturer.user, user_data)
    _touch_user(lecturer.user)
            
    db.commit()
    db.refresh(lecturer)
    _schedule_edge_sync(background_tasks)
    return lecturer

@router.delete("/lecturers/{lecturer_id}")
def delete_lecturer(lecturer_id: str, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    lecturer = db.query(Lecturer).filter_by(lecturer_id=lecturer_id).first()
    if not lecturer:
        raise HTTPException(status_code=404, detail="Lecturer not found")
    user = lecturer.user
    db.delete(lecturer)
    db.flush()
    _touch_user(user)
    check_and_delete_user_if_orphaned(db, user)
    db.commit()
    _schedule_edge_sync(background_tasks)
    return {"detail": "Lecturer profile deleted successfully"}

# ==========================================
# STAFF PROFILE CRUD (SYSTEM_ADMIN or SUPER_ADMIN)
# ==========================================
@router.get("/staff", response_model=List[schemas.StaffResponse])
def list_staff(db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    return _eager_profile_query(db, Staff).all()

@router.post("/staff", response_model=schemas.StaffResponse)
def create_staff(staff_in: schemas.StaffCreate, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    # 1. Determine staff_id
    staff_id = staff_in.staff_id
    if not staff_id:
        staff_id = generate_unique_id(db, Staff, "STF-", "staff_id")
    else:
        if db.query(Staff).filter_by(staff_id=staff_id).first():
            raise HTTPException(status_code=400, detail="Staff ID already exists")
            
    # 2. Get or create User
    if staff_in.user_id is not None:
        user = db.query(User).filter_by(user_id=staff_in.user_id).first()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        if db.query(Staff).filter_by(user_id=user.user_id).first():
            raise HTTPException(status_code=400, detail="This user already has a Staff profile")
    else:
        if not staff_in.user:
            raise HTTPException(status_code=400, detail="User registration data is required for a new user")
        if db.query(User).filter_by(email=staff_in.user.email).first():
            raise HTTPException(status_code=400, detail="email already taken")
            
        role_ids = []
        if staff_in.user.role_ids:
            role_ids.extend(staff_in.user.role_ids)
        if staff_in.user.role_id and staff_in.user.role_id not in role_ids:
            role_ids.append(staff_in.user.role_id)
            
        roles = []
        if role_ids:
            roles = db.query(Role).filter(Role.role_id.in_(role_ids)).all()
            
        user = User(
            given_name=staff_in.user.given_name,
            family_name=staff_in.user.family_name,
            email=staff_in.user.email,
            is_active=staff_in.user.is_active
        )
        if roles:
            user.roles = roles
            
        db.add(user)
        db.flush()
        
    dept = resolve_department(db, staff_in.department_id, staff_in.department)
    staff = Staff(
        staff_id=staff_id,
        user_id=user.user_id,
        department_id=dept.department_id,
        position=staff_in.position,
        staff_type=staff_in.staff_type.value if hasattr(staff_in.staff_type, "value") else str(staff_in.staff_type or "ADMINISTRATIVE"),
        office_node_id=staff_in.office_node_id
    )
    db.add(staff)
    _touch_user(user)
    db.commit()
    db.refresh(staff)
    _schedule_edge_sync(background_tasks)
    return staff

@router.put("/staff/{staff_id}", response_model=schemas.StaffResponse)
def update_staff(staff_id: str, staff_in: schemas.StaffUpdate, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    staff = db.query(Staff).filter_by(staff_id=staff_id).first()
    if not staff:
        raise HTTPException(status_code=404, detail="Staff not found")
        
    staff_data = staff_in.model_dump(exclude_unset=True)
    user_data = staff_data.pop("user", None)
    department = staff_data.pop("department", None)
    department_id = staff_data.pop("department_id", None)
    staff_type = staff_data.pop("staff_type", None)
    
    for field, val in staff_data.items():
        if hasattr(staff, field):
            setattr(staff, field, val)

    if staff_type is not None:
        staff.staff_type = staff_type.value if hasattr(staff_type, "value") else str(staff_type)
        
    if department_id is not None or department is not None:
        dept = resolve_department(db, department_id, department)
        staff.department_id = dept.department_id
        
    if user_data:
        apply_user_update(db, staff.user, user_data)
    _touch_user(staff.user)
            
    db.commit()
    db.refresh(staff)
    _schedule_edge_sync(background_tasks)
    return staff

@router.delete("/staff/{staff_id}")
def delete_staff(staff_id: str, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    staff = db.query(Staff).filter_by(staff_id=staff_id).first()
    if not staff:
        raise HTTPException(status_code=404, detail="Staff not found")
    user = staff.user
    db.delete(staff)
    db.flush()
    _touch_user(user)
    check_and_delete_user_if_orphaned(db, user)
    db.commit()
    _schedule_edge_sync(background_tasks)
    return {"detail": "Staff profile deleted successfully"}

# ==========================================
# VISITORS PROFILE CRUD (SYSTEM_ADMIN or SUPER_ADMIN)
# ==========================================
@router.get("/visitors", response_model=List[schemas.VisitorResponse])
def list_visitors(db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    return _eager_profile_query(db, Visitor).all()

@router.post("/visitors", response_model=schemas.VisitorResponse)
def create_visitor(visitor_in: schemas.VisitorCreate, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    # 1. Determine visitor_id
    visitor_id = visitor_in.visitor_id
    if not visitor_id:
        visitor_id = generate_unique_id(db, Visitor, "VIS-", "visitor_id")
    else:
        if db.query(Visitor).filter_by(visitor_id=visitor_id).first():
            raise HTTPException(status_code=400, detail="Visitor ID already exists")
            
    # 2. Get or create User
    if visitor_in.user_id is not None:
        user = db.query(User).filter_by(user_id=visitor_in.user_id).first()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        if db.query(Visitor).filter_by(user_id=user.user_id).first():
            raise HTTPException(status_code=400, detail="This user already has a Visitor profile")
    else:
        if not visitor_in.user:
            raise HTTPException(status_code=400, detail="User registration data is required for a new user")
        if db.query(User).filter_by(email=visitor_in.user.email).first():
            raise HTTPException(status_code=400, detail="email already taken")
            
        role_ids = []
        if visitor_in.user.role_ids:
            role_ids.extend(visitor_in.user.role_ids)
        if visitor_in.user.role_id and visitor_in.user.role_id not in role_ids:
            role_ids.append(visitor_in.user.role_id)
            
        roles = []
        if role_ids:
            roles = db.query(Role).filter(Role.role_id.in_(role_ids)).all()
            
        user = User(
            given_name=visitor_in.user.given_name,
            family_name=visitor_in.user.family_name,
            email=visitor_in.user.email,
            is_active=visitor_in.user.is_active
        )
        if roles:
            user.roles = roles
            
        db.add(user)
        db.flush()
        
    visitor = Visitor(
        visitor_id=visitor_id,
        user_id=user.user_id,
        id_number=visitor_in.id_number,
        organization=visitor_in.organization,
        visit_purpose=visitor_in.visit_purpose,
        access_start=visitor_in.access_start or user.enrolled_at or datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None),
        access_expiry=visitor_in.access_expiry,
        registered_by=visitor_in.registered_by if visitor_in.registered_by else current_admin.user_id
    )
    db.add(visitor)
    _touch_user(user)
    db.commit()
    db.refresh(visitor)
    _schedule_edge_sync(background_tasks)
    return visitor

@router.put("/visitors/{visitor_id}", response_model=schemas.VisitorResponse)
def update_visitor(visitor_id: str, visitor_in: schemas.VisitorUpdate, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    visitor = db.query(Visitor).filter_by(visitor_id=visitor_id).first()
    if not visitor:
        raise HTTPException(status_code=404, detail="Visitor not found")
        
    visitor_data = visitor_in.model_dump(exclude_unset=True)
    user_data = visitor_data.pop("user", None)
    
    for field, val in visitor_data.items():
        if hasattr(visitor, field):
            setattr(visitor, field, val)
        
    if user_data:
        apply_user_update(db, visitor.user, user_data)
    _touch_user(visitor.user)
            
    db.commit()
    db.refresh(visitor)
    _schedule_edge_sync(background_tasks)
    return visitor

@router.delete("/visitors/{visitor_id}")
def delete_visitor(visitor_id: str, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    visitor = db.query(Visitor).filter_by(visitor_id=visitor_id).first()
    if not visitor:
        raise HTTPException(status_code=404, detail="Visitor not found")
    user = visitor.user
    db.delete(visitor)
    db.flush()
    _touch_user(user)
    check_and_delete_user_if_orphaned(db, user)
    db.commit()
    _schedule_edge_sync(background_tasks)
    return {"detail": "Visitor profile deleted successfully"}

# ==========================================
# ADMINS PROFILE CRUD (SYSTEM_ADMIN or SUPER_ADMIN)
# ==========================================
@router.get("/admins", response_model=List[schemas.AdminResponse])
def list_admins(db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    return db.query(Admin).all()

@router.post("/admins", response_model=schemas.AdminResponse)
def create_admin(admin_in: schemas.AdminCreate, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    user_input = admin_in.user
    try:
        password = validate_strong_password(admin_in.password, name_parts=tuple(filter(None, (user_input.given_name if user_input else "", user_input.family_name if user_input else "", user_input.email if user_input else ""))))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Password does not meet security requirements") from exc
    # 1. Determine admin_id
    admin_id = admin_in.admin_id
    if not admin_id:
        admin_id = generate_unique_id(db, Admin, "ADM-", "admin_id")
    else:
        if db.query(Admin).filter_by(admin_id=admin_id).first():
            raise HTTPException(status_code=400, detail="Admin ID already exists")
            
    # 2. Get or create User
    if admin_in.user_id is not None:
        user = db.query(User).filter_by(user_id=admin_in.user_id).first()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        if db.query(Admin).filter_by(user_id=user.user_id).first():
            raise HTTPException(status_code=400, detail="This user already has an Admin profile")
    else:
        if not admin_in.user:
            raise HTTPException(status_code=400, detail="User registration data is required for a new user")
        if db.query(User).filter_by(email=admin_in.user.email).first():
            raise HTTPException(status_code=400, detail="email already taken")
            
        user = User(
            given_name=admin_in.user.given_name,
            family_name=admin_in.user.family_name,
            email=admin_in.user.email,
            is_active=admin_in.user.is_active
        )
        admin_role = db.query(Role).filter_by(role_name="ADMIN").first()
        if admin_role:
            user.roles.append(admin_role)
        db.add(user)
        db.flush()

    # 3. Find or auto-create Staff profile (the trigger)
    staff = db.query(Staff).filter_by(user_id=user.user_id).first()
    if not staff:
        dept = resolve_department(db, admin_in.department_id, admin_in.department or "DEP-IT")
        staff = Staff(
            staff_id=generate_unique_id(db, Staff, "STF-", "staff_id"),
            user_id=user.user_id,
            department_id=dept.department_id,
            position="System Administrator",
            office_node_id=admin_in.office_node_id
        )
        db.add(staff)
        db.flush()
        
    password_hash = get_password_hash(password)
    
    admin = Admin(
        admin_id=admin_id,
        user_id=user.user_id,
        staff_id=staff.staff_id,
        admin_type=admin_in.admin_type,
        password_hash=password_hash,
        must_change_password=True,
    )
    db.add(admin)
    _touch_user(user)
    record_audit(db, actor_user_id=current_admin.user_id, action="admin_created", target_type="admin", target_id=admin_id, result="success")
    db.commit()
    db.refresh(admin)
    _schedule_edge_sync(background_tasks)
    return admin

@router.put("/admins/{admin_id}", response_model=schemas.AdminResponse)
def update_admin(admin_id: str, admin_in: schemas.AdminUpdate, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    admin = db.query(Admin).filter_by(admin_id=admin_id).first()
    if not admin:
        raise HTTPException(status_code=404, detail="Admin not found")
        
    admin_data = admin_in.model_dump(exclude_unset=True)
    user_data = admin_data.pop("user", None)
    password = admin_data.pop("password", None)
    department = admin_data.pop("department", None)
    department_id = admin_data.pop("department_id", None)
    office_node_id = admin_data.pop("office_node_id", None)
    
    for field, val in admin_data.items():
        if hasattr(admin, field):
            setattr(admin, field, val)
        
    if password:
        try:
            password = validate_strong_password(password, name_parts=(admin.user.given_name, admin.user.family_name, admin.user.email))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Password does not meet security requirements") from exc
        admin.password_hash = get_password_hash(password)
        admin.must_change_password = False
        for session in admin.user.sessions:
            session.is_revoked = True
        
    if department_id is not None or department is not None:
        dept = resolve_department(db, department_id, department)
        if admin.staff:
            admin.staff.department_id = dept.department_id
            
    if office_node_id is not None:
        if admin.staff:
            admin.staff.office_node_id = office_node_id
            
    if user_data:
        apply_user_update(db, admin.user, user_data)
    _touch_user(admin.user)

    record_audit(db, actor_user_id=current_admin.user_id, action="admin_updated", target_type="admin", target_id=admin_id, result="success", details={"privilege": admin.admin_type})
            
    db.commit()
    db.refresh(admin)
    _schedule_edge_sync(background_tasks)
    return admin

@router.delete("/admins/{admin_id}")
def delete_admin(admin_id: str, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    if admin_id == current_admin.admin_id:
        raise HTTPException(status_code=400, detail="Cannot delete your own admin account")
    admin = db.query(Admin).filter_by(admin_id=admin_id).first()
    if not admin:
        raise HTTPException(status_code=404, detail="Admin not found")
    user = admin.user
    db.delete(admin)
    db.flush()
    _touch_user(user)
    check_and_delete_user_if_orphaned(db, user)
    db.commit()
    _schedule_edge_sync(background_tasks)
    return {"detail": "Admin profile deleted successfully"}

