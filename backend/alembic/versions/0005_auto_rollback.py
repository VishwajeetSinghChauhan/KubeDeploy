"""Add automatic rollback configuration, durable failure tracking, and release snapshots

Revision ID: 0005_auto_rollback
Revises: 0004_webhooks_cicd
Create Date: 2026-12-06
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0005_auto_rollback"
down_revision: Union[str, Sequence[str], None] = "0004_webhooks_cicd"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "services",
        sa.Column(
            "auto_rollback_enabled",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.add_column(
        "services",
        sa.Column("last_failed_commit_sha", sa.String(length=40), nullable=True),
    )
    op.add_column(
        "services",
        sa.Column("last_failed_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.add_column(
        "deployments",
        sa.Column("rollback_of_deployment_id", sa.Integer(), nullable=True),
    )
    op.add_column(
        "deployments",
        sa.Column(
            "workload_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )
    op.create_foreign_key(
        "fk_deployments_rollback_of_deployment_id_deployments",
        "deployments",
        "deployments",
        ["rollback_of_deployment_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_deployments_rollback_of_deployment_id",
        "deployments",
        ["rollback_of_deployment_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_deployments_rollback_of_deployment_id", table_name="deployments")
    op.drop_constraint(
        "fk_deployments_rollback_of_deployment_id_deployments",
        "deployments",
        type_="foreignkey",
    )
    op.drop_column("deployments", "workload_snapshot")
    op.drop_column("deployments", "rollback_of_deployment_id")

    op.drop_column("services", "last_failed_at")
    op.drop_column("services", "last_failed_commit_sha")
    op.drop_column("services", "auto_rollback_enabled")
