"""Initial self-hosted production schema baseline.

For an existing database that was initialized via db_init.py, stamp this
revision without recreating tables:
    alembic -c cloud/dashboard/backend/alembic.ini stamp 0001_initial_baseline

For a brand-new empty database, running `alembic upgrade head` creates all
tables defined in `app.models.models.Base.metadata`.

Revision ID: 0001_initial_baseline
Revises:
Create Date: 2026-12-02 12:00:00
"""

from __future__ import annotations

from alembic import op

revision = "0001_initial_baseline"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    from app.core.database import Base
    from app.models import models as _models  # noqa: F401

    bind = op.get_bind()
    Base.metadata.create_all(bind=bind, checkfirst=True)


def downgrade() -> None:
    # Destructive downgrade intentionally disabled on the production baseline.
    raise NotImplementedError("Downgrading past the initial production baseline is not supported.")
