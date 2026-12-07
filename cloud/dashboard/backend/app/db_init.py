import os
import sys

# Add parent directory to sys.path so we can import app layers dynamically
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import mysql.connector
from sqlalchemy import text

from app.core.config import settings
from app.core.database import Base, engine, SessionLocal
from app.models.models import (
    Role, User, Admin, Building, Floorplan, Node, Edge, Department, Faculty, Programme, Staff, UserRole,
    Device, DeviceRBAC, NodeRBAC, SpeechLanguage, SpeechAdaptationPhrase, KioskSession,
    AccessGroup, AccessGroupRole, AccessGroupUser, NodeAccessGroup, DeviceAccessGroup, NodeUserAccess, DeviceUserAccess,
    BiometricConsentRecord,
)
from app.core.security import get_password_hash, validate_strong_password

def create_database():
    print(f"Connecting to MySQL server at {settings.DB_HOST}:{settings.DB_PORT}...")
    try:
        # Establish raw gateway link to check schema state before engine binding
        conn = mysql.connector.connect(
            host=settings.DB_HOST,
            user=settings.DB_USER,
            password=settings.DB_PASSWORD,
            port=settings.DB_PORT
        )
        cursor = conn.cursor()
        cursor.execute(f"CREATE DATABASE IF NOT EXISTS {settings.DB_NAME}")
        print(f"Database '{settings.DB_NAME}' verified/created successfully.")
        cursor.close()
        conn.close()
    except Exception as e:
        print(f"Error checking/creating database: {e}")
        print("Proceeding with default SQLAlchemy relational initialization...")

