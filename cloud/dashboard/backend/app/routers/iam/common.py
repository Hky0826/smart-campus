"""Shared imports, helpers, and constants for the IAM router package."""

from fastapi import APIRouter, Depends, HTTPException, Query, status, UploadFile, File, Form, BackgroundTasks
from fastapi.responses import FileResponse
from sqlalchemy import func, or_, exists
from sqlalchemy.orm import Session, selectinload, joinedload
from typing import List, Optional
import bcrypt
import csv
import io
import os
import datetime
import json
import re
import secrets
import cv2
import numpy as np

from app.core.database import get_db
from app.core.security import verify_system_admin, verify_super_admin, verify_content_admin, get_password_hash, validate_strong_password
from app.core.config import settings
from app.core.private_storage import private_path, safe_existing_path
from app.core.audit import record_audit
from app.facial_recognition.alignment import extract_aligned_face
from app.models.models import (
    Role, User, Student, Lecturer, Staff, Visitor, Admin, Node, Department, Faculty, Programme,
    UserImage, UserFaceEmbedding, AuthenticationLog, JWTSession, CourseEnrollment, Course, Appointment,
    Device, DeviceRBAC, NodeRBAC, Building, Floorplan,
    AccessGroup, AccessGroupRole, AccessGroupUser, NodeAccessGroup, DeviceAccessGroup,
    NodeUserAccess, DeviceUserAccess, SYSTEM_ROLE_NAMES,
)
from app.schemas import schemas
from app.services.rbac_resolver import (
    _load_group_memberships,
    _load_group_memberships_detailed,
    build_rule_summaries,
    evaluate_membership_rules,
    explain_user_access_for_target,
    invalidate_rbac_cache,
    parse_membership_rules,
    resolve_all_device_policies,
    resolve_all_node_policies,
)
from app.services.biometric_consent import get_latest_consent, serialize_consent_status
from app.services.live_face_enrollment import (
    ALL_VALID_LIVE_POSES,
    clear_live_session,
    live_enrollment_progress,
    prepare_crops_for_commit,
    process_live_frame,
    start_live_session,
)

from app.services.edge_sync import (
    is_edge_sync_available,
    push_sync_to_all_edges,
)

def slugify(text: str) -> str:
    text = text.upper().strip()
    text = re.sub(r'[^A-Z0-9\s-]', '', text)
    text = re.sub(r'[\s-]+', '-', text)
    return text[:50]

def get_or_create_faculty(db: Session, faculty_name: str, default_staff_id: str = "STF-00001") -> Faculty:
    fid = f"FAC-{slugify(faculty_name)}"
    faculty = db.query(Faculty).filter((Faculty.faculty_id == fid) | (Faculty.faculty_name == faculty_name) | (Faculty.faculty_id == faculty_name)).first()
    if not faculty:
        faculty = Faculty(
            faculty_id=fid,
            faculty_name=faculty_name,
            dean_id=default_staff_id
        )
        db.add(faculty)
        db.flush()
    return faculty

def get_or_create_department(db: Session, dept_name: str, default_staff_id: str = "STF-00001") -> Department:
    did = f"DEP-{slugify(dept_name)}"
    dept = db.query(Department).filter((Department.department_id == did) | (Department.department_name == dept_name) | (Department.department_id == dept_name)).first()
    if not dept:
        dept = Department(
            department_id=did,
            department_name=dept_name,
            manager_id=default_staff_id
        )
        db.add(dept)
        db.flush()
    return dept

def get_or_create_programme(db: Session, prog_name: str, faculty_id: str, default_staff_id: str = "STF-00001") -> Programme:
    pid = f"PRG-{slugify(prog_name)}"
    prog = db.query(Programme).filter((Programme.programme_id == pid) | (Programme.programme_name == prog_name) | (Programme.programme_id == prog_name)).first()
    if not prog:
        prog = Programme(
            programme_id=pid,
            programme_name=prog_name,
            faculty_id=faculty_id,
            hop_id=default_staff_id
        )
        db.add(prog)
        db.flush()
    return prog

def resolve_faculty(db: Session, faculty_id: str | None = None, faculty_name: str | None = None) -> Faculty:
    if faculty_id:
        faculty = db.query(Faculty).filter_by(faculty_id=faculty_id).first()
        if not faculty:
            raise HTTPException(status_code=400, detail=f"Faculty ID {faculty_id} does not exist")
        return faculty
    if faculty_name:
        return get_or_create_faculty(db, faculty_name)
    raise HTTPException(status_code=400, detail="Faculty is required")

