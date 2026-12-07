"""Add SURVEILLANCE_HUB device type, parent_device_id, and stream_source_ciphertext on devices.

Revision ID: 0004_surveillance_hub
Revises: 0003_mysql_rate_limiting
Create Date: 2026-12-07
"""

from alembic import op
import sqlalchemy as sa


revision = "0004_surveillance_hub"
down_revision = "0003_mysql_rate_limiting"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "devices" not in set(inspector.get_table_names()):
        return

    existing_cols = {col["name"] for col in inspector.get_columns("devices")}
    existing_indexes = {idx["name"] for idx in inspector.get_indexes("devices")}
    dialect = bind.dialect.name

    if dialect in {"mysql", "mariadb"}:
        op.execute(
            "ALTER TABLE devices MODIFY COLUMN device_type "
            "ENUM('KIOSK','ENTRY_GATE','CLASSROOM','OFFICE','SURVEILLANCE_CAM','SURVEILLANCE_HUB','OTHER') NOT NULL"
        )

    if "parent_device_id" not in existing_cols:
        op.add_column("devices", sa.Column("parent_device_id", sa.String(length=100), nullable=True))
        if dialect != "sqlite":
            op.create_foreign_key(
                "fk_devices_parent_device_id",
                "devices",
                "devices",
                ["parent_device_id"],
                ["device_id"],
                ondelete="SET NULL",
            )

    if "ix_devices_parent_device_id" not in existing_indexes:
        op.create_index("ix_devices_parent_device_id", "devices", ["parent_device_id"])

    if "stream_source_ciphertext" not in existing_cols:
        op.add_column("devices", sa.Column("stream_source_ciphertext", sa.Text(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "devices" not in set(inspector.get_table_names()):
        return

    existing_cols = {col["name"] for col in inspector.get_columns("devices")}
    existing_indexes = {idx["name"] for idx in inspector.get_indexes("devices")}
    dialect = bind.dialect.name

    if "stream_source_ciphertext" in existing_cols:
        op.drop_column("devices", "stream_source_ciphertext")

    if "ix_devices_parent_device_id" in existing_indexes:
        op.drop_index("ix_devices_parent_device_id", table_name="devices")

    if "parent_device_id" in existing_cols:
        if dialect != "sqlite":
            try:
                op.drop_constraint("fk_devices_parent_device_id", "devices", type_="foreignkey")
            except Exception:
                pass
        op.drop_column("devices", "parent_device_id")

    if dialect in {"mysql", "mariadb"}:
        op.execute(
            "ALTER TABLE devices MODIFY COLUMN device_type "
            "ENUM('KIOSK','ENTRY_GATE','CLASSROOM','OFFICE','SURVEILLANCE_CAM','OTHER') NOT NULL"
        )