def seed_data():
    db = SessionLocal()
    try:
        db.execute(text("SET FOREIGN_KEY_CHECKS = 0;"))
        # =========================================================================
        # STAGE 1: SEED SECURITY ROLES (Foundational Reference Tier)
        # =========================================================================
        roles_data = [
            {"role_name": "ADMIN", "description": "System administrators with backend dashboard access control permissions"},
            {"role_name": "STAFF", "description": "Administrative, technical, security, and facility operational personnel"},
            {"role_name": "LECTURER", "description": "Academic faculty responsible for conducting courses and managing timetables"},
            {"role_name": "STUDENT", "description": "University Student"},
            {"role_name": "VISITOR", "description": "Guest/Visitor"}
        ]
        
        roles_map = {}
        for r in roles_data:
            role = db.query(Role).filter_by(role_name=r["role_name"]).first()
            if not role:
                role = Role(role_name=r["role_name"], description=r["description"], is_system=True)
                db.add(role)
                db.flush() # Forces ID generation within current block
                print(f"Seeded role: {r['role_name']}")
            else:
                role.is_system = True
            roles_map[r["role_name"]] = role
            
        db.commit()
        
        # =========================================================================
        # STAGE 2: SEED PHYSICAL SPATIAL MANAGEMENT GRAPH (Nodes & Structural Dependencies)
        # =========================================================================
        building = db.query(Building).filter_by(building_name="FCI Building").first()
        if not building:
            building = Building(building_name="FCI Building")
            db.add(building)
            db.flush()
            
            floorplan = Floorplan(
                building_id=building.building_id, 
                floor_level=1, 
                image_path="floor1.png", 
                scale_ratio=1.0
            )
            db.add(floorplan)
            db.flush()
            
            # Seed structural nodes following spatial classification matrices
            # Locate your Node generation block and update the attributes:
            node1 = Node(
                floorplan_id=floorplan.floorplan_id, 
                coord_x=100.0, 
                coord_y=150.0, 
                room_label="Main Lobby", 
                is_accessible="ALLOW",  # Changed from True/1 to the correct ENUM string
                node_type="ENTRANCE"    # Changed from 'KIOSK' to a valid schema ENUM value
            )

            node2 = Node(
                floorplan_id=floorplan.floorplan_id, 
                coord_x=200.0, 
                coord_y=250.0, 
                room_label="Admin Office", 
                is_accessible="ALLOW", 
                node_type="OFFICE"      # Valid ENUM value
            )

            node3 = Node(
                floorplan_id=floorplan.floorplan_id, 
                coord_x=300.0, 
                coord_y=350.0, 
                room_label="Classroom 101", 
                is_accessible="ALLOW", 
                node_type="LECTURE_HALL" # Valid ENUM value
            )
            db.add_all([node1, node2, node3])
            db.flush()
            
            # Bind topological navigation pathway edge reference
            edge = Edge(
                source_node_id=node1.node_id, 
                destination_node_id=node2.node_id, 
                weight_distance=15.0, 
                is_accessible="ALLOW", 
                is_bidirectional=True
            )
            db.add(edge)
            print("Seeded physical references (Buildings, Floorplans, Nodes, Edges).")
            
        db.commit()
        
        # =========================================================================
        # STAGE 3: SEED SECURE IDENTITY ROOT (Dual-Table User -> Admin Extension Linkage)
        # =========================================================================
        # =========================================================================
        # STAGE 3: SEED RELATIONAL ORGANIZATIONAL DIRECTORY (Depts, Faculties, Programmes)
        # =========================================================================
        fac = db.query(Faculty).filter_by(faculty_id="FAC-FCI").first()
        if not fac:
            fac = Faculty(
                faculty_id="FAC-FCI",
                faculty_name="Faculty of Creative Information",
                dean_id="STF-00001"
            )
            db.add(fac)
            db.flush()
            
        dept = db.query(Department).filter_by(department_id="DEP-IT").first()
        if not dept:
            dept = Department(
                department_id="DEP-IT",
                department_name="Information Technology",
                manager_id="STF-00001"
            )
            db.add(dept)
            db.flush()
            
        prog = db.query(Programme).filter_by(programme_id="PRG-CS").first()
        if not prog:
            prog = Programme(
                programme_id="PRG-CS",
                programme_name="Computer Science",
                faculty_id="FAC-FCI",
                study_level="DEGREE",
                hop_id="STF-00001"
            )
            db.add(prog)
            db.flush()
            
        # =========================================================================
        # STAGE 4: SEED SECURE IDENTITY ROOT (User -> Staff -> Admin Linkage)
        # =========================================================================
        admin_role = roles_map["ADMIN"]
        existing_admin = db.query(User).filter_by(email="super.administrator@qiu.edu.my").first()
        
        if not existing_admin:
            password_plain = os.getenv("INITIAL_ADMIN_PASSWORD", "")
            try:
                password_plain = validate_strong_password(password_plain, name_parts=("super", "administrator", "qiu"))
            except ValueError as exc:
                raise RuntimeError("INITIAL_ADMIN_PASSWORD must be provided and meet the strong password policy") from exc
            password_hash = get_password_hash(password_plain)
            
            user = User(
                given_name="Super",
                family_name="Administrator",
                email="super.administrator@qiu.edu.my",
                is_active=True
            )
            db.add(user)
            db.flush()
            
            # Associate admin user with ADMIN role
            user.roles.append(admin_role)
            db.flush()
            
            office_node = db.query(Node).filter_by(room_label="Admin Office").first()
            office_id = office_node.node_id if office_node else None
            
            staff = Staff(
                staff_id="STF-00001",
                user_id=user.user_id,
                department_id="DEP-IT",
                position="System Administrator",
                office_node_id=office_id
            )
            db.add(staff)
            db.flush()
            
            admin = Admin(
                admin_id="ADM-00001",
                user_id=user.user_id,
                staff_id="STF-00001",
                admin_type="SUPER_ADMIN",
                password_hash=password_hash,
                must_change_password=True
            )
            db.add(admin)
            print("Seeded SUPER_ADMIN profile; require the provisioned password to be changed at first login.")
            
        db.commit()
        db.execute(text("SET FOREIGN_KEY_CHECKS = 1;"))
        print("Data seeding completed successfully!")
        
        try:
            import shutil
            from pathlib import Path
            from app.core.config import settings
            target_dir = settings.PRIVATE_STORAGE_ROOT / "floorplans"
            target_dir.mkdir(parents=True, exist_ok=True)
            source_dir = Path(__file__).resolve().parents[3] / "floorplan"
            if source_dir.exists():
                for img in source_dir.glob("*.jpeg"):
                    shutil.copy2(img, target_dir / img.name)
                print("Seeded floorplan images to private storage successfully.")
        except Exception as img_err:
            print(f"Note: Floorplan image copy skipped ({img_err})")
    except Exception as e:
        print(f"Error seeding relational database entries: {e}")
        db.rollback()
    finally:
        db.close()

