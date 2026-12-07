from pydantic import BaseModel, ConfigDict, Field, EmailStr
from typing import Optional, List, Any, Literal
import datetime
from enum import Enum

# ==========================================
# Common Config
# ==========================================
class BaseSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

# ==========================================
# Enums
# ==========================================
class EnrollmentStatusEnum(str, Enum):
    ACTIVE = "ACTIVE"
    INACTIVE = "INACTIVE"
    GRADUATED = "GRADUATED"
    SUSPENDED = "SUSPENDED"

class StaffTypeEnum(str, Enum):
    ADMINISTRATIVE = "ADMINISTRATIVE"
    TECHNICAL = "TECHNICAL"
    SECURITY = "SECURITY"
    FACILITIES = "FACILITIES"
    OTHER = "OTHER"

class StudyLevelEnum(str, Enum):
    FOUNDATION = "FOUNDATION"
    DIPLOMA = "DIPLOMA"
    DEGREE = "DEGREE"
    MASTER = "MASTER"
    PHD = "PHD"
    OTHER = "OTHER"

class AdminTypeEnum(str, Enum):
    SUPER_ADMIN = "SUPER_ADMIN"
    SYSTEM_ADMIN = "SYSTEM_ADMIN"
    CONTENT_ADMIN = "CONTENT_ADMIN"

class AccessLevelEnum(str, Enum):
    PUBLIC = "PUBLIC"
    STUDENT = "STUDENT"
    LECTURER = "LECTURER"
    ADMIN = "ADMIN"

class DocumentCategoryEnum(str, Enum):
    ACADEMIC = "ACADEMIC"
    ADMISSIONS = "ADMISSIONS"
    FEES_SCHOLARSHIPS = "FEES_SCHOLARSHIPS"
    FACILITIES = "FACILITIES"
    POLICIES = "POLICIES"
    STUDENT_LIFE = "STUDENT_LIFE"
    RESEARCH = "RESEARCH"
    INTERNATIONAL = "INTERNATIONAL"
    GENERAL = "GENERAL"

class TargetAudienceEnum(str, Enum):
    UNDERGRADUATE = "UNDERGRADUATE"
    POSTGRADUATE = "POSTGRADUATE"
    INTERNATIONAL = "INTERNATIONAL"
    STAFF = "STAFF"
    STUDENT = "STUDENT"
    ALL = "ALL"

class ChunkTypeEnum(str, Enum):
    SUMMARY = "SUMMARY"
    DETAIL = "DETAIL"
    TABLE = "TABLE"
    FAQ = "FAQ"
    PARENT = "PARENT"

class DeviceTypeEnum(str, Enum):
    KIOSK = "KIOSK"
    ENTRY_GATE = "ENTRY_GATE"
    CLASSROOM = "CLASSROOM"
    OFFICE = "OFFICE"
    SURVEILLANCE_CAM = "SURVEILLANCE_CAM"
    SURVEILLANCE_HUB = "SURVEILLANCE_HUB"
    OTHER = "OTHER"

class CourseLevelEnum(str, Enum):
    UNDERGRADUATE = "UNDERGRADUATE"
    POSTGRADUATE = "POSTGRADUATE"

class EnrollmentStatusAcademicEnum(str, Enum):
    ENROLLED = "ENROLLED"
    WITHDRAWN = "WITHDRAWN"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"

class DayOfWeekEnum(str, Enum):
    MONDAY = "MONDAY"
    TUESDAY = "TUESDAY"
    WEDNESDAY = "WEDNESDAY"
    THURSDAY = "THURSDAY"
    FRIDAY = "FRIDAY"
    SATURDAY = "SATURDAY"
    SUNDAY = "SUNDAY"

class AppointmentStatusEnum(str, Enum):
    PENDING = "PENDING"
    CONFIRMED = "CONFIRMED"
    CANCELLED = "CANCELLED"
    COMPLETED = "COMPLETED"

class AuthStatusEnum(str, Enum):
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"

class ClearanceStatusEnum(str, Enum):
    ALLOW = "ALLOW"
    DENY = "DENY"

# ==========================================
# Auth Schemas
# ==========================================
class LoginRequest(BaseModel):
    email: str
    password: str

