"""Add surveillance_clips, surveillance_clip_appearances, and surveillance_watchlist tables.

Revision ID: 0002_surveillance_center
Revises: 0001_initial_baseline
Create Date: 2026-12-04
"""

from alembic import op
import sqlalchemy as sa


revision = "0002_surveillance_center"
down_revision = "0001_initial_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing = set(inspector.get_table_names())

    if "surveillance_clips" not in existing:
        op.create_table(
            "surveillance_clips",
            sa.Column("clip_id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("sync_key", sa.String(64), nullable=False, unique=True),
            sa.Column("device_id", sa.String(100), sa.ForeignKey("devices.device_id", ondelete="RESTRICT"), nullable=False),
            sa.Column("start_time", sa.DateTime(), nullable=False),
            sa.Column("end_time", sa.DateTime(), nullable=False),
            sa.Column("duration_seconds", sa.Float(), nullable=False, server_default="0"),
            sa.Column("file_path", sa.String(500), nullable=False),
            sa.Column("thumbnail_path", sa.String(500), nullable=True),
            sa.Column("file_size_bytes", sa.BigInteger(), nullable=False, server_default="0"),
            sa.Column("fps", sa.Float(), nullable=False, server_default="10"),
            sa.Column("resolution", sa.String(32), nullable=True),
            sa.Column("person_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("recognized_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("has_unknown", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("has_watchlist_hit", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column(
                "trigger_type",
                sa.Enum("CONTINUOUS", "MOTION_PERSON", "WATCHLIST", "MANUAL"),
                nullable=False,
                server_default="CONTINUOUS",
            ),
            sa.Column("is_bookmarked", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("bookmark_note", sa.Text(), nullable=True),
            sa.Column("bookmarked_by", sa.Integer(), sa.ForeignKey("users.user_id", ondelete="SET NULL"), nullable=True),
            sa.Column("retention_expires_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_surveillance_clips_device_start", "surveillance_clips", ["device_id", "start_time"])
        op.create_index("ix_surveillance_clips_time_window", "surveillance_clips", ["start_time", "end_time"])
        op.create_index("ix_surveillance_clips_retention", "surveillance_clips", ["retention_expires_at"])

    if "surveillance_clip_appearances" not in existing:
        op.create_table(
            "surveillance_clip_appearances",
            sa.Column("appearance_id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("clip_id", sa.Integer(), sa.ForeignKey("surveillance_clips.clip_id", ondelete="CASCADE"), nullable=False),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.user_id", ondelete="SET NULL"), nullable=True),
            sa.Column("track_id", sa.Integer(), nullable=True),
            sa.Column("recognition_status", sa.Enum("RECOGNIZED", "UNKNOWN"), nullable=False),
            sa.Column("first_seen_offset_sec", sa.Float(), nullable=False, server_default="0"),
            sa.Column("last_seen_offset_sec", sa.Float(), nullable=False, server_default="0"),
            sa.Column("max_confidence", sa.Float(), nullable=True),
            sa.Column("bbox_sample", sa.JSON(), nullable=True),
        )
        op.create_index("ix_surveillance_appearances_user_clip", "surveillance_clip_appearances", ["user_id", "clip_id"])

    if "surveillance_watchlist" not in existing:
        op.create_table(
            "surveillance_watchlist",
            sa.Column("watchlist_id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, unique=True),
            sa.Column("reason", sa.Text(), nullable=False),
            sa.Column("severity", sa.Enum("MEDIUM", "HIGH", "CRITICAL"), nullable=False, server_default="HIGH"),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("added_by", sa.Integer(), sa.ForeignKey("users.user_id", ondelete="SET NULL"), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("expires_at", sa.DateTime(), nullable=True),
        )


def downgrade() -> None:
    op.drop_table("surveillance_watchlist")
    op.drop_table("surveillance_clip_appearances")
    op.drop_table("surveillance_clips")