def ensure_speech_tables_and_seed(db=None) -> None:
    """Ensure speech_languages and speech_adaptation_phrases tables and default seeds exist."""
    try:
        # Idempotently create tables via SQLAlchemy Base metadata
        Base.metadata.create_all(bind=engine, tables=[
            SpeechLanguage.__table__,
            SpeechAdaptationPhrase.__table__
        ])
    except Exception as exc:
        print(f"Note: speech table creation check: {exc}")

    close_db = False
    if db is None:
        db = SessionLocal()
        close_db = True

    try:
        # Seed default languages
        default_languages = [
            {"code": "en", "name": "English", "is_default": True, "is_active": True},
            {"code": "zh", "name": "Chinese (Mandarin)", "is_default": True, "is_active": True},
            {"code": "yue", "name": "Cantonese", "is_default": True, "is_active": True},
            {"code": "ms", "name": "Bahasa Melayu", "is_default": True, "is_active": True},
            {"code": "ta", "name": "Tamil", "is_default": False, "is_active": True},
            {"code": "ar", "name": "Arabic", "is_default": False, "is_active": True},
            {"code": "ja", "name": "Japanese", "is_default": False, "is_active": True},
            {"code": "ko", "name": "Korean", "is_default": False, "is_active": True},
            {"code": "fr", "name": "French", "is_default": False, "is_active": True},
            {"code": "de", "name": "German", "is_default": False, "is_active": True},
        ]
        for lang in default_languages:
            existing = db.query(SpeechLanguage).filter_by(language_code=lang["code"]).first()
            if not existing:
                db.add(SpeechLanguage(
                    language_code=lang["code"],
                    language_name=lang["name"],
                    is_default=lang["is_default"],
                    is_active=lang["is_active"],
                ))

        # Seed campus adaptation phrases across categories
        default_phrases = [
            ("Quest International University", "CAMPUS", "University full title"),
            ("QIU", "CAMPUS", "University acronym"),
            ("Perak", "CAMPUS", "Malaysian state"),
            ("Ipoh", "CAMPUS", "City of QIU campus"),
            ("Plaza", "CAMPUS", "Campus plaza"),
            ("Faculty of Pharmacy", "ACADEMIC", "Pharmacy faculty"),
            ("Faculty of Medicine", "ACADEMIC", "Medicine faculty"),
            ("Faculty of Business", "ACADEMIC", "Business faculty"),
            ("Faculty of Computing", "ACADEMIC", "Computing faculty"),
            ("Bachelor", "ACADEMIC", "Undergraduate degree"),
            ("Diploma", "ACADEMIC", "Diploma programme"),
            ("Master", "ACADEMIC", "Postgraduate degree"),
            ("Foundation", "ACADEMIC", "Foundation programme"),
            ("Admissions and Records", "ACADEMIC", "Admissions department"),
            ("Tuition fee", "ACADEMIC", "Programme fees"),
            ("Perpustakaan", "MALAY", "Library"),
            ("Fakulti", "MALAY", "Faculty"),
            ("Yuran pengajian", "MALAY", "Tuition fee"),
            ("Pendaftaran", "MALAY", "Registration/enrollment"),
            ("Peperiksaan", "MALAY", "Examinations"),
            ("Hal ehwal pelajar", "MALAY", "Student affairs"),
            ("大学", "CHINESE", "University"),
            ("课程", "CHINESE", "Programmes/courses"),
            ("学费", "CHINESE", "Tuition fee"),
            ("图书馆", "CHINESE", "Library"),
            ("报名", "CHINESE", "Registration/admission"),
            ("药剂", "CHINESE", "Pharmacy"),
            ("医学", "CHINESE", "Medicine"),
            ("收費", "CANTONESE", "Fees"),
            ("邊度", "CANTONESE", "Where"),
            ("報名", "CANTONESE", "Apply/register"),
        ]
        for phrase_text, cat, desc in default_phrases:
            existing = db.query(SpeechAdaptationPhrase).filter_by(phrase=phrase_text).first()
            if not existing:
                db.add(SpeechAdaptationPhrase(
                    phrase=phrase_text,
                    language_category=cat,
                    description=desc,
                    is_active=True,
                ))
        db.commit()
    except Exception as exc:
        db.rollback()
        print(f"Note: Speech table seeding: {exc}")
    finally:
        if close_db:
            db.close()