class Token(BaseSchema):
    access_token: Optional[str] = None
    token_type: str
    admin_type: str
    email: str
    full_name: str
    admin_id: str
    must_change_password: bool = False

# ==========================================
# Structural Reference Schemas
# ==========================================
class BuildingBase(BaseSchema):
    building_name: str

class BuildingCreate(BuildingBase):
    pass

class BuildingResponse(BuildingBase):
    building_id: int

class FloorplanBase(BaseSchema):
    building_id: int
    floor_level: int
    image_path: Optional[str] = None
    scale_ratio: Optional[float] = None

class FloorplanCreate(FloorplanBase):
    pass

class FloorplanResponse(FloorplanBase):
    floorplan_id: int

class NodeBase(BaseSchema):
    floorplan_id: int
    coord_x: float
    coord_y: float
    room_label: Optional[str] = None
    is_accessible: ClearanceStatusEnum = ClearanceStatusEnum.ALLOW
    node_type: str

class NodeCreate(NodeBase):
    pass

class NodeResponse(NodeBase):
    node_id: int

class EdgeBase(BaseSchema):
    source_node_id: int
    destination_node_id: int
    weight_distance: float
    is_accessible: ClearanceStatusEnum = ClearanceStatusEnum.ALLOW
    is_bidirectional: bool = True
    custom_path: Optional[str] = None

class EdgeCreate(EdgeBase):
    pass

class EdgeResponse(EdgeBase):
    edge_id: int

# ==========================================
# Category 1: IAM Schemas
# ==========================================
class RoleBase(BaseSchema):
    role_name: str
    description: Optional[str] = None

class RoleCreate(RoleBase):
    pass

class RoleResponse(RoleBase):
    role_id: int
    is_system: bool = False
    created_at: datetime.datetime

class UserImageResponse(BaseSchema):
    image_id: int
    user_id: int
    template_name: str
    image_path: str
    created_at: datetime.datetime

class UserFaceEmbeddingResponse(BaseSchema):
    embedding_id: int
    user_id: int
    template_name: str
    model_name: str
    created_at: datetime.datetime

class UserBase(BaseSchema):
    given_name: str
    family_name: str
    email: EmailStr
    is_active: bool = True
    last_known_location: Optional[int] = None

class UserCreate(UserBase):
    role_ids: Optional[List[int]] = None
    role_id: Optional[int] = None

class UserUpdate(BaseSchema):
    given_name: Optional[str] = None
    family_name: Optional[str] = None
    email: Optional[EmailStr] = None
    role_ids: Optional[List[int]] = None
    role_id: Optional[int] = None
    is_active: Optional[bool] = None
    last_known_location: Optional[int] = None

class StudentBase(BaseSchema):
    student_id: Optional[str] = None
    program: Optional[str] = None
    faculty: Optional[str] = None
    programme_id: Optional[str] = None
    faculty_id: Optional[str] = None
    study_level: Optional[str] = None
    intake: int
    enrollment_status: EnrollmentStatusEnum = EnrollmentStatusEnum.ACTIVE
    enrolled_since: datetime.date

class LecturerBase(BaseSchema):
    lecturer_id: Optional[str] = None
    department: Optional[str] = None
    faculty: Optional[str] = None
    department_id: Optional[str] = None
    faculty_id: Optional[str] = None
    position: str
    is_head_of_department: bool = False
    office_node_id: Optional[int] = None

class StaffBase(BaseSchema):
    staff_id: Optional[str] = None
    department: Optional[str] = None
    department_id: Optional[str] = None
    position: str
    staff_type: StaffTypeEnum = StaffTypeEnum.ADMINISTRATIVE
    office_node_id: Optional[int] = None

class VisitorBase(BaseSchema):
    visitor_id: Optional[str] = None
    id_number: str
    organization: Optional[str] = None
    visit_purpose: Optional[str] = None
    access_expiry: datetime.datetime
    access_start: Optional[datetime.datetime] = None
    registered_by: int

class AdminBase(BaseSchema):
    admin_id: Optional[str] = None
    admin_type: AdminTypeEnum
    department: Optional[str] = None
    department_id: Optional[str] = None
    office_node_id: Optional[int] = None
    staff_id: Optional[str] = None

