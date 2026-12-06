"""Add generic optional PostgreSQL provisioning fields to services

Revision ID: 0007_generic_postgres_db
Revises: 0006_ci_polling
Create Date: 2026-12-06
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0007_generic_postgres_db"
down_revision: Union[str, Sequence[str], None] = "0006_ci_polling"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "services",
        sa.Column(
            "database_mode",
            sa.String(length=24),
            server_default="external",
            nullable=False,
        ),
    )
    op.add_column(
        "services",
        sa.Column(
            "db_storage_size",
            sa.String(length=16),
            server_default="512Mi",
            nullable=False,
        ),
    )
    op.add_column(
        "services",
        sa.Column("db_name", sa.String(length=63), nullable=True),
    )
    op.add_column(
        "services",
        sa.Column(
            "db_status",
            sa.String(length=32),
            server_default="NOT_APPLICABLE",
            nullable=False,
        ),
    )
    op.add_column(
        "services",
        sa.Column("db_last_error", sa.Text(), nullable=True),
    )
    op.add_column(
        "services",
        sa.Column("db_provisioned_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        sa.text(
            "UPDATE services "
            "SET db_status = CASE "
            "WHEN database_mode = 'external' THEN 'EXTERNAL' "
            "ELSE 'NOT_APPLICABLE' "
            "END"
        )
    )


def downgrade() -> None:
    op.drop_column("services", "db_provisioned_at")
    op.drop_column("services", "db_last_error")
    op.drop_column("services", "db_status")
    op.drop_column("services", "db_name")
    op.drop_column("services", "db_storage_size")
    op.drop_column("services", "database_mode")