def run_migrations():
    """
    Applies safe, idempotent schema migrations.
    Adds the `updated_at` column to the `users` table if it doesn't exist,
    then backfills existing rows from `enrolled_at`.
    """
    print("Running schema migrations...")
    ensure_speech_tables_and_seed()
    try:
        with engine.connect() as conn:
            # Check if updated_at column already exists
            result = conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() "
                "AND TABLE_NAME = 'users' "
                "AND COLUMN_NAME = 'updated_at'"
            ))
            col_exists = result.scalar() > 0

            if not col_exists:
                print("Migration: Adding 'updated_at' column to 'users' table...")
                conn.execute(text(
                    "ALTER TABLE users "
                    "ADD COLUMN updated_at DATETIME NULL "
                    "AFTER enrolled_at"
                ))
                # Backfill existing rows so delta sync can still find them
                conn.execute(text(
                    "UPDATE users SET updated_at = enrolled_at WHERE updated_at IS NULL"
                ))
                conn.commit()
                print("Migration: 'updated_at' column added and backfilled successfully.")
            else:
                print("Migration: 'updated_at' column already exists, skipping.")

            # Check if device_rbac table exists
            result = conn.execute(text(
                "SELECT COUNT(*) FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA = DATABASE() "
                "AND TABLE_NAME = 'device_rbac'"
            ))
            table_exists = result.scalar() > 0

            if not table_exists:
                print("Migration: Creating 'device_rbac' table...")
                conn.execute(text(
                    "CREATE TABLE IF NOT EXISTS `device_rbac` ("
                    "  `device_id` VARCHAR(100) NOT NULL,"
                    "  `role_id` INT NOT NULL,"
                    "  PRIMARY KEY (`device_id`, `role_id`),"
                    "  KEY `role_id` (`role_id`),"
                    "  CONSTRAINT `fk_device_rbac_device` FOREIGN KEY (`device_id`) REFERENCES `devices` (`device_id`) ON DELETE CASCADE,"
                    "  CONSTRAINT `fk_device_rbac_role` FOREIGN KEY (`role_id`) REFERENCES `roles` (`role_id`) ON DELETE CASCADE"
                    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;"
                ))
                conn.execute(text(
                    "INSERT IGNORE INTO `device_rbac` (`device_id`, `role_id`) "
                    "SELECT d.`device_id`, nr.`role_id` "
                    "FROM `devices` d "
                    "JOIN `node_rbac` nr ON d.`node_id` = nr.`node_id`;"
                ))
                conn.commit()
                print("Migration: 'device_rbac' created and backfilled successfully.")
            else:
                print("Migration: 'device_rbac' table already exists, skipping.")
    except Exception as e:
        print(f"Migration error: {e}")


def ensure_device_provisioning_columns(db) -> None:
    """Idempotently add pairing & telemetry columns to devices table."""
    bind = db.get_bind()
    dialect = bind.dialect.name
    columns_to_add = [
        ("pairing_code_hash", "VARCHAR(128) NULL"),
        ("pairing_expires_at", "DATETIME NULL"),
        ("pairing_claimed_at", "DATETIME NULL"),
        ("telemetry_json", "TEXT NULL"),
        ("access_config_json", "TEXT NULL"),
    ]
    existing = set()
    if dialect == "sqlite":
        rows = db.execute(text("PRAGMA table_info(devices)")).fetchall()
        existing = {row[1] for row in rows}
    else:
        rows = db.execute(
            text(
                "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'devices'"
            )
        ).fetchall()
        existing = {row[0] for row in rows}

    changed = False
    for col_name, col_def in columns_to_add:
        if col_name not in existing:
            db.execute(text(f"ALTER TABLE devices ADD COLUMN {col_name} {col_def}"))
            changed = True
    if changed:
        db.commit()


