"""Add webhook automation config and webhook_deliveries audit table

Revision ID: 0004_webhooks_cicd
Revises: 0003_deployments
Create Date: 2026-12-02
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0004_webhooks_cicd"
down_revision: Union[str, Sequence[str], None] = "0003_deployments"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "services",
        sa.Column(
            "auto_deploy_enabled",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.add_column(
        "services",
        sa.Column(
            "ci_required",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
    )
    op.add_column(
        "services",
        sa.Column("webhook_secret_encrypted", sa.Text(), nullable=True),
    )
    op.add_column(
        "services",
        sa.Column("last_ci_status", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "services",
        sa.Column("last_ci_commit_sha", sa.String(length=40), nullable=True),
    )
    op.add_column(
        "services",
        sa.Column("last_ci_checked_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "webhook_deliveries",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("service_id", sa.Integer(), nullable=True),
        sa.Column("delivery_id", sa.String(length=128), nullable=False),
        sa.Column("delivery_dedup_key", sa.String(length=160), nullable=True),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("repository_full_name", sa.String(length=255), nullable=True),
        sa.Column("git_ref", sa.String(length=255), nullable=True),
        sa.Column("commit_sha", sa.String(length=40), nullable=True),
        sa.Column("ci_status", sa.String(length=32), nullable=True),
        sa.Column(
            "signature_valid",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("outcome", sa.String(length=32), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("deployment_id", sa.Integer(), nullable=True),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["service_id"],
            ["services.id"],
            name="fk_webhook_deliveries_service_id_services",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["deployment_id"],
            ["deployments.id"],
            name="fk_webhook_deliveries_deployment_id_deployments",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="webhook_deliveries_pkey"),
        sa.UniqueConstraint("delivery_dedup_key", name="uq_webhook_deliveries_dedup_key"),
    )
    op.create_index(
        "ix_webhook_deliveries_service_received",
        "webhook_deliveries",
        ["service_id", "received_at"],
        unique=False,
    )
    op.create_index(
        "ix_webhook_deliveries_delivery_id",
        "webhook_deliveries",
        ["delivery_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_webhook_deliveries_delivery_id", table_name="webhook_deliveries")
    op.drop_index("ix_webhook_deliveries_service_received", table_name="webhook_deliveries")
    op.drop_table("webhook_deliveries")

    op.drop_column("services", "last_ci_checked_at")
    op.drop_column("services", "last_ci_commit_sha")
    op.drop_column("services", "last_ci_status")
    op.drop_column("services", "webhook_secret_encrypted")
    op.drop_column("services", "ci_required")
    op.drop_column("services", "auto_deploy_enabled")