def resolve_department(db: Session, department_id: str | None = None, department_name: str | None = None) -> Department:
    if department_id:
        dept = db.query(Department).filter_by(department_id=department_id).first()
        if not dept:
            raise HTTPException(status_code=400, detail=f"Department ID {department_id} does not exist")
        return dept
    if department_name:
        return get_or_create_department(db, department_name)
    raise HTTPException(status_code=400, detail="Department is required")

def resolve_programme(
    db: Session,
    programme_id: str | None = None,
    programme_name: str | None = None,
    faculty_id: str | None = None,
) -> Programme:
    if programme_id:
        prog = db.query(Programme).filter_by(programme_id=programme_id).first()
        if not prog:
            raise HTTPException(status_code=400, detail=f"Programme ID {programme_id} does not exist")
        if faculty_id and prog.faculty_id != faculty_id:
            raise HTTPException(status_code=400, detail="Programme does not belong to the selected faculty")
        return prog
    if programme_name and faculty_id:
        return get_or_create_programme(db, programme_name, faculty_id)
    raise HTTPException(status_code=400, detail="Programme is required")

def generate_unique_id(db: Session, model, prefix: str, field_name: str) -> str:
    existing_ids = db.query(getattr(model, field_name)).all()
    max_num = 0
    for (val,) in existing_ids:
        if val and val.startswith(prefix):
            suffix = val[len(prefix):]
            if suffix.isdigit():
                try:
                    num = int(suffix)
                    if num > max_num:
                        max_num = num
                except ValueError:
                    pass
    next_num = max_num + 1
    return f"{prefix}{next_num:06d}"

def generate_global_student_id(db: Session, intake: int) -> str:
    intake = normalize_intake(intake)
    existing_ids = db.query(Student.student_id).all()
    max_suffix = 0
    for (val,) in existing_ids:
        if val:
            parts = val.split("-")
            if len(parts) >= 3:
                suffix = parts[-1]
                if suffix.isdigit():
                    try:
                        num = int(suffix)
                        if num > max_suffix:
                            max_suffix = num
                    except ValueError:
                        pass
    next_suffix = max_suffix + 1
    return f"QIU-{intake}-{next_suffix:06d}"

def normalize_intake(intake) -> int:
    intake_text = str(intake).strip()
    if not re.fullmatch(r"\d{6}", intake_text):
        raise HTTPException(status_code=400, detail="Intake must be exactly 6 digits, for example 202407")
    return int(intake_text)

def generate_unique_email(db: Session, given_name: str, family_name: str) -> str:
    clean_given = "".join(c for c in given_name.lower() if c.isalnum())
    clean_family = "".join(c for c in family_name.lower() if c.isalnum())
    base_email = f"{clean_given}.{clean_family}@qiu.edu.my"
    candidate = base_email
    counter = 1
    while db.query(User).filter_by(email=candidate).first() is not None:
        candidate = f"{clean_given}.{clean_family}{counter}@qiu.edu.my"
        counter += 1
    return candidate

def check_and_delete_user_if_orphaned(db: Session, user):
    has_student = db.query(Student).filter_by(user_id=user.user_id).first() is not None
    has_lecturer = db.query(Lecturer).filter_by(user_id=user.user_id).first() is not None
    has_staff = db.query(Staff).filter_by(user_id=user.user_id).first() is not None
    has_visitor = db.query(Visitor).filter_by(user_id=user.user_id).first() is not None
    has_admin = db.query(Admin).filter_by(user_id=user.user_id).first() is not None
    if not (has_student or has_lecturer or has_staff or has_visitor or has_admin):
        db.delete(user)

def apply_user_update(db: Session, user: User, user_data: dict):
    role_ids = None
    if user_data.get("role_ids") is not None:
        role_ids = user_data["role_ids"]
    elif user_data.get("role_id") is not None:
        role_ids = [user_data["role_id"]]

    if role_ids is not None:
        roles = db.query(Role).filter(Role.role_id.in_(role_ids)).all()
        if len(roles) != len(set(role_ids)):
            raise HTTPException(status_code=400, detail="One or more selected roles do not exist")
        user.roles = roles

    for field, val in user_data.items():
        if field in ["role_id", "role_ids"]:
            continue
        setattr(user, field, val)
    user.updated_at = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)

# Edge push helper is imported via app.services.edge_sync above.
_push_sync_to_all_edges = push_sync_to_all_edges
_PUSH_SYNC_AVAILABLE = is_edge_sync_available()