def ensure_kiosk_session_table(db=None) -> None:
    """Idempotently create the kiosk_sessions table used by mobile wayfinding QR sessions."""
    try:
        bind = db.get_bind() if db is not None else engine
        Base.metadata.create_all(bind=bind, tables=[KioskSession.__table__])
    except Exception as exc:
        print(f"Note: kiosk_sessions table check: {exc}")


def ensure_access_group_tables(db=None) -> None:
    """Idempotently create access group and direct user access tables."""
    try:
        bind = db.get_bind() if db is not None else engine
        Base.metadata.create_all(
            bind=bind,
            tables=[
                AccessGroup.__table__,
                AccessGroupRole.__table__,
                AccessGroupUser.__table__,
                NodeAccessGroup.__table__,
                DeviceAccessGroup.__table__,
                NodeUserAccess.__table__,
                DeviceUserAccess.__table__,
            ],
        )
    except Exception as exc:
        print(f"Note: access_groups tables check: {exc}")


def ensure_biometric_consent_table(db=None) -> None:
    """Idempotently create the biometric_consent_records table for PDPA/GDPR consent tracking."""
    try:
        bind = db.get_bind() if db is not None else engine
        Base.metadata.create_all(bind=bind, tables=[BiometricConsentRecord.__table__])
    except Exception as exc:
        print(f"Note: biometric_consent_records table check: {exc}")


def _existing_columns(db, table_name: str) -> set[str]:
    bind = db.get_bind()
    dialect = bind.dialect.name
    if dialect == "sqlite":
        rows = db.execute(text(f"PRAGMA table_info({table_name})")).fetchall()
        return {row[1] for row in rows}
    rows = db.execute(
        text(
            "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :tbl"
        ),
        {"tbl": table_name},
    ).fetchall()
    return {row[0] for row in rows}


def _infer_study_level(programme_name: str | None) -> str:
    name = (programme_name or "").upper()
    if "PHD" in name or "DOCTOR" in name:
        return "PHD"
    if "MASTER" in name or "MSC" in name or "MBA" in name or "M.SC" in name:
        return "MASTER"
    if "DIPLOMA" in name:
        return "DIPLOMA"
    if "FOUNDATION" in name:
        return "FOUNDATION"
    return "DEGREE"