class UserResponse(UserBase):
    user_id: int
    full_name: str
    enrolled_at: datetime.datetime
    last_seen: Optional[datetime.datetime] = None
    roles: List[RoleResponse] = []
    imagepath: Optional[str] = None
    face_enrolled: bool = False
    face_vector: Optional[str] = None
    
    student: Optional[StudentBase] = None
    lecturer: Optional[LecturerBase] = None
    staff: Optional[StaffBase] = None
    visitor: Optional[VisitorBase] = None
    admin: Optional[AdminBase] = None

    office_node_id: Optional[int] = None
    staff_id: Optional[str] = None

class StudentCreate(StudentBase):
    user: Optional[UserCreate] = None
    user_id: Optional[int] = None

class StudentUpdate(BaseSchema):
    student_id: Optional[str] = None
    program: Optional[str] = None
    faculty: Optional[str] = None
    programme_id: Optional[str] = None
    faculty_id: Optional[str] = None
    intake: Optional[int] = None
    enrolled_since: Optional[datetime.date] = None
    enrollment_status: Optional[EnrollmentStatusEnum] = None
    user: Optional[UserUpdate] = None

class StudentResponse(StudentBase):
    user_id: int
    user: UserResponse

class LecturerCreate(LecturerBase):
    user: Optional[UserCreate] = None
    user_id: Optional[int] = None

class LecturerUpdate(BaseSchema):
    lecturer_id: Optional[str] = None
    department: Optional[str] = None
    faculty: Optional[str] = None
    department_id: Optional[str] = None
    faculty_id: Optional[str] = None
    position: Optional[str] = None
    is_head_of_department: Optional[bool] = None
    office_node_id: Optional[int] = None
    user: Optional[UserUpdate] = None

class LecturerResponse(LecturerBase):
    user_id: int
    user: UserResponse

class StaffCreate(StaffBase):
    user: Optional[UserCreate] = None
    user_id: Optional[int] = None

class StaffUpdate(BaseSchema):
    staff_id: Optional[str] = None
    department: Optional[str] = None
    department_id: Optional[str] = None
    position: Optional[str] = None
    staff_type: Optional[StaffTypeEnum] = None
    office_node_id: Optional[int] = None
    user: Optional[UserUpdate] = None

class StaffResponse(StaffBase):
    user_id: int
    user: UserResponse

class VisitorCreate(VisitorBase):
    user: Optional[UserCreate] = None
    user_id: Optional[int] = None

class VisitorUpdate(BaseSchema):
    visitor_id: Optional[str] = None
    id_number: Optional[str] = None
    organization: Optional[str] = None
    visit_purpose: Optional[str] = None
    access_expiry: Optional[datetime.datetime] = None
    access_start: Optional[datetime.datetime] = None
    user: Optional[UserUpdate] = None

class VisitorResponse(VisitorBase):
    user_id: int
    user: UserResponse

class AdminCreate(AdminBase):
    user: Optional[UserCreate] = None
    user_id: Optional[int] = None
    password: str

class PasswordResetRequest(BaseModel):
    email: EmailStr

class PasswordResetConfirm(BaseModel):
    token: str
    password: str

class AdminUpdate(BaseSchema):
    admin_id: Optional[str] = None
    admin_type: Optional[AdminTypeEnum] = None
    department: Optional[str] = None
    department_id: Optional[str] = None
    office_node_id: Optional[int] = None
    password: Optional[str] = None
    user: Optional[UserUpdate] = None

class AdminResponse(AdminBase):
    user_id: int
    user: Optional[UserResponse] = None

# ==========================================
# Category 2: RAG Schemas
# ==========================================
class DocumentRoleEnum(str, Enum):
    VISITOR = "VISITOR"
    STUDENT = "STUDENT"
    LECTURER = "LECTURER"
    STAFF = "STAFF"
    ADMIN = "ADMIN"

class UploadedDocumentBase(BaseSchema):
    title: str
    filename: str
    file_path: str
    uploaded_by: int
    access_level: Optional[str] = "VISITOR"
    allowed_roles: List[str] = Field(default_factory=lambda: ["VISITOR"])
    category: DocumentCategoryEnum = DocumentCategoryEnum.GENERAL
    faculty_code: Optional[str] = None
    target_audience: TargetAudienceEnum = TargetAudienceEnum.ALL
    validity_year: Optional[int] = None
    is_active: bool = True

class UploadedDocumentCreate(UploadedDocumentBase):
    pass

