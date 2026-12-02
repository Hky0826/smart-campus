"""Unit tests for PDPA automated biometric retention and aged snapshot purge."""

from __future__ import annotations

import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

REPO_ROOT = Path(__file__).resolve().parents[4]
BACKEND_DIR = REPO_ROOT / "cloud" / "dashboard" / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.database import Base  # noqa: E402
from app.models.models import (  # noqa: E402
    AuthenticationLog,
    Device,
    User,
    UserFaceEmbedding,
    Visitor,
)
from app.services.biometric_retention import run_biometric_retention_purge  # noqa: E402


def _make_session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine)()


def test_biometric_retention_dry_run_and_purge() -> None:
    db = _make_session()
    now = datetime(2026, 12, 2, 12, 0, 0)

    with tempfile.TemporaryDirectory() as tmp:
        storage_root = Path(tmp)
        old_snap = storage_root / "snapshots" / "old_spoof.jpg"
        fresh_snap = storage_root / "snapshots" / "fresh_spoof.jpg"
        old_snap.parent.mkdir(parents=True, exist_ok=True)
        old_snap.write_bytes(b"old-bytes")
        fresh_snap.write_bytes(b"fresh-bytes")

        # Active normal user (must NOT be touched)
        u_active = User(user_id=1, email="active@campus.edu", given_name="Active", family_name="User", is_active=True)
        # Deactivated user with lingering embedding (MUST be purged)
        u_inactive = User(user_id=2, email="old@campus.edu", given_name="Old", family_name="User", is_active=False)
        # Expired visitor > 7 days past expiry (MUST be deactivated & purged)
        u_visitor = User(user_id=3, email="vis@example.com", given_name="Temp", family_name="Visitor", is_active=True)
        db.add_all([u_active, u_inactive, u_visitor])
        db.flush()

        db.add(
            Visitor(
                visitor_id="VIS-001",
                user_id=3,
                id_number="IC-9999",
                visit_purpose="Demo",
                access_start=now - timedelta(days=20),
                access_expiry=now - timedelta(days=10),
                registered_by=1,
            )
        )
        db.add_all(
            [
                UserFaceEmbedding(user_id=1, model_name="openvc_sface", template_name="front", embedding=b"vec1"),
                UserFaceEmbedding(user_id=2, model_name="openvc_sface", template_name="front", embedding=b"vec2"),
                UserFaceEmbedding(user_id=3, model_name="openvc_sface", template_name="front", embedding=b"vec3"),
            ]
        )

        dev = Device(device_id="gate-01", device_name="Gate 1", node_id=1, device_type="ENTRY_GATE", is_active=True)
        db.add(dev)
        db.flush()

        db.add_all(
            [
                AuthenticationLog(
                    sync_key="sync-old-1",
                    device_id="gate-01",
                    auth_status="SPOOFING",
                    timestamp=now - timedelta(days=120),
                    image_path="snapshots/old_spoof.jpg",
                ),
                AuthenticationLog(
                    sync_key="sync-fresh-1",
                    device_id="gate-01",
                    auth_status="SPOOFING",
                    timestamp=now - timedelta(days=5),
                    image_path="snapshots/fresh_spoof.jpg",
                ),
            ]
        )
        db.commit()

        # 1. Dry run reports exact counts without modifying DB or files
        preview = run_biometric_retention_purge(
            db,
            snapshot_retention_days=90,
            visitor_grace_days=7,
            dry_run=True,
            storage_root=storage_root,
            now=now,
        )
        assert preview["visitors_deactivated"] == 1
        assert preview["embeddings_purged"] == 2
        assert preview["auth_snapshots_cleared"] == 1
        assert old_snap.exists()
        assert db.query(UserFaceEmbedding).count() == 3

        # 2. Real purge removes expired visitor + inactive embeddings + aged snapshot only
        result = run_biometric_retention_purge(
            db,
            snapshot_retention_days=90,
            visitor_grace_days=7,
            dry_run=False,
            storage_root=storage_root,
            now=now,
        )
        assert result["visitors_deactivated"] == 1
        assert result["embeddings_purged"] == 2
        assert result["snapshot_files_deleted"] == 1

        # Active user & fresh snapshot untouched
        remaining_embs = db.query(UserFaceEmbedding).all()
        assert len(remaining_embs) == 1
        assert remaining_embs[0].user_id == 1
        assert db.query(User).filter_by(user_id=3).first().is_active is False
        assert not old_snap.exists()
        assert fresh_snap.exists()