def ensure_iam_governance_columns(db) -> None:
    """Idempotently add production IAM governance, attribute, and dynamic rule columns."""
    bind = db.get_bind()
    dialect = bind.dialect.name
    changed = False

    # 1. roles.is_system
    role_cols = _existing_columns(db, "roles")
    if "is_system" not in role_cols:
        db.execute(text("ALTER TABLE roles ADD COLUMN is_system BOOLEAN NOT NULL DEFAULT 0"))
        changed = True
    db.execute(
        text(
            "UPDATE roles SET is_system = 1 "
            "WHERE UPPER(role_name) IN ('ADMIN', 'STAFF', 'LECTURER', 'STUDENT', 'VISITOR')"
        )
    )
    changed = True

    # 2. programmes.study_level
    prog_cols = _existing_columns(db, "programmes")
    study_level_added = False
    if "study_level" not in prog_cols:
        db.execute(text("ALTER TABLE programmes ADD COLUMN study_level VARCHAR(32) NOT NULL DEFAULT 'DEGREE'"))
        study_level_added = True
        changed = True
    if study_level_added:
        for row in db.execute(text("SELECT programme_id, programme_name FROM programmes")).fetchall():
            inferred = _infer_study_level(row[1])
            db.execute(
                text("UPDATE programmes SET study_level = :lvl WHERE programme_id = :pid"),
                {"lvl": inferred, "pid": row[0]},
            )
    else:
        for row in db.execute(
            text("SELECT programme_id, programme_name FROM programmes WHERE study_level IS NULL OR study_level = ''")
        ).fetchall():
            inferred = _infer_study_level(row[1])
            db.execute(
                text("UPDATE programmes SET study_level = :lvl WHERE programme_id = :pid"),
                {"lvl": inferred, "pid": row[0]},
            )
            changed = True

    # 3. staff.staff_type
    staff_cols = _existing_columns(db, "staff")
    if "staff_type" not in staff_cols:
        db.execute(text("ALTER TABLE staff ADD COLUMN staff_type VARCHAR(32) NOT NULL DEFAULT 'ADMINISTRATIVE'"))
        changed = True

    # 4. access_groups.membership_rules & updated_at
    ag_cols = _existing_columns(db, "access_groups")
    if "membership_rules" not in ag_cols:
        rules_type = "TEXT NULL" if dialect == "sqlite" else "JSON NULL"
        db.execute(text(f"ALTER TABLE access_groups ADD COLUMN membership_rules {rules_type}"))
        changed = True
    if "updated_at" not in ag_cols:
        db.execute(text("ALTER TABLE access_groups ADD COLUMN updated_at DATETIME NULL"))
        changed = True

    # 5. MySQL FK-safe unique-index drop for acting heads (departments.manager_id, faculties.dean_id, programmes.hop_id)
    if dialect != "sqlite":
        for tbl, col in (("departments", "manager_id"), ("faculties", "dean_id"), ("programmes", "hop_id")):
            stats = db.execute(
                text(
                    "SELECT INDEX_NAME, NON_UNIQUE FROM information_schema.STATISTICS "
                    "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :tbl AND COLUMN_NAME = :col"
                ),
                {"tbl": tbl, "col": col},
            ).fetchall()
            unique_indexes = [row[0] for row in stats if int(row[1]) == 0 and row[0] != "PRIMARY"]
            has_non_unique = any(int(row[1]) == 1 for row in stats)
            if unique_indexes:
                if not has_non_unique:
                    idx_name = f"ix_{tbl}_{col}"
                    db.execute(text(f"CREATE INDEX `{idx_name}` ON `{tbl}` (`{col}`)"))
                for uidx in unique_indexes:
                    db.execute(text(f"ALTER TABLE `{tbl}` DROP INDEX `{uidx}`"))
                changed = True

    if changed:
        db.commit()


def ensure_rate_limit_tables(db) -> None:
    """Create MySQL/SQLite rate_limit_buckets and login_lockouts tables if missing."""
    from app.models.models import LoginLockout, RateLimitBucket
    bind = db.get_bind()
    if bind is not None:
        RateLimitBucket.__table__.create(bind=bind, checkfirst=True)
        LoginLockout.__table__.create(bind=bind, checkfirst=True)


def main():
    create_database()
    run_migrations()

    print("Dropping existing tables to align database schema with models...")
    try:
        with engine.connect() as conn:
            conn.execute(text("SET FOREIGN_KEY_CHECKS = 0;"))
            Base.metadata.drop_all(bind=conn)
            conn.execute(text("SET FOREIGN_KEY_CHECKS = 1;"))
            conn.commit()
        print("Existing tables dropped successfully.")
    except Exception as e:
        print(f"Note: Could not drop tables (this is normal on first run): {e}")

    print("Creating tables via SQLAlchemy mapping blueprints...")
    try:
        with engine.connect() as conn:
            conn.execute(text("SET FOREIGN_KEY_CHECKS = 0;"))
            Base.metadata.create_all(bind=conn)
            conn.execute(text("SET FOREIGN_KEY_CHECKS = 1;"))
            conn.commit()
        print("Tables created successfully inside MySQL storage cluster.")
        seed_data()
    except Exception as e:
        print(f"Critical failure initializing physical transaction schema definitions: {e}")

if __name__ == "__main__":
    main()