class UploadedDocumentResponse(UploadedDocumentBase):
    document_id: int
    uploaded_at: datetime.datetime
    chunking_status: str


class DocumentChunkBase(BaseSchema):
    document_id: int
    chunk_index: int
    chunk_text: str
    char_count: Optional[int] = None
    access_level: Optional[str] = "VISITOR"
    allowed_roles: List[str] = Field(default_factory=lambda: ["VISITOR"])
    chunk_type: ChunkTypeEnum = ChunkTypeEnum.DETAIL
    parent_chunk_id: Optional[int] = None
    section_path: Optional[str] = None
    entity_tags: Optional[List[Any]] = None
    is_outdated: bool = False

class DocumentChunkResponse(DocumentChunkBase):
    chunk_id: int
    created_at: datetime.datetime

class EmbeddingVectorBase(BaseSchema):
    chunk_id: int
    embedding: str
    model_version: str

class EmbeddingVectorResponse(EmbeddingVectorBase):
    vector_id: int
    created_at: datetime.datetime

class ChatbotQueryBase(BaseSchema):
    session_id: Optional[int] = None
    user_id: Optional[int] = None
    query_text: str
    query_category: Optional[str] = None
    response_text: Optional[str] = None
    retrieved_chunks: Optional[List[int]] = None
    response_time_ms: Optional[int] = None
    is_navigational: bool = False
    user_name: Optional[str] = None
    user_email: Optional[str] = None
    user_role: Optional[str] = None

class ChatbotQueryResponse(ChatbotQueryBase):
    query_id: int
    timestamp: datetime.datetime

# ── Speech Adaptation & Supported Languages Schemas ───────────────────────
class SpeechLanguageBase(BaseSchema):
    language_code: str
    language_name: str
    is_default: bool = False
    is_active: bool = True

class SpeechLanguageCreate(SpeechLanguageBase):
    pass

class SpeechLanguageResponse(SpeechLanguageBase):
    created_at: Optional[datetime.datetime] = None

class SpeechAdaptationPhraseBase(BaseSchema):
    phrase: str
    language_category: str = "GENERAL"
    description: Optional[str] = None
    is_active: bool = True

class SpeechAdaptationPhraseCreate(SpeechAdaptationPhraseBase):
    pass

class SpeechAdaptationPhraseUpdate(BaseSchema):
    phrase: Optional[str] = None
    language_category: Optional[str] = None
    description: Optional[str] = None
    is_active: Optional[bool] = None

class SpeechAdaptationPhraseResponse(SpeechAdaptationPhraseBase):
    phrase_id: int
    created_at: Optional[datetime.datetime] = None
    updated_at: Optional[datetime.datetime] = None

# ==========================================
# Category 3: Infrastructure Schemas
# ==========================================
class DeviceBase(BaseSchema):
    device_id: str
    device_name: str
    node_id: int
    device_type: DeviceTypeEnum
    ip_address: Optional[str] = None
    is_active: bool = True
    allowed_role_ids: List[int] = Field(default_factory=list)

class DeviceCreate(BaseSchema):
    # The cloud assigns this identifier when a new device is provisioned.
    # Keeping it optional prevents administrators from choosing colliding or
    # misleading hardware identifiers in the dashboard.
    device_id: Optional[str] = None
    device_name: str
    node_id: int
    device_type: DeviceTypeEnum
    parent_device_id: Optional[str] = None
    stream_source: Optional[str] = Field(default=None, max_length=1000)
    ip_address: Optional[str] = None
    is_active: bool = True
    allowed_role_ids: Optional[List[int]] = Field(default_factory=list)

class DeviceUpdate(BaseSchema):
    device_name: Optional[str] = None
    node_id: Optional[int] = None
    device_type: Optional[DeviceTypeEnum] = None
    parent_device_id: Optional[str] = None
    stream_source: Optional[str] = Field(default=None, max_length=1000)
    ip_address: Optional[str] = None
    is_active: Optional[bool] = None
    allowed_role_ids: Optional[List[int]] = None

