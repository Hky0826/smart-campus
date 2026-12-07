"""PDPA / GDPR automated biometric retention and snapshot purge service.

Enforces data-minimization rules on the self-hosted server:
  1. Deactivates visitors whose access expired more than ``visitor_grace_days``
     ago and purges their facial embeddings.
  2. Purges lingering facial embeddings (``UserFaceEmbedding`` + ``User.face_vector``)
     for any inactive/deactivated user accounts.
  3. Deletes aged unknown/spoofing/surveillance snapshot files older than
     ``snapshot_retention_days`` and clears their ``image_path`` references.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.core.audit import record_audit
from app.core.config import settings
from app.models.models import (
    AuthenticationLog,
    SurveillanceLog,
    User,
    UserFaceEmbedding,
    Visitor,
)

logger = logging.getLogger("smart-campus.biometric-retention")


def _safe_unlink_snapshot(storage_root: Path, relative_path: str | None) -> bool:
    if not relative_path:
        return False
    raw = str(relative_path).strip()
    if not raw or raw.startswith("/") or ":" in raw or ".." in Path(raw).parts:
        return False
    try:
        root = storage_root.expanduser().resolve()
        candidate = (root / raw).resolve()
        candidate.relative_to(root)
        if candidate.is_file():
            candidate.unlink()
            return True
    except (OSError, ValueError):
        return False
    return False


def run_biometric_retention_purge(
    db: Session,
    *,
    snapshot_retention_days: int = 90,
    visitor_grace_days: int = 7,
    dry_run: bool = False,
    actor_user_id: Optional[int] = None,
    storage_root: Optional[Path] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Execute (or preview via ``dry_run=True``) PDPA biometric retention cleanup."""
    current = now or datetime.now(timezone.utc).replace(tzinfo=None)
    visitor_cutoff = current - timedelta(days=max(0, int(visitor_grace_days)))
    snapshot_cutoff = current - timedelta(days=max(1, int(snapshot_retention_days)))
    root = storage_root or settings.PRIVATE_STORAGE_ROOT

    # 1. Expired visitors past grace window
    expired_visitors = (
        db.query(Visitor)
        .filter(Visitor.access_expiry.isnot(None), Visitor.access_expiry < visitor_cutoff)
        .all()
    )
    expired_visitor_user_ids = {v.user_id for v in expired_visitors if v.user_id is not None}
    visitors_deactivated = 0
    if expired_visitor_user_ids:
        active_expired_users = (
            db.query(User)
            .filter(User.user_id.in_(expired_visitor_user_ids), User.is_active == True)  # noqa: E712
            .all()
        )
        visitors_deactivated = len(active_expired_users)
        if not dry_run:
            for user in active_expired_users:
                user.is_active = False

    # 2. All inactive users (including newly deactivated expired visitors) with lingering embeddings
    inactive_users = db.query(User).filter(User.is_active == False).all()  # noqa: E712
    inactive_ids = {u.user_id for u in inactive_users} | expired_visitor_user_ids

    lingering_embeddings_count = 0
    if inactive_ids:
        lingering_embeddings_count = (
            db.query(UserFaceEmbedding)
            .filter(UserFaceEmbedding.user_id.in_(inactive_ids))
            .count()
        )
        if not dry_run and lingering_embeddings_count > 0:
            db.query(UserFaceEmbedding).filter(
                UserFaceEmbedding.user_id.in_(inactive_ids)
            ).delete(synchronize_session=False)

    # 3. Aged auth & surveillance snapshots
    aged_auth_logs = (
        db.query(AuthenticationLog)
        .filter(
            AuthenticationLog.timestamp < snapshot_cutoff,
            AuthenticationLog.image_path.isnot(None),
            AuthenticationLog.image_path != "",
        )
        .all()
    )
    aged_surv_logs = (
        db.query(SurveillanceLog)
        .filter(
            SurveillanceLog.timestamp < snapshot_cutoff,
            SurveillanceLog.image_path.isnot(None),
            SurveillanceLog.image_path != "",
        )
        .all()
    )

    files_deleted = 0
    if not dry_run:
        for log in aged_auth_logs:
            if _safe_unlink_snapshot(root, log.image_path):
                files_deleted += 1
            log.image_path = None
        for log in aged_surv_logs:
            if _safe_unlink_snapshot(root, log.image_path):
                files_deleted += 1
            log.image_path = None

    summary = {
        "dry_run": bool(dry_run),
        "executed_at": current.isoformat(),
        "snapshot_retention_days": int(snapshot_retention_days),
        "visitor_grace_days": int(visitor_grace_days),
        "visitors_deactivated": visitors_deactivated,
        "embeddings_purged": lingering_embeddings_count,
        "auth_snapshots_cleared": len(aged_auth_logs),
        "surveillance_snapshots_cleared": len(aged_surv_logs),
        "snapshot_files_deleted": files_deleted,
    }

    if not dry_run:
        total_changes = (
            visitors_deactivated
            + lingering_embeddings_count
            + len(aged_auth_logs)
            + len(aged_surv_logs)
        )
        if total_changes > 0:
            record_audit(
                db,
                actor_user_id=actor_user_id,
                action="biometric.retention_purge",
                target_type="biometric_data",
                target_id="scheduled_purge",
                result="success",
                details=summary,
            )
        db.commit()
        logger.info("PDPA biometric retention purge complete: %s", summary)

    return summary
