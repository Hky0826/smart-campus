"""Add rate_limit_buckets and login_lockouts tables (replaces Redis rate limiting).

Revision ID: 0003_mysql_rate_limiting
Revises: 0002_surveillance_center
Create Date: 2026-12-07
"""

from alembic import op
import sqlalchemy as sa


revision = "0003_mysql_rate_limiting"
down_revision = "0002_surveillance_center"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing = set(inspector.get_table_names())

    if "rate_limit_buckets" not in existing:
        op.create_table(
            "rate_limit_buckets",
            sa.Column("bucket_key", sa.String(length=255), primary_key=True),
            sa.Column("hit_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("expires_at", sa.BigInteger(), nullable=False),
        )
        op.create_index("ix_rate_limit_buckets_expires_at", "rate_limit_buckets", ["expires_at"])

    if "login_lockouts" not in existing:
        op.create_table(
            "login_lockouts",
            sa.Column("lock_key", sa.String(length=255), primary_key=True),
            sa.Column("failure_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("window_expires_at", sa.BigInteger(), nullable=False),
            sa.Column("locked_until", sa.BigInteger(), nullable=False, server_default="0"),
        )
        op.create_index("ix_login_lockouts_locked_until", "login_lockouts", ["locked_until"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing = set(inspector.get_table_names())
    if "login_lockouts" in existing:
        op.drop_table("login_lockouts")
    if "rate_limit_buckets" in existing:
        op.drop_table("rate_limit_buckets")