class DeviceResponse(DeviceBase):
    parent_device_id: Optional[str] = None
    parent_device_name: Optional[str] = None
    has_stream_source: bool = False
    stream_source_masked: Optional[str] = None
    managed_camera_count: int = 0
    last_heartbeat: Optional[datetime.datetime] = None
    installed_at: datetime.datetime
    # Returned only by the provisioning endpoint, never persisted in the
    # response model for normal device reads.
    provisioned_secret: Optional[str] = None
    pairing_code: Optional[str] = None
    pairing_expires_at: Optional[datetime.datetime] = None
    pairing_claimed_at: Optional[datetime.datetime] = None
    pairing_qr_payload: Optional[str] = None
    pairing_qr_svg_data_uri: Optional[str] = None
    ws_connected: Optional[bool] = None
    telemetry: Optional[dict] = None


class DeviceClaimRequest(BaseModel):
    pairing_code: str = Field(..., min_length=6, max_length=32)
    device_name: Optional[str] = Field(None, max_length=100)
    embedding_model: Optional[str] = Field(None, max_length=100)
    app_version: Optional[str] = Field(None, max_length=50)


class DeviceClaimResponse(BaseModel):
    device_id: str
    device_name: str
    device_type: str
    node_id: int
    device_secret: str
    server_utc_time: str