yunet_detector_instance = None


def _read_bounded(stream, limit: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while total <= limit:
        chunk = stream.read(min(1024 * 1024, limit - total + 1))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
        if total > limit:
            raise HTTPException(status_code=413, detail="Uploaded file exceeds the allowed size")
    if not chunks:
        raise HTTPException(status_code=400, detail="Uploaded file is empty")
    return b"".join(chunks)

def get_yunet_detector():
    global yunet_detector_instance
    if yunet_detector_instance is None:
        router_dir = os.path.dirname(os.path.abspath(__file__))
        app_dir = os.path.dirname(router_dir)
        model_path = os.path.join(app_dir, "facial_recognition", "models", "face_detection_yunet_2023mar_int8bq.onnx")
        from app.facial_recognition.detector import YuNetDetector
        yunet_detector_instance = YuNetDetector(model_path)
    return yunet_detector_instance

def get_scrfd_detector():
    """Backwards-compatible alias for face detector."""
    return get_yunet_detector()

def _replace_user_enrollment(
    db: Session,
    user: User,
    crops: dict[str, np.ndarray],
    merge_existing: bool = False,
) -> None:
    """Stage model outputs before replacing enrollment, optionally preserving other poses."""
    from app.models.models import UserImage, UserFaceEmbedding
    from app.services.multi_model_embeddings import MultiModelEmbeddingService, SFACE, ARCFACE, EnrollmentEmbeddingError

    service = MultiModelEmbeddingService()
    enrollment_crops = dict(crops)
    if merge_existing:
        existing_images = db.query(UserImage).filter_by(user_id=user.user_id).all()
        for image_record in existing_images:
            if image_record.template_name in crops:
                continue
            image_path = service._file_path(image_record.image_path)
            if not os.path.isfile(str(image_path)):
                continue
            existing_crop = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
            if existing_crop is not None and existing_crop.size > 0:
                enrollment_crops[image_record.template_name] = existing_crop
        enrollment_crops.update(crops)

    try:
        staged = service.generate_images(enrollment_crops, (SFACE, ARCFACE))
    except EnrollmentEmbeddingError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=f"Enrollment failed: {exc}") from exc

    user_upload_dir = private_path("faces", str(user.user_id))
    user_upload_dir.mkdir(parents=True, exist_ok=True)
    object_keys = {pose: f"{user.user_id}/{pose}-{secrets.token_hex(12)}.jpg" for pose in enrollment_crops}
    paths = {pose: str(private_path("faces", object_key)) for pose, object_key in object_keys.items()}
    backups = {}
    for path in paths.values():
        if os.path.isfile(path):
            with open(path, "rb") as file:
                backups[path] = file.read()

    try:
        for pose, crop in enrollment_crops.items():
            success, encoded_img = cv2.imencode(".jpg", crop)
            if not success or encoded_img is None:
                raise HTTPException(status_code=400, detail=f"Enrollment failed: {pose}: could not encode image")
            temp_path = f"{paths[pose]}.tmp"
            with open(temp_path, "wb") as file:
                file.write(encoded_img.tobytes())
            os.replace(temp_path, paths[pose])
        db.query(UserImage).filter_by(user_id=user.user_id).delete()
        db.query(UserFaceEmbedding).filter_by(user_id=user.user_id).delete()
        for pose in enrollment_crops:
            db.add(UserImage(
                user_id=user.user_id,
                template_name=pose,
                image_path=object_keys[pose],
            ))
        for (pose, model_name), embedding in staged.items():
            db.add(UserFaceEmbedding(
                user_id=user.user_id,
                template_name=pose,
                model_name=model_name,
                embedding=embedding,
            ))
        user.updated_at = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        db.commit()
        db.refresh(user)
    except Exception:
        db.rollback()
        for path in paths.values():
            if path in backups:
                with open(path, "wb") as file:
                    file.write(backups[path])
            elif os.path.exists(path):
                os.unlink(path)
            tmp_path = f"{path}.tmp"
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        raise


def _schedule_edge_sync(background_tasks: Optional[BackgroundTasks]) -> None:
    invalidate_rbac_cache()
    fn = push_sync_to_all_edges or _push_sync_to_all_edges
    if background_tasks is not None and fn is not None:
        background_tasks.add_task(fn)


def _touch_user(user: Optional[User]) -> None:
    if user is not None:
        user.updated_at = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)



__all__ = [name for name in list(globals()) if not name.startswith("__")]
