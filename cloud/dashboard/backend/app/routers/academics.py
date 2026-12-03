import os
import sys
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from sqlalchemy import or_
from sqlalchemy.orm import Session, joinedload
from typing import List, Optional
from datetime import datetime, time

from app.core.database import get_db
from app.core.security import verify_system_admin
from app.models.models import Course, CourseEnrollment, Timetable, Appointment, Notification, User, Student, Lecturer, Staff, Node, Role
from app.services.notification_broker import build_notification, Broker
from app.schemas import schemas
from app.routers.iam import resolve_faculty, resolve_programme

try:
    _cloud_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
    if _cloud_root not in sys.path:
        sys.path.insert(0, _cloud_root)
    from sync.cloud_to_edge.cloud_sync_service import push_sync_to_all_edges
except Exception:
    try:
        from cloud_sync_service import push_sync_to_all_edges
    except Exception:
        push_sync_to_all_edges = None

router = APIRouter(prefix="/academics", tags=["Academic & Scheduling Operations"])

def user_has_any_role(user: User, allowed_roles: set[str]) -> bool:
    return any(role.role_name in allowed_roles for role in user.roles)

def role_names(user: User) -> str:
    return ", ".join(role.role_name for role in user.roles) or "none"

# ==========================================
# COURSE REGISTRY CRUD (SYSTEM_ADMIN or SUPER_ADMIN)
# ==========================================
@router.get("/courses", response_model=List[schemas.CourseResponse])
def list_courses(db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    return db.query(Course).all()

@router.post("/courses", response_model=schemas.CourseResponse)
def create_course(course_in: schemas.CourseCreate, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    existing = db.query(Course).filter_by(course_code=course_in.course_code.upper()).first()
    if existing:
        raise HTTPException(status_code=400, detail="Course code already registered")
        
    fac = resolve_faculty(db, course_in.faculty_id, course_in.faculty) if (course_in.faculty_id or course_in.faculty) else None
    prog = resolve_programme(
        db,
        programme_id=course_in.programme_id,
        programme_name=course_in.department,
        faculty_id=fac.faculty_id if fac else None,
    )
    course = Course(
        course_code=course_in.course_code.upper(),
        course_name=course_in.course_name,
        credit_hours=course_in.credit_hours,
        programme_id=prog.programme_id,
        course_level=course_in.course_level,
        is_active=course_in.is_active
    )
    db.add(course)
    db.commit()
    db.refresh(course)
    return course

@router.delete("/courses/{course_id}")
def delete_course(course_id: int, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    course = db.query(Course).filter_by(course_id=course_id).first()
    if not course:
        raise HTTPException(status_code=404, detail="Course not found")
    # Verify course enrollments
    enroll_count = db.query(CourseEnrollment).filter_by(course_id=course_id).count()
    if enroll_count > 0:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot delete course: {enroll_count} active enrollment(s) exist"
        )
    db.delete(course)
    db.commit()
    return {"detail": "Course deleted successfully"}

@router.put("/courses/{course_id}", response_model=schemas.CourseResponse)
def update_course(course_id: int, course_in: schemas.CourseUpdate, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    course = db.query(Course).filter_by(course_id=course_id).first()
    if not course:
        raise HTTPException(status_code=404, detail="Course not found")
        
    course_data = course_in.model_dump(exclude_unset=True)
    
    faculty_name = course_data.pop("faculty", None)
    dept_name = course_data.pop("department", None)
    faculty_id = course_data.pop("faculty_id", None)
    programme_id = course_data.pop("programme_id", None)
    
    if faculty_id is not None or faculty_name is not None or programme_id is not None or dept_name is not None:
        current_fac_name = course.faculty
        current_dept_name = course.department
        
        fac_name = faculty_name if faculty_name is not None else current_fac_name
        dep_name = dept_name if dept_name is not None else current_dept_name
        
        if programme_id is not None and faculty_id is None and faculty_name is None:
            prog = resolve_programme(db, programme_id=programme_id)
        else:
            fac = resolve_faculty(db, faculty_id, fac_name)
            prog = resolve_programme(db, programme_id, dep_name, fac.faculty_id)
        course.programme_id = prog.programme_id
        
    for field, val in course_data.items():
        setattr(course, field, val)
        
    db.commit()
    db.refresh(course)
    return course

# ==========================================
# COURSE ENROLLMENTS CRUD (SYSTEM_ADMIN or SUPER_ADMIN)
# ==========================================
@router.get("/enrollments", response_model=List[schemas.CourseEnrollmentResponse])
def list_enrollments(db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    return db.query(CourseEnrollment).all()

@router.post("/enrollments", response_model=schemas.CourseEnrollmentResponse)
def enroll_student(enroll_in: schemas.CourseEnrollmentCreate, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    # Verify student exists
    student = db.query(Student).filter_by(student_id=enroll_in.student_id).first()
    if not student:
        raise HTTPException(status_code=400, detail="Student does not exist")
        
    # Verify course exists
    course = db.query(Course).filter_by(course_id=enroll_in.course_id).first()
    if not course or not course.is_active:
        raise HTTPException(status_code=400, detail="Course does not exist or is inactive")
        
    # Check unique constraint
    existing = db.query(CourseEnrollment).filter_by(
        student_id=enroll_in.student_id,
        course_id=enroll_in.course_id,
        semester=enroll_in.semester
    ).first()
    if existing:
        raise HTTPException(
            status_code=400, 
            detail="Student is already enrolled in this course for the specified semester"
        )
        
    enrollment = CourseEnrollment(
        student_id=enroll_in.student_id,
        course_id=enroll_in.course_id,
        semester=enroll_in.semester,
        academic_year=enroll_in.academic_year,
        status=enroll_in.status
    )
    db.add(enrollment)
    db.commit()
    db.refresh(enrollment)
    if push_sync_to_all_edges:
        background_tasks.add_task(push_sync_to_all_edges)
    return enrollment

@router.delete("/enrollments/{enrollment_id}")
def delete_enrollment(enrollment_id: int, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    enrollment = db.query(CourseEnrollment).filter_by(enrollment_id=enrollment_id).first()
    if not enrollment:
        raise HTTPException(status_code=404, detail="Enrollment not found")
    db.delete(enrollment)
    db.commit()
    if push_sync_to_all_edges:
        background_tasks.add_task(push_sync_to_all_edges)
    return {"detail": "Enrollment deleted successfully"}

@router.put("/enrollments/{enrollment_id}", response_model=schemas.CourseEnrollmentResponse)
def update_enrollment(enrollment_id: int, enroll_in: schemas.CourseEnrollmentUpdate, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    enrollment = db.query(CourseEnrollment).filter_by(enrollment_id=enrollment_id).first()
    if not enrollment:
        raise HTTPException(status_code=404, detail="Enrollment not found")
        
    if enroll_in.student_id is not None:
        student = db.query(Student).filter_by(student_id=enroll_in.student_id).first()
        if not student:
            raise HTTPException(status_code=400, detail="Student does not exist")
            
    if enroll_in.course_id is not None:
        course = db.query(Course).filter_by(course_id=enroll_in.course_id).first()
        if not course or not course.is_active:
            raise HTTPException(status_code=400, detail="Course does not exist or is inactive")
            
    student_id = enroll_in.student_id if enroll_in.student_id is not None else enrollment.student_id
    course_id = enroll_in.course_id if enroll_in.course_id is not None else enrollment.course_id
    semester = enroll_in.semester if enroll_in.semester is not None else enrollment.semester
    
    if student_id != enrollment.student_id or course_id != enrollment.course_id or semester != enrollment.semester:
        existing = db.query(CourseEnrollment).filter_by(
            student_id=student_id,
            course_id=course_id,
            semester=semester
        ).first()
        if existing and existing.enrollment_id != enrollment_id:
            raise HTTPException(
                status_code=400,
                detail="Student is already enrolled in this course for the specified semester"
            )
            
    for field, val in enroll_in.model_dump(exclude_unset=True).items():
        setattr(enrollment, field, val)
        
    db.commit()
    db.refresh(enrollment)
    if push_sync_to_all_edges:
        background_tasks.add_task(push_sync_to_all_edges)
    return enrollment

# ==========================================
# TIMETABLES CRUD (SYSTEM_ADMIN or SUPER_ADMIN)
# ==========================================
@router.get("/timetables", response_model=List[schemas.TimetableResponse])
def list_timetables(db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    return db.query(Timetable).all()

@router.post("/timetables", response_model=schemas.TimetableResponse)
def create_timetable(time_in: schemas.TimetableCreate, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    # 1. Verify foreign keys
    course = db.query(Course).filter_by(course_id=time_in.course_id).first()
    if not course:
        raise HTTPException(status_code=400, detail="Course not found")
    lecturer = db.query(Lecturer).filter_by(lecturer_id=time_in.lecturer_id).first()
    if not lecturer:
        raise HTTPException(status_code=400, detail="Lecturer not found")
    node = db.query(Node).filter_by(node_id=time_in.node_id).first()
    if not node:
        raise HTTPException(status_code=400, detail="Location Node not found")
        
    # 2. Check overlap safety check
    # Check if this classroom (node_id) is booked at an overlapping time on the same day in the same semester.
    # Overlap formula: start1 < end2 AND end1 > start2
    overlapping = db.query(Timetable).filter(
        Timetable.node_id == time_in.node_id,
        Timetable.day_of_week == time_in.day_of_week,
        Timetable.semester == time_in.semester,
        Timetable.start_time < time_in.end_time,
        Timetable.end_time > time_in.start_time
    ).first()
    
    if overlapping:
        raise HTTPException(
            status_code=400, 
            detail=f"Double-booking detected: Room is already occupied by Course {overlapping.course_code or overlapping.course_id} on {time_in.day_of_week} between {overlapping.start_time} and {overlapping.end_time}"
        )
        
    timetable = Timetable(
        course_id=time_in.course_id,
        lecturer_id=time_in.lecturer_id,
        day_of_week=time_in.day_of_week,
        start_time=time_in.start_time,
        end_time=time_in.end_time,
        node_id=time_in.node_id,
        semester=time_in.semester,
        academic_year=time_in.academic_year
    )
    db.add(timetable)
    db.commit()
    db.refresh(timetable)
    return timetable

@router.delete("/timetables/{timetable_id}")
def delete_timetable(timetable_id: int, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    timetable = db.query(Timetable).filter_by(timetable_id=timetable_id).first()
    if not timetable:
        raise HTTPException(status_code=404, detail="Timetable slot not found")
    db.delete(timetable)
    db.commit()
    return {"detail": "Timetable slot deleted successfully"}

@router.put("/timetables/{timetable_id}", response_model=schemas.TimetableResponse)
def update_timetable(timetable_id: int, time_in: schemas.TimetableUpdate, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    timetable = db.query(Timetable).filter_by(timetable_id=timetable_id).first()
    if not timetable:
        raise HTTPException(status_code=404, detail="Timetable slot not found")
        
    if time_in.course_id is not None:
        course = db.query(Course).filter_by(course_id=time_in.course_id).first()
        if not course:
            raise HTTPException(status_code=400, detail="Course not found")
            
    if time_in.lecturer_id is not None:
        lecturer = db.query(Lecturer).filter_by(lecturer_id=time_in.lecturer_id).first()
        if not lecturer:
            raise HTTPException(status_code=400, detail="Lecturer not found")
            
    if time_in.node_id is not None:
        node = db.query(Node).filter_by(node_id=time_in.node_id).first()
        if not node:
            raise HTTPException(status_code=400, detail="Location Node not found")
            
    node_id = time_in.node_id if time_in.node_id is not None else timetable.node_id
    day_of_week = time_in.day_of_week if time_in.day_of_week is not None else timetable.day_of_week
    semester = time_in.semester if time_in.semester is not None else timetable.semester
    start_time = time_in.start_time if time_in.start_time is not None else timetable.start_time
    end_time = time_in.end_time if time_in.end_time is not None else timetable.end_time
    
    overlapping = db.query(Timetable).filter(
        Timetable.timetable_id != timetable_id,
        Timetable.node_id == node_id,
        Timetable.day_of_week == day_of_week,
        Timetable.semester == semester,
        Timetable.start_time < end_time,
        Timetable.end_time > start_time
    ).first()
    
    if overlapping:
        raise HTTPException(
            status_code=400,
            detail=f"Double-booking detected: Room is already occupied by Course {overlapping.course_code or overlapping.course_id} on {day_of_week} between {overlapping.start_time} and {overlapping.end_time}"
        )
        
    for field, val in time_in.model_dump(exclude_unset=True).items():
        setattr(timetable, field, val)
        
    db.commit()
    db.refresh(timetable)
    return timetable

# ==========================================
# APPOINTMENTS CRUD (SYSTEM_ADMIN or SUPER_ADMIN)
# ==========================================
@router.get("/appointments", response_model=List[schemas.AppointmentResponse])
def list_appointments(
    status_filter: Optional[str] = Query(None, alias="status"),
    q: Optional[str] = Query(None, max_length=120),
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    from app.services import appointment_service
    return appointment_service.list_appointments(db, status_filter=status_filter, q=q)

@router.post("/appointments", response_model=schemas.AppointmentResponse)
def create_appointment(appt_in: schemas.AppointmentCreate, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    from app.services import appointment_service
    return appointment_service.create_appointment(db, appt_in)

@router.put("/appointments/{appointment_id}", response_model=schemas.AppointmentResponse)
def update_appointment(appointment_id: int, appt_in: schemas.AppointmentUpdate, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    from app.services import appointment_service
    return appointment_service.update_appointment(db, appointment_id, appt_in)

@router.delete("/appointments/{appointment_id}")
def delete_appointment(appointment_id: int, db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    from app.services import appointment_service
    return appointment_service.delete_appointment(db, appointment_id)

# ==========================================
# NOTIFICATIONS CRUD
# ==========================================
@router.get("/notifications", response_model=List[schemas.NotificationResponse])
def list_notifications(db: Session = Depends(get_db), current_admin=Depends(verify_system_admin)):
    return db.query(Notification).all()


@router.get("/enrollments/paginated")
def list_enrollments_paginated(
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    q: str = Query("", max_length=120),
    status_filter: str = Query("ALL", alias="status"),
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    query = db.query(CourseEnrollment).options(joinedload(CourseEnrollment.course))
    term = (q or "").strip()
    if term:
        pat = f"%{term}%"
        query = query.outerjoin(CourseEnrollment.course).filter(
            or_(
                CourseEnrollment.student_id.ilike(pat),
                CourseEnrollment.academic_year.ilike(pat),
                Course.course_code.ilike(pat),
                Course.course_name.ilike(pat),
            )
        )
    if status_filter and status_filter.upper() != "ALL":
        query = query.filter(CourseEnrollment.status == status_filter.upper())
    total = query.count()
    total_pages = max(1, (total + page_size - 1) // page_size)
    safe_page = min(page, total_pages)
    rows = query.order_by(CourseEnrollment.enrolled_at.desc()).offset((safe_page - 1) * page_size).limit(page_size).all()
    return {
        "items": [
            {
                "enrollment_id": r.enrollment_id,
                "student_id": r.student_id,
                "course_id": r.course_id,
                "course_code": r.course.course_code if r.course else None,
                "course_name": r.course.course_name if r.course else None,
                "semester": r.semester,
                "academic_year": r.academic_year,
                "status": r.status,
                "enrolled_at": r.enrolled_at.isoformat() if r.enrolled_at else None,
            }
            for r in rows
        ],
        "total": total,
        "page": safe_page,
        "page_size": page_size,
        "total_pages": total_pages,
    }


@router.get("/notifications/paginated")
def list_notifications_paginated(
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    q: str = Query("", max_length=120),
    status_filter: str = Query("ALL", alias="status"),
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    query = db.query(Notification)
    term = (q or "").strip()
    if term:
        pat = f"%{term}%"
        query = query.filter(or_(Notification.title.ilike(pat), Notification.body.ilike(pat)))
    if status_filter and status_filter.upper() != "ALL":
        query = query.filter(Notification.status == status_filter.upper())
    total = query.count()
    total_pages = max(1, (total + page_size - 1) // page_size)
    safe_page = min(page, total_pages)
    rows = query.order_by(Notification.created_at.desc()).offset((safe_page - 1) * page_size).limit(page_size).all()
    return {
        "items": [schemas.NotificationResponse.model_validate(r).model_dump() for r in rows],
        "total": total,
        "page": safe_page,
        "page_size": page_size,
        "total_pages": total_pages,
    }


@router.post("/notifications/{notification_id}/retry", response_model=schemas.NotificationResponse)
def retry_notification(
    notification_id: int,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    notif = db.query(Notification).filter_by(notification_id=notification_id).first()
    if not notif:
        raise HTTPException(status_code=404, detail="Notification not found")
    if notif.status == "SENT":
        raise HTTPException(status_code=400, detail="Notification has already been sent")

    recipient = db.query(User).filter(User.user_id == notif.recipient_user_id).first()
    payload = build_notification(
        recipient_user_id=notif.recipient_user_id,
        recipient_email=(recipient.email if recipient else None),
        title=notif.title,
        body=notif.body,
        appointment_id=notif.appointment_id,
        event_type=notif.event_type or "APPOINTMENT_REMINDER",
    )
    broker = Broker()
    if broker.publish(payload.as_dict()):
        notif.status = "QUEUED"
        notif.delivery_error = None
    else:
        notif.status = "RETRYING"
        notif.delivery_error = "Broker unavailable"
    notif.attempt_count = (notif.attempt_count or 0) + 1
    db.commit()
    db.refresh(notif)
    return notif


@router.delete("/notifications/{notification_id}")
def delete_notification(
    notification_id: int,
    db: Session = Depends(get_db),
    current_admin=Depends(verify_system_admin),
):
    notif = db.query(Notification).filter_by(notification_id=notification_id).first()
    if not notif:
        raise HTTPException(status_code=404, detail="Notification not found")
    db.delete(notif)
    db.commit()
    return {"detail": "Notification deleted successfully"}
