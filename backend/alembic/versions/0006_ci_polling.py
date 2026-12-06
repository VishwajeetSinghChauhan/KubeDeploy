"""Add tunnel-free GitHub CI polling configuration and status fields

Revision ID: 0006_ci_polling
Revises: 0005_auto_rollback
Create Date: 2026-12-06
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0006_ci_polling"
down_revision: Union[str, Sequence[str], None] = "0005_auto_rollback"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "services",
        sa.Column(
            "auto_deploy_mode",
            sa.String(length=16),
            server_default="ci_polling",
            nullable=False,
        ),
    )
    op.add_column(
        "services",
        sa.Column(
            "poll_interval_sec",
            sa.Integer(),
            server_default=sa.text("120"),
            nullable=False,
        ),
    )
    op.add_column(
        "services",
        sa.Column("latest_remote_commit_sha", sa.String(length=40), nullable=True),
    )
    op.add_column(
        "services",
        sa.Column("last_poll_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "services",
        sa.Column("last_poll_status", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "services",
        sa.Column("last_poll_error", sa.Text(), nullable=True),
    )
    op.create_index(
        "ix_services_auto_deploy_polling",
        "services",
        ["auto_deploy_enabled", "auto_deploy_mode"],
        unique=False,
    )
    op.execute(
        sa.text(
            "UPDATE services SET auto_deploy_mode = 'webhook' "
            "WHERE webhook_secret_encrypted IS NOT NULL OR auto_deploy_enabled IS TRUE"
        )
    )


def downgrade() -> None:
    op.drop_index("ix_services_auto_deploy_polling", table_name="services")
    op.drop_column("services", "last_poll_error")
    op.drop_column("services", "last_poll_status")
    op.drop_column("services", "last_poll_at")
    op.drop_column("services", "latest_remote_commit_sha")
    op.drop_column("services", "poll_interval_sec")
    op.drop_column("services", "auto_deploy_mode")