class AccessControlConfigSchema(BaseModel):
    """Cloud-managed Access Control parameters synced to edge devices."""

    # Recognition & Matching
    recognition_threshold: float = Field(default=0.363, ge=0.10, le=0.95)
    detection_threshold: float = Field(default=0.60, ge=0.20, le=0.95)
    min_face_size: int = Field(default=48, ge=24, le=300)
    min_embedding_samples: int = Field(default=2, ge=1, le=10)
    candidate_consistency_ratio: float = Field(default=0.65, ge=0.30, le=1.00)
    recognition_delay_seconds: float = Field(default=1.0, ge=0.0, le=10.0)

    # Liveness & Anti-Spoofing (PAD)
    require_liveness: bool = True
    pad_required: bool = True
    pad_threshold: float = Field(default=0.75, ge=0.10, le=0.99)
    pad_smooth_frames: int = Field(default=3, ge=1, le=10)

    # Door Hardware & Audio
    door_relay_enabled: bool = True
    door_unlock_duration_seconds: float = Field(default=5.0, ge=1.0, le=30.0)
    audio_enabled: bool = True
    door_mode: Literal["NORMAL", "HOLD_OPEN", "LOCKDOWN", "EVACUATION_UNLOCK"] = "NORMAL"
    # Offline Policy Resilience (seconds before fail-closed when server unreachable; default 24h)
    policy_max_age_seconds: int = Field(default=86400, ge=60, le=604800)

    # Time-Based Access Schedule & Holiday Calendar (evaluated offline at edge)
    schedule_enabled: bool = False
    schedule_timezone: str = Field(default="Asia/Kuala_Lumpur", min_length=1, max_length=64)
    schedule_days: List[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4])
    schedule_start_time: str = Field(default="08:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    schedule_end_time: str = Field(default="18:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    schedule_holidays: List[str] = Field(default_factory=list)
    schedule_exempt_role_ids: List[int] = Field(default_factory=lambda: [1])


class RemoteUnlockRequest(BaseModel):
    duration_seconds: Optional[float] = Field(default=None, ge=1.0, le=60.0)
    force: bool = False
    reason: str = Field(default="", max_length=200)


class DoorModeUpdateRequest(BaseModel):
    mode: Literal["NORMAL", "HOLD_OPEN", "LOCKDOWN", "EVACUATION_UNLOCK"]
    reason: str = Field(default="", max_length=200)


class CampusEmergencyModeRequest(BaseModel):
    mode: Literal["NORMAL", "LOCKDOWN", "EVACUATION_UNLOCK"]
    building_id: Optional[int] = None
    reason: str = Field(default="", max_length=200)


class DeviceCommandRequest(BaseModel):
    command: Literal["force_sync", "restart_service", "reboot"]

    # Presence & Framing
    presence_activation_enabled: bool = True
    presence_dwell_seconds: float = Field(default=3.0, ge=0.5, le=10.0)
    presence_activation_cooldown_seconds: float = Field(default=5.0, ge=1.0, le=30.0)
    minimum_face_size_ratio: float = Field(default=0.15, ge=0.05, le=0.50)
    frontal_face_threshold: float = Field(default=25.0, ge=5.0, le=60.0)
    frontal_pitch_threshold: float = Field(default=20.0, ge=5.0, le=45.0)

class DeviceRBACBase(BaseSchema):
    device_id: str
    role_id: int

class DeviceRbacSyncResponse(BaseSchema):
    device_id: str
    role_id: int
    last_synced_at: str

class NodeRBACBase(BaseSchema):
    node_id: int
    role_id: int

class NodeUserAccessSyncResponse(BaseSchema):
    node_id: int
    user_id: int
    last_synced_at: str

class DeviceUserAccessSyncResponse(BaseSchema):
    device_id: str
    user_id: int
    last_synced_at: str

class AccessGroupUserSummary(BaseSchema):
    user_id: int
    full_name: str
    email: str
    is_active: bool = True

class AccessGroupRule(BaseModel):
    role_name: Optional[str] = None
    faculty_id: Optional[str] = None
    programme_id: Optional[str] = None
    study_level: Optional[StudyLevelEnum] = None
    intake: Optional[int] = Field(default=None, ge=100000, le=999999)
    course_id: Optional[int] = None
    semester: Optional[int] = Field(default=None, ge=100000, le=999999)
    department_id: Optional[str] = None
    staff_type: Optional[StaffTypeEnum] = None
    position_contains: Optional[str] = Field(default=None, max_length=100)

class AccessGroupCreate(BaseModel):
    group_name: str = Field(..., min_length=1, max_length=100)
    description: Optional[str] = None
    role_ids: List[int] = Field(default_factory=list)
    user_ids: List[int] = Field(default_factory=list)
    membership_rules: List[AccessGroupRule] = Field(default_factory=list)

class AccessGroupUpdate(BaseModel):
    group_name: Optional[str] = Field(None, min_length=1, max_length=100)
    description: Optional[str] = None
    role_ids: Optional[List[int]] = None
    user_ids: Optional[List[int]] = None
    membership_rules: Optional[List[AccessGroupRule]] = None

class AccessGroupResponse(BaseSchema):
    group_id: int
    group_name: str
    description: Optional[str] = None
    created_at: Optional[datetime.datetime] = None
    updated_at: Optional[datetime.datetime] = None
    roles: List[RoleResponse] = Field(default_factory=list)
    users: List[AccessGroupUserSummary] = Field(default_factory=list)
    membership_rules: List[AccessGroupRule] = Field(default_factory=list)
    rule_summaries: List[str] = Field(default_factory=list)
    dynamic_user_count: int = 0
    effective_user_count: int = 0
    node_count: int = 0
    device_count: int = 0

class AccessGroupPreviewRequest(BaseModel):
    role_ids: List[int] = Field(default_factory=list)
    user_ids: List[int] = Field(default_factory=list)
    membership_rules: List[AccessGroupRule] = Field(default_factory=list)

class AccessGroupPreviewResponse(BaseModel):
    total_matched: int
    role_matched_count: int
    dynamic_matched_count: int
    static_user_count: int
    rule_summaries: List[str] = Field(default_factory=list)
    sample_users: List[AccessGroupUserSummary] = Field(default_factory=list)

class EdgeRBACBase(BaseSchema):
    edge_id: int
    role_id: int

class JWTSessionResponse(BaseSchema):
    session_id: int
    user_id: int
    token_hash: Optional[str] = None
    issued_at: datetime.datetime
    expires_at: datetime.datetime
    device_id: Optional[str] = None
    is_revoked: bool
    session_uuid: Optional[str] = None
    jti: Optional[str] = None
    principal_type: str = "ADMIN"
    
    # Backwards compatibility fields
    created_at: Optional[datetime.datetime] = None
    admin_id: Optional[str] = None

class AuthenticationLogResponse(BaseSchema):
    log_id: int
    sync_key: str
    user_id: Optional[int] = None
    device_id: str
    auth_status: str
    confidence_score: Optional[float] = None
    face_count: int = 1
    reason: Optional[str] = None
    spoofing_checked: bool = True
    spoofing_passed: Optional[bool] = None
    timestamp: datetime.datetime
    image_path: Optional[str] = None
    node_id: Optional[int] = None
    policy_version: Optional[str] = None
    decision_reason: Optional[str] = None
    correlation_id: Optional[str] = None
    
    # Backwards compatibility fields
    email: Optional[str] = None
    status: Optional[AuthStatusEnum] = None
    attempted_at: Optional[datetime.datetime] = None

class AuthenticationLogCreate(BaseSchema):
    sync_key: str
    user_id: Optional[int] = None
    device_id: str
    auth_status: str
    confidence_score: Optional[float] = None
    face_count: int = 1
    reason: Optional[str] = None
    spoofing_checked: bool = True
    spoofing_passed: Optional[bool] = None
    image_path: Optional[str] = None
    node_id: Optional[int] = None
    policy_version: Optional[str] = None
    decision_reason: Optional[str] = None
    correlation_id: Optional[str] = None
    
    # Backwards compatibility fields
    email: Optional[str] = None
    status: Optional[AuthStatusEnum] = None

class SurveillanceLogResponse(BaseSchema):
    log_id: int
    sync_key: str
    user_id: Optional[int] = None
    device_id: str
    recognition_status: str
    confidence_score: Optional[float] = None
    matched_template: Optional[str] = None
    face_count: int = 1
    bbox: Optional[Any] = None
    timestamp: datetime.datetime
    image_path: Optional[str] = None

class LastKnownLocationResponse(BaseSchema):
    user_id: int
    email: str
    full_name: str
    is_active: bool
    last_seen: Optional[datetime.datetime] = None
    last_known_location: Optional[int] = None
    room_label: Optional[str] = None
    floor_level: Optional[int] = None
    building_name: Optional[str] = None

# ==========================================
# Category 4: Academic Schemas
# ==========================================
class CourseBase(BaseSchema):
    course_code: str
    course_name: str
    credit_hours: int
    department: Optional[str] = None
    faculty: Optional[str] = None
    programme_id: Optional[str] = None
    faculty_id: Optional[str] = None
    course_level: CourseLevelEnum
    is_active: bool = True

class CourseCreate(CourseBase):
    pass

class CourseResponse(CourseBase):
    course_id: int

class CourseEnrollmentBase(BaseSchema):
    student_id: str
    course_id: int
    semester: int
    academic_year: str
    status: EnrollmentStatusAcademicEnum = EnrollmentStatusAcademicEnum.ENROLLED

class CourseEnrollmentCreate(CourseEnrollmentBase):
    pass

class CourseEnrollmentResponse(CourseEnrollmentBase):
    enrollment_id: int
    enrolled_at: datetime.datetime
    course_code: Optional[str] = None

class TimetableBase(BaseSchema):
    course_id: int
    lecturer_id: str
    day_of_week: DayOfWeekEnum
    start_time: datetime.time
    end_time: datetime.time
    node_id: int
    semester: int
    academic_year: str

class TimetableCreate(TimetableBase):
    pass

class TimetableResponse(TimetableBase):
    timetable_id: int
    created_at: datetime.datetime
    course_code: Optional[str] = None

class AppointmentBase(BaseSchema):
    guest_user_id: int
    host_user_id: int
    scheduled_at: datetime.datetime
    duration_minutes: int = Field(default=30, gt=0, le=480)
    node_id: Optional[int] = None
    status: AppointmentStatusEnum = AppointmentStatusEnum.PENDING
    purpose: Optional[str] = None
    host_email: Optional[str] = None

class AppointmentCreate(AppointmentBase):
    pass

class AppointmentUpdate(BaseSchema):
    status: Optional[AppointmentStatusEnum] = None
    scheduled_at: Optional[datetime.datetime] = None
    duration_minutes: Optional[int] = Field(default=None, gt=0, le=480)
    node_id: Optional[int] = None
    purpose: Optional[str] = None
    host_email: Optional[str] = None

class AppointmentResponse(AppointmentBase):
    appointment_id: int
    created_at: datetime.datetime
    guest_name: Optional[str] = None
    guest_email: Optional[str] = None
    host_name: Optional[str] = None
    location_label: Optional[str] = None
    building_name: Optional[str] = None
    floor_level: Optional[int] = None

class NotificationBase(BaseSchema):
    title: str
    body: str
    appointment_id: Optional[int] = None
    recipient_user_id: Optional[int] = None
    event_type: Optional[str] = None
    status: Optional[str] = None
    message_id: Optional[str] = None
    delivery_error: Optional[str] = None
    created_at: Optional[datetime.datetime] = None
    expires_at: Optional[datetime.datetime] = None

class NotificationCreate(NotificationBase):
    pass

class NotificationResponse(NotificationBase):
    notification_id: int
    sent_at: Optional[datetime.datetime] = None
    attempt_count: int = 0

# ==========================================
# Category 5: Structural & Org Schemas
# ==========================================
class FacultyBase(BaseSchema):
    faculty_id: str
    faculty_name: str
    dean_id: str

class FacultyCreate(FacultyBase):
    pass

class FacultyUpdate(BaseSchema):
    faculty_name: Optional[str] = None
    dean_id: Optional[str] = None

class FacultyResponse(FacultyBase):
    pass

class DepartmentBase(BaseSchema):
    department_id: str
    department_name: str
    manager_id: str

class DepartmentCreate(DepartmentBase):
    pass

class DepartmentUpdate(BaseSchema):
    department_name: Optional[str] = None
    manager_id: Optional[str] = None

class DepartmentResponse(DepartmentBase):
    pass

class ProgrammeBase(BaseSchema):
    programme_id: str
    programme_name: str
    faculty_id: str
    study_level: StudyLevelEnum = StudyLevelEnum.DEGREE
    hop_id: str

class ProgrammeCreate(ProgrammeBase):
    pass

class ProgrammeUpdate(BaseSchema):
    programme_name: Optional[str] = None
    faculty_id: Optional[str] = None
    study_level: Optional[StudyLevelEnum] = None
    hop_id: Optional[str] = None

class ProgrammeResponse(ProgrammeBase):
    pass

# ==========================================
# Category 6: Update Schemas
# ==========================================
class CourseUpdate(BaseSchema):
    course_code: Optional[str] = None
    course_name: Optional[str] = None
    credit_hours: Optional[int] = None
    department: Optional[str] = None
    faculty: Optional[str] = None
    programme_id: Optional[str] = None
    faculty_id: Optional[str] = None
    course_level: Optional[CourseLevelEnum] = None
    is_active: Optional[bool] = None

class CourseEnrollmentUpdate(BaseSchema):
    student_id: Optional[str] = None
    course_id: Optional[int] = None
    semester: Optional[int] = None
    academic_year: Optional[str] = None
    status: Optional[EnrollmentStatusAcademicEnum] = None

class TimetableUpdate(BaseSchema):
    course_id: Optional[int] = None
    lecturer_id: Optional[str] = None
    day_of_week: Optional[DayOfWeekEnum] = None
    start_time: Optional[datetime.time] = None
    end_time: Optional[datetime.time] = None
    node_id: Optional[int] = None
    semester: Optional[int] = None
    academic_year: Optional[str] = None

class RoleUpdate(BaseSchema):
    role_name: Optional[str] = None
    description: Optional[str] = None


# ==========================================
# Category 7: Scalable User Directory, Detail & Bulk Schemas
# ==========================================
class UserSummaryResponse(UserBase):
    user_id: int
    full_name: str
    enrolled_at: datetime.datetime
    last_seen: Optional[datetime.datetime] = None
    roles: List[RoleResponse] = []
    face_enrolled: bool = False
    enrolled_poses_count: int = 0
    enrolled_poses: List[str] = []
    location_label: Optional[str] = None

    student: Optional[StudentBase] = None
    lecturer: Optional[LecturerBase] = None
    staff: Optional[StaffBase] = None
    visitor: Optional[VisitorBase] = None
    admin: Optional[AdminBase] = None


class UserDirectorySummary(BaseSchema):
    total_users: int = 0
    active_users: int = 0
    inactive_users: int = 0
    face_enrolled_users: int = 0


class PaginatedUsersResponse(BaseSchema):
    items: List[UserSummaryResponse]
    total: int
    page: int
    page_size: int
    total_pages: int
    summary: UserDirectorySummary


class BulkUserStatusRequest(BaseSchema):
    user_ids: List[int] = Field(..., min_length=1, max_length=200)
    is_active: bool


class BulkUserDeleteRequest(BaseSchema):
    user_ids: List[int] = Field(..., min_length=1, max_length=200)


class BulkUserRoleRequest(BaseSchema):
    user_ids: List[int] = Field(..., min_length=1, max_length=200)
    role_id: int
    mode: str = Field(default="add", pattern="^(add|replace)$")


