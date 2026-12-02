"""Add projects and services tables

Revision ID: 0002_projects_services
Revises: 0001_initial_users
Create Date: 2026-12-01
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0002_projects_services"
down_revision: Union[str, Sequence[str], None] = "0001_initial_users"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "projects",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("owner_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=48), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("namespace", sa.String(length=63), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name="fk_projects_owner_id_users",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="projects_pkey"),
    )
    op.create_index("ix_projects_id", "projects", ["id"], unique=False)
    op.create_index("ix_projects_owner_id", "projects", ["owner_id"], unique=False)
    op.create_index("ix_projects_name", "projects", ["name"], unique=True)
    op.create_index("ix_projects_namespace", "projects", ["namespace"], unique=True)

    op.create_table(
        "services",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=50), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("git_provider", sa.String(length=20), server_default="github", nullable=False),
        sa.Column("git_repo_url", sa.String(length=255), nullable=False),
        sa.Column("git_branch", sa.String(length=100), server_default="main", nullable=False),
        sa.Column("dockerfile_path", sa.String(length=120), server_default="./Dockerfile", nullable=False),
        sa.Column("internal_port", sa.Integer(), server_default=sa.text("8000"), nullable=False),
        sa.Column("target_port", sa.Integer(), server_default=sa.text("80"), nullable=False),
        sa.Column("health_path", sa.String(length=100), server_default="/health", nullable=False),
        sa.Column("replicas", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "env_vars",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("current_image", sa.String(length=255), nullable=True),
        sa.Column("last_healthy_img", sa.String(length=255), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name="fk_services_project_id_projects",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="services_pkey"),
        sa.UniqueConstraint("project_id", "name", name="uq_services_project_name"),
    )
    op.create_index("ix_services_id", "services", ["id"], unique=False)
    op.create_index("ix_services_project_id", "services", ["project_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_services_project_id", table_name="services")
    op.drop_index("ix_services_id", table_name="services")
    op.drop_table("services")

    op.drop_index("ix_projects_namespace", table_name="projects")
    op.drop_index("ix_projects_name", table_name="projects")
    op.drop_index("ix_projects_owner_id", table_name="projects")
    op.drop_index("ix_projects_id", table_name="projects")
    op.drop_table("projects")
